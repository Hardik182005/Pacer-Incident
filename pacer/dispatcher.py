"""Dispatcher: workers pull claimed borrowers off the queue and place calls.

Invariants (each enforced in the store, not by worker-local checks):
  * a call starts only for a row this delivery still owns (status queued,
    matching claim_seq) and only inside the calling window;
  * the attempt is reserved in the same step as the start, so the cap holds;
  * the trunk-wide channel count and the vendor start rate are admitted from
    shared state before the vendor is called;
  * every path out of a dial (answer, 429, 503, timeout, unexpected error)
    releases the local slot and settles the row; cancellation (shutdown)
    leaves a bounded lease that another process reaps.
"""
import asyncio
import logging
import random
from collections import Counter
from datetime import timedelta

from .clock import SimClock
from .config import PacerConfig
from .scheduler import QueueItem
from .slots import SlotPool
from .store import DialDecision, Store
from .telephony import MockTelephony, RateLimited, TelephonyError

log = logging.getLogger("pacer.dispatcher")


class Dispatcher:
    def __init__(self, store: Store, queue: asyncio.Queue, telephony: MockTelephony,
                 slots: SlotPool, clock: SimClock, cfg: PacerConfig):
        self.store = store
        self.queue = queue
        self.tel = telephony
        self.slots = slots
        self.clock = clock
        self.cfg = cfg
        self.metrics: Counter = Counter()
        self.active_calls = 0
        self._drain = asyncio.Event()  # set on SIGTERM: hand back unstarted claims, start nothing new
        self._rng = random.Random()

    @property
    def draining(self) -> bool:
        return self._drain.is_set()

    @draining.setter
    def draining(self, on: bool) -> None:
        self._drain.set() if on else self._drain.clear()

    async def handle(self, item: QueueItem) -> None:
        async with self.slots.slot():
            d = await self._admit(item)
            if d.kind != "dial":
                self.metrics[d.kind] += 1
                return
            self.active_calls += 1
            try:
                await self._place(d)
            finally:
                self.active_calls -= 1

    async def _admit(self, item: QueueItem) -> DialDecision:
        while True:
            if self.draining:
                await self.store.release_queued(item.borrower_id, item.claim_seq)
                return DialDecision("released", item.borrower_id, item.claim_seq)
            d = await self.store.begin_dial(item.borrower_id, item.claim_seq, self.clock.now(), self.cfg)
            if d.kind != "wait":
                return d
            self.metrics["admission_wait_" + d.reason] += 1
            try:                            # wait for admission, but wake at once if a drain starts
                await asyncio.wait_for(self._drain.wait(), timeout=max(d.wait_s, 0) / self.clock.speed)
            except asyncio.TimeoutError:
                pass

    async def _place(self, d: DialDecision) -> None:
        self.metrics["dial_started"] += 1
        log.debug("dialing borrower=%s attempt=%d", d.borrower_id, d.attempt_no)
        try:
            result = await asyncio.wait_for(
                self.tel.dial(d.borrower_id, d.phone),
                timeout=self.cfg.dial_timeout_s / self.clock.speed,
            )
            outcome = result.outcome
        except RateLimited:
            # Definitive "not placed": refund the attempt, back off with jitter, never hot-requeue.
            now = self.clock.now()
            lo, hi = self.cfg.rate_limited_retry_s
            retry_at = now + timedelta(seconds=self._rng.uniform(lo, hi))
            await self.store.release_rate_limited(d, now, retry_at, cooldown_s=5.0, cfg=self.cfg)
            self.metrics["vendor_429"] += 1
            log.warning("vendor 429 borrower=%s attempt refunded", d.borrower_id)
            return
        except TelephonyError:
            outcome = "failed"
        except asyncio.TimeoutError:
            # No final response within dial_timeout_s. The vendor has no status API in this
            # contract, so the outcome is unknown: count the attempt and retry on normal backoff
            # (or hold the row for CDR review when cfg.quarantine_timeouts is set).
            outcome = "timeout_unknown"
            self.metrics["dial_timeout"] += 1
        except asyncio.CancelledError:
            # Shutdown mid-call: leave the row in_progress with its bounded lease; reap_expired holds it for review.
            self.metrics["dial_cancelled"] += 1
            raise
        except Exception as e:  # noqa: BLE001 - settle the row, log only the type (no payload)
            outcome = "error_unknown"
            log.error("dial error borrower=%s type=%s", d.borrower_id, type(e).__name__)

        if not await self.store.finish_dial(d, self.clock.now(), outcome, self.cfg):
            self.metrics["fenced_late_completion"] += 1
            log.warning("late completion after reaped lease borrower=%s outcome=%s", d.borrower_id, outcome)
            return
        self.metrics["outcome_" + outcome] += 1
        log.info("call ended borrower=%s attempt=%d outcome=%s", d.borrower_id, d.attempt_no, outcome)

    async def worker(self, wid: int, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                item = await asyncio.wait_for(self.queue.get(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            try:
                await self.handle(item)
            except Exception:
                log.exception("worker %d: unhandled error for borrower %s", wid, item.borrower_id)
