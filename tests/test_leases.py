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


def test_reaped_call_is_held_for_review_and_never_redialled_blindly():
    # The owner died mid-call: the vendor may hold a PTP we never saw, so no automatic redial.
    async def go():
        m = Mini(at(10, 0), n=1)
        now = m.clock.now()
        (bid, seq), = await m.store.claim_due(now, m.cfg)
        await m.store.begin_dial(bid, seq, now, m.cfg)
        later = now + timedelta(seconds=m.cfg.dial_timeout_s + m.cfg.call_lease_grace_s + 60)
        reaped = await m.store.reap_expired(later, m.cfg)
        redial = await m.store.claim_due(later + timedelta(hours=3), m.cfg)
        return reaped, redial, await m.store.get(bid)
    reaped, redial, b = run(go())
    assert reaped == {"queued": 0, "in_progress": 1}
    assert redial == []
    assert b.status == "review" and b.attempts == 1 and b.last_outcome == "lease_expired_unknown"


def test_late_retryable_result_settles_a_review_row():
    async def go():
        m = Mini(at(10, 0), n=1)
        now = m.clock.now()
        (bid, seq), = await m.store.claim_due(now, m.cfg)
        d = await m.store.begin_dial(bid, seq, now, m.cfg)
        later = now + timedelta(seconds=m.cfg.dial_timeout_s + m.cfg.call_lease_grace_s + 60)
        await m.store.reap_expired(later, m.cfg)
        accepted = await m.store.finish_dial(d, later, "no_answer", m.cfg)
        b = await m.store.get(bid)
        redial = await m.store.claim_due(later + timedelta(hours=3), m.cfg)
        return accepted, b, [r[0] for r in redial]
    accepted, b, redial = run(go())
    assert accepted is False                    # fenced: the old owner does not own the row
    assert b.status == "pending" and b.attempts == 1 and b.last_outcome == "no_answer"
    assert redial == [b.id]                     # retried on the normal backoff


def test_unknown_dial_errors_are_held_and_timeouts_follow_the_config():
    async def go(outcome, quarantine_timeouts):
        m = Mini(at(10, 0), n=1)
        m.cfg.quarantine_timeouts = quarantine_timeouts
        now = m.clock.now()
        (bid, seq), = await m.store.claim_due(now, m.cfg)
        d = await m.store.begin_dial(bid, seq, now, m.cfg)
        await m.store.finish_dial(d, now + timedelta(seconds=30), outcome, m.cfg)
        return (await m.store.get(bid)).status
    assert run(go("error_unknown", False)) == "review"
    assert run(go("timeout_unknown", False)) == "pending"
    assert run(go("timeout_unknown", True)) == "review"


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
        await m.store.reap_expired(t1, m.cfg)                # -> review
        # Worst case: the review row is released for a redial before the old call's result arrives.
        m.store.db.execute("UPDATE borrowers SET status = 'pending' WHERE id = ?", (bid,))
        t2 = t1 + timedelta(hours=2)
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


def test_a_lender_never_claims_reaps_or_dials_another_lenders_borrowers():
    async def go():
        m = Mini(at(10, 0), n=2)
        m.store.db.execute("UPDATE borrowers SET lender_id = 'LENDER_B' WHERE id = 2")
        now = m.clock.now()
        backlog = await m.store.due_backlog(now, m.cfg)      # LENDER_A's due rows only
        claims = await m.store.claim_due(now, m.cfg)
        # A delivery for LENDER_B's row (e.g. a misrouted queue message) is refused at admission.
        m.store.db.execute("UPDATE borrowers SET status = 'queued', claim_seq = 9,"
                           " lease_until = '2026-01-01T00:00:00+05:30' WHERE id = 2")
        foreign = await m.store.begin_dial(2, 9, now, m.cfg)
        reaped = await m.store.reap_expired(now + timedelta(seconds=m.cfg.queued_lease_s + 60), m.cfg)
        return [b for b, _ in claims], backlog, foreign, reaped, (await m.store.get(2)).status
    claimed, backlog, foreign, reaped, status_b = run(go())
    assert claimed == [1] and backlog == 1
    assert (foreign.kind, foreign.reason) == ("stale", "wrong_lender")
    assert reaped["queued"] == 1 and status_b == "queued"     # only LENDER_A's lease was reaped


def test_another_lenders_live_calls_do_not_use_this_lenders_channels():
    async def go():
        m = Mini(at(10, 0), n=4, concurrency=2)
        m.store.db.execute("UPDATE borrowers SET lender_id = 'LENDER_B', status = 'in_progress' WHERE id IN (3, 4)")
        now = m.clock.now()
        claims = await m.store.claim_due(now, m.cfg)
        return [(await m.store.begin_dial(b, s, now, m.cfg)).kind for b, s in claims]
    assert run(go()) == ["dial", "dial"]      # LENDER_B's 2 live calls are on its own trunk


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
