"""Scheduler: claims borrowers who are due and pushes them onto the dial queue.

Runs as N replicas (one per pacer pod) for high availability. Replicas are safe
to run concurrently: a borrower is enqueued only after an atomic claim in the
store (pending -> queued, claim_seq bumped), and the queue backlog is bounded by
the number of queued rows in the store, not by a per-process qsize() read.
"""
import asyncio
import logging
from collections import Counter
from dataclasses import dataclass
from datetime import datetime

from .clock import SimClock
from .compliance import may_start_call
from .config import PacerConfig
from .store import Store

log = logging.getLogger("pacer.scheduler")


@dataclass
class QueueItem:
    borrower_id: int
    enqueued_at: datetime
    claim_seq: int = 0          # fencing token from Store.claim_due; 0 = never claimed


class Scheduler:
    def __init__(self, name: str, store: Store, queue: asyncio.Queue, clock: SimClock, cfg: PacerConfig):
        self.name = name
        self.store = store
        self.queue = queue
        self.clock = clock
        self.cfg = cfg
        self.metrics: Counter = Counter()

    async def tick(self) -> int:
        now = self.clock.now()
        reaped = await self.store.reap_expired(now, self.cfg)
        self.metrics["reaped_queued"] += reaped["queued"]
        self.metrics["reaped_in_progress"] += reaped["in_progress"]
        if reaped["queued"] or reaped["in_progress"]:
            log.warning("%s reaped expired leases queued=%d in_progress=%d",
                        self.name, reaped["queued"], reaped["in_progress"])
        if not may_start_call(now, self.cfg):
            return 0
        claimed = await self.store.claim_due(now, self.cfg)
        self.metrics["claimed"] += len(claimed)
        for borrower_id, seq in claimed:
            await self.queue.put(QueueItem(borrower_id, now, seq))
        if claimed:
            log.info("%s claimed %d borrowers (local_queue=%d)", self.name, len(claimed), self.queue.qsize())
        return len(claimed)

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.tick()
            except Exception:
                log.exception("%s tick failed", self.name)
            await self.clock.sleep(self.cfg.scheduler_tick_s)
