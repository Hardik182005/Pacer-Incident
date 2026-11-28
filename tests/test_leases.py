"""Claim, fencing and lease recovery in the store (new API; covers restarts and crashed workers)."""
from datetime import timedelta

from _harness import Mini, at, run


def test_claim_is_exclusive_and_fenced():
    async def go():
        m = Mini(at(10, 0), n=1)
        now = m.clock.now()
        first = await m.store.claim_due(now, m.cfg)
        second = await m.store.claim_due(now, m.cfg)
        (bid, seq), = first
        stale = await m.store.begin_dial(bid, seq - 1, now, m.cfg)
        ok = await m.store.begin_dial(bid, seq, now, m.cfg)
        again = await m.store.begin_dial(bid, seq, now, m.cfg)
        return second, stale.kind, ok.kind, ok.attempt_no, again.kind
    second, stale, ok, attempt_no, again = run(go())
    assert second == []
    assert (stale, ok, attempt_no, again) == ("stale", "dial", 1, "stale")


def test_expired_call_lease_is_reaped_and_late_retryable_completion_is_ignored():
    async def go():
        m = Mini(at(10, 0), n=1)
        now = m.clock.now()
        (bid, seq), = await m.store.claim_due(now, m.cfg)
        d = await m.store.begin_dial(bid, seq, now, m.cfg)
        later = now + timedelta(seconds=m.cfg.dial_timeout_s + m.cfg.call_lease_grace_s + 60)
        reaped = await m.store.reap_expired(later, m.cfg)
        accepted = await m.store.finish_dial(d, later, "no_answer", m.cfg)
        b = await m.store.get(bid)
        return reaped, accepted, b
    reaped, accepted, b = run(go())
    assert reaped == {"queued": 0, "in_progress": 1}
    assert accepted is False
    assert b.status == "pending" and b.attempts == 1 and b.last_outcome == "lease_expired_unknown"


def test_late_ptp_after_reaped_lease_still_stops_further_dials():
    # A stalled owner's lease is reaped while its call is live; the borrower then promises to pay.
    # The fenced completion must not overwrite newer state, but it must not be lost either.
    async def go():
        m = Mini(at(10, 0), n=1)
        now = m.clock.now()
        (bid, seq), = await m.store.claim_due(now, m.cfg)
        d = await m.store.begin_dial(bid, seq, now, m.cfg)
        later = now + timedelta(seconds=m.cfg.dial_timeout_s + m.cfg.call_lease_grace_s + 60)
        await m.store.reap_expired(later, m.cfg)
        accepted = await m.store.finish_dial(d, later, "ptp", m.cfg)
        b = await m.store.get(bid)
        redial = await m.store.claim_due(later + timedelta(hours=3), m.cfg)
        return accepted, b, redial
    accepted, b, redial = run(go())
    assert accepted is False
    assert b.status == "done" and b.last_outcome == "ptp" and b.attempts == 1
    assert redial == []


def test_late_ptp_during_a_newer_call_closes_borrower_when_that_call_ends():
    async def go():
        m = Mini(at(10, 0), n=1)
        now = m.clock.now()
        (bid, seq), = await m.store.claim_due(now, m.cfg)
        old = await m.store.begin_dial(bid, seq, now, m.cfg)
        t1 = now + timedelta(seconds=m.cfg.dial_timeout_s + m.cfg.call_lease_grace_s + 60)
        await m.store.reap_expired(t1, m.cfg)
        t2 = t1 + timedelta(hours=2)                      # past the retry backoff
        (bid2, seq2), = await m.store.claim_due(t2, m.cfg)
        new = await m.store.begin_dial(bid2, seq2, t2, m.cfg)
        await m.store.finish_dial(old, t2, "ptp", m.cfg)   # late result of the first call
        await m.store.finish_dial(new, t2 + timedelta(seconds=40), "no_answer", m.cfg)
        return new.kind, await m.store.get(bid)
    kind, b = run(go())
    assert kind == "dial"
    assert b.status == "done" and b.last_outcome == "ptp"


def test_admission_uses_transaction_time_not_a_stale_caller_reading():
    # The caller read the clock at 18:58:00; by the time the transaction runs it is 18:59:30,
    # inside the 60 s start margin. A stalled event loop or network can open this gap.
    async def go():
        m = Mini(at(18, 58), n=1)
        stale_now = m.clock.now()
        (bid, seq), = await m.store.claim_due(stale_now, m.cfg)
        await m.clock.sleep(90)
        d = await m.store.begin_dial(bid, seq, stale_now, m.cfg)
        return d.kind, (await m.store.get(bid)).attempts
    assert run(go()) == ("outside_window", 0)


def test_expired_queue_lease_returns_row_without_spending_an_attempt():
    async def go():
        m = Mini(at(10, 0), n=1)
        now = m.clock.now()
        (bid, seq), = await m.store.claim_due(now, m.cfg)
        later = now + timedelta(seconds=m.cfg.queued_lease_s + 1)
        await m.store.reap_expired(later, m.cfg)
        stale = await m.store.begin_dial(bid, seq, later, m.cfg)
        b = await m.store.get(bid)
        return stale.kind, b
    kind, b = run(go())
    assert kind == "stale" and b.status == "pending" and b.attempts == 0


def test_attempt_cap_holds_at_dispatch_even_if_row_was_claimed():
    async def go():
        m = Mini(at(10, 0), n=1)
        now = m.clock.now()
        (bid, seq), = await m.store.claim_due(now, m.cfg)
        m.store.db.execute("UPDATE borrowers SET attempts = 3 WHERE id = ?", (bid,))
        d = await m.store.begin_dial(bid, seq, now, m.cfg)
        return d.kind, (await m.store.get(bid)).status
    assert run(go()) == ("capped", "done")


def test_trunk_channel_cap_is_shared_across_processes():
    # Two "processes" (separate dispatchers/slot pools) sharing one store cannot exceed the trunk cap.
    async def go():
        m = Mini(at(10, 0), n=5, concurrency=2)
        now = m.clock.now()
        claims = await m.store.claim_due(now, m.cfg)
        kinds = [(await m.store.begin_dial(b, s, now, m.cfg)).kind for b, s in claims[:3]]
        return kinds
    assert run(go()) == ["dial", "dial", "wait"]
