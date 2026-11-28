"""Small in-process campaign used by regression tests.

Wires the same public components as sim/run_campaign.py (store, queue, vendor
mock, slot pool, dispatcher, scheduler replicas) over a short simulated window
and measures with the unmodified sim/report.py. Uses only public constructors
and methods, so the same tests run against the original snapshot.
"""
import asyncio
from datetime import datetime

from pacer.clock import IST, SimClock
from pacer.config import PacerConfig
from pacer.dispatcher import Dispatcher
from pacer.logging_utils import setup_logging
from pacer.scheduler import Scheduler
from pacer.slots import SlotPool
from pacer.store import Store
from pacer.telephony import MockTelephony
from sim.report import build_report


def at(h, m=0, s=0):
    return datetime(2026, 11, 24, h, m, s, tzinfo=IST)


def synthetic_borrowers(n, due):
    # Synthetic test data only: 10-digit "mobile" numbers built from the row id.
    return [{"id": i, "lender_id": "LENDER_A", "name": f"Test Person{i}", "phone": f"9{i:09d}",
             "amount_due": 1000 + i, "next_attempt_at": due.isoformat()} for i in range(1, n + 1)]


class Mini:
    def __init__(self, start, n, concurrency=40, replicas=2, hang_rate=0.0, seed=7,
                 speed=1200.0, log_path=None, due=None):
        self.cfg = PacerConfig(max_concurrency=concurrency, workers=concurrency, scheduler_replicas=replicas)
        self.clock = SimClock(start, speed=speed)
        self.log_path = log_path
        if log_path:
            setup_logging(str(log_path))
        self.store = Store(self.clock)
        self.store.seed(synthetic_borrowers(n, due or start))
        self.queue = asyncio.Queue()
        self.tel = MockTelephony(self.clock, seed=seed, hang_rate=hang_rate)
        self.slots = SlotPool(self.cfg.max_concurrency)
        self.dispatcher = Dispatcher(self.store, self.queue, self.tel, self.slots, self.clock, self.cfg)
        self.schedulers = [Scheduler(f"sched-{i}", self.store, self.queue, self.clock, self.cfg)
                           for i in range(replicas)]

    async def run_until(self, end):
        stop = asyncio.Event()
        tasks = [asyncio.create_task(s.run(stop)) for s in self.schedulers]
        tasks += [asyncio.create_task(self.dispatcher.worker(i, stop)) for i in range(self.cfg.workers)]
        while self.clock.now() < end:
            await asyncio.sleep(0.02)
        stop.set()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        return build_report(self.store, self.tel, [], self.cfg, str(self.log_path or "missing.log"))


def run(coro):
    return asyncio.run(coro)
