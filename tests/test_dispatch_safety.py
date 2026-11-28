"""Regression tests for INC-2411 customer harm. Each one fails on the original snapshot.

They use only public components and measure with the unmodified sim/report.py.
"""
import asyncio

import pytest

from _harness import Mini, at, run
from pacer.scheduler import QueueItem
from pacer.slots import SlotPool


def test_two_scheduler_replicas_enqueue_each_borrower_once():
    async def go():
        m = Mini(at(10, 0), n=50, replicas=2)
        await asyncio.gather(*(s.tick() for s in m.schedulers))
        ids = []
        while not m.queue.empty():
            ids.append(m.queue.get_nowait().borrower_id)
        return ids
    ids = run(go())
    assert len(ids) == len(set(ids)) == 50


def test_repeated_ticks_do_not_requeue_already_queued_borrowers():
    async def go():
        m = Mini(at(10, 0), n=20, replicas=1)
        await m.schedulers[0].tick()
        await m.clock.sleep(60)
        await m.schedulers[0].tick()
        return m.queue.qsize()
    assert run(go()) == 20


def test_stale_delivery_for_ptp_borrower_does_not_dial():
    # A redelivered/duplicate queue message arrives after the borrower promised to pay.
    async def go():
        m = Mini(at(10, 0), n=1)
        await m.store.close(1, "ptp")
        await m.dispatcher.handle(QueueItem(1, m.clock.now()))
        return len(m.tel.cdrs)
    assert run(go()) == 0


def test_item_queued_before_cutoff_does_not_dial_after_window_closes():
    async def go():
        m = Mini(at(18, 58, 50), n=5, due=at(18, 0))
        await m.schedulers[0].tick()
        items = []
        while not m.queue.empty():
            items.append(m.queue.get_nowait())
        await m.clock.sleep(120)                      # now ~19:00:50
        for it in items:
            await m.dispatcher.handle(it)
        return [c.started_at for c in m.tel.cdrs]
    starts = run(go())
    assert all(s < at(19, 0) for s in starts), starts


def test_hung_call_times_out_frees_slot_and_does_not_stick_in_progress():
    async def go():
        m = Mini(at(10, 0), n=3, concurrency=3, replicas=1, hang_rate=1.0)
        report = await m.run_until(at(10, 20))
        return report, m.slots.free, m.slots.capacity
    report, free, cap = run(go())
    assert report["dials_placed"] == 3
    assert free == cap
    assert report["stuck_in_progress"] == 0


def test_vendor_rate_limit_does_not_burn_attempts_or_hot_loop():
    # 60 workers, 200 due borrowers: demand far above 30 starts/min at the start of the day.
    # The pacer admits 28 starts per 65 s, so the vendor sees > 30 per 60 s only if
    # admission-to-vendor lag exceeds 5 sim-s. At speed 300 that is 17 ms of event-loop
    # lag, and this test failed once in ~11 full-suite runs; at 120 it is 42 ms.
    async def go():
        m = Mini(at(10, 0), n=200, concurrency=60, replicas=1, speed=120.0)
        return await m.run_until(at(10, 5))
    r = run(go())
    assert r["attempts_burned_without_dial"] == 0
    assert r["vendor_429s"] == 0
    assert r["dials_placed"] <= 5 * 30


def test_service_logs_contain_no_phone_numbers(tmp_path):
    async def go():
        m = Mini(at(10, 0), n=60, replicas=2, hang_rate=0.05, log_path=tmp_path / "pacer.log")
        return await m.run_until(at(10, 30))
    r = run(go())
    assert r["dials_placed"] > 0
    text = (tmp_path / "pacer.log").read_text()
    assert r["log_lines_with_phone_numbers"] == 0
    assert "Test Person" not in text and "due=INR" not in text


def test_slot_release_without_acquire_is_an_error():
    async def go():
        pool = SlotPool(1)
        pool.release()
    with pytest.raises(RuntimeError):
        run(go())


def test_evening_campaign_across_cutoff_has_no_customer_harm(tmp_path):
    # Three replicas, 5% hung INVITEs, crossing 19:00. Measured from vendor CDRs.
    async def go():
        m = Mini(at(18, 20), n=400, concurrency=40, replicas=3, hang_rate=0.05, seed=29,
                 log_path=tmp_path / "pacer.log", due=at(8, 0))
        return await m.run_until(at(19, 15))
    r = run(go())
    assert r["dials_placed"] > 100
    for k in ("dup_dials_within_10min", "dials_after_ptp", "borrowers_over_attempt_cap",
              "out_of_window_dials", "stuck_in_progress", "attempts_burned_without_dial",
              "log_lines_with_phone_numbers"):
        assert r[k] == 0, (k, r[k])
