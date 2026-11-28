"""Service entrypoint (what the container runs).

Wires the same components as the simulator. In this repo the queue and store
are in-memory stand-ins for SQS and RDS, and the vendor is the mock.

Lifecycle:
  * SIGTERM / SIGINT start a drain: schedulers stop claiming, workers take no
    new items, unstarted claims are handed back (no attempt spent), and calls
    already in flight run to completion. Each call is bounded by
    dial_timeout_s, but a 10-minute call cannot finish inside ECS stopTimeout
    (120 s max on Fargate), so at DRAIN_TIMEOUT_S anything still running is
    cancelled. Its row keeps a bounded lease and another task's reaper settles
    it as outcome unknown. Scale-in protection (below) is what keeps routine
    scale-in from reaching that path.
  * A heartbeat file for the container health check (`python -m pacer.health`).
  * One CloudWatch EMF record on stdout per METRICS_INTERVAL_S.
  * ECS task scale-in protection while calls are in flight (no-op outside ECS).
"""
import asyncio
import json
import logging
import os
import signal
import sys
import time
from datetime import datetime
from typing import Optional

from .clock import IST, SimClock
from .compliance import may_start_call
from .config import PacerConfig
from .dispatcher import Dispatcher
from .ecs import TaskProtection
from .health import DEFAULT_PATH as HEARTBEAT_DEFAULT
from . import logging_utils
from .logging_utils import setup_logging
from .metrics import COUNTERS, emf_record
from .scheduler import Scheduler
from .slots import SlotPool
from .store import Store
from .telephony import MockTelephony

log = logging.getLogger("pacer.main")


class Service:
    def __init__(self, store: Store, queue: asyncio.Queue, dispatcher: Dispatcher, schedulers,
                 clock: SimClock, cfg: PacerConfig, *, drain_timeout_s: float = 100.0,
                 heartbeat_path: Optional[str] = None, heartbeat_s: float = 10.0,
                 metrics_interval_s: float = 60.0, emit=None, protection: Optional[TaskProtection] = None):
        self.store, self.queue, self.dispatcher, self.schedulers = store, queue, dispatcher, list(schedulers)
        self.clock, self.cfg = clock, cfg
        self.drain_timeout_s = drain_timeout_s          # sim seconds (== real seconds in production)
        self.heartbeat_path = heartbeat_path
        self.heartbeat_s = heartbeat_s                  # real seconds: read by another process
        self.metrics_interval_s = metrics_interval_s    # real seconds
        self.emit = emit or (lambda line: (sys.stdout.write(line + "\n"), sys.stdout.flush()))
        self.protection = protection or TaskProtection(agent_uri="")
        self.draining = False
        self._last_total = -1
        self._last_progress = time.time()
        self._prev_counts: dict = {}

    # ---- observability ------------------------------------------------
    def _counters(self) -> dict:
        c = dict(self.dispatcher.metrics)
        for s in self.schedulers:
            for k, v in s.metrics.items():
                c[k] = c.get(k, 0) + v
        c["log_redactions"] = logging_utils.redactions
        return c

    def heartbeat(self) -> dict:
        total = sum(self._counters().values())
        if total != self._last_total:
            self._last_total, self._last_progress = total, time.time()
        hb = {"ts": time.time(), "pid": os.getpid(), "draining": self.draining,
              "in_flight": self.dispatcher.active_calls, "free_slots": self.dispatcher.slots.free,
              "local_queue": self.queue.qsize(), "last_progress": self._last_progress}
        if self.heartbeat_path:
            tmp = self.heartbeat_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(hb, f)
            os.replace(tmp, self.heartbeat_path)      # atomic: the checker never reads a torn file
        return hb

    async def metrics_record(self) -> str:
        counts = self._counters()
        delta = {k: counts.get(k, 0) - self._prev_counts.get(k, 0) for k in COUNTERS}
        self._prev_counts = counts
        m = {COUNTERS[k]: (float(v), "Count") for k, v in delta.items()}
        m["InFlightCalls"] = (float(self.dispatcher.active_calls), "Count")
        m["FreeSlots"] = (float(self.dispatcher.slots.free), "Count")
        m["LocalQueueDepth"] = (float(self.queue.qsize()), "Count")
        now = self.clock.now()
        m["DueBacklog"] = (float(await self.store.due_backlog(now, self.cfg)), "Count")
        m["CallingWindowOpen"] = (1.0 if may_start_call(now, self.cfg) else 0.0, "None")   # scopes the stall alarm
        return emf_record({"Service": "pacer", "Trunk": self.cfg.trunk_id}, m)

    async def _every(self, seconds: float, fn, stop: asyncio.Event):
        while not stop.is_set():
            try:
                await fn()
            except Exception:
                log.exception("periodic task failed")
            try:
                await asyncio.wait_for(stop.wait(), timeout=seconds)
            except asyncio.TimeoutError:
                pass

    async def _beat(self):
        self.heartbeat()
        busy = self.dispatcher.active_calls > 0 or self.queue.qsize() > 0
        await asyncio.to_thread(self.protection.want, busy and not self.draining)

    async def _emit_metrics(self):
        self.emit(await self.metrics_record())

    # ---- run / drain ----------------------------------------------------
    async def run(self, stop: asyncio.Event) -> dict:
        intake = asyncio.Event()           # stops schedulers and idle workers
        sched = [asyncio.create_task(s.run(intake)) for s in self.schedulers]
        workers = [asyncio.create_task(self.dispatcher.worker(i, intake)) for i in range(self.cfg.workers)]
        aux_stop = asyncio.Event()
        aux = [asyncio.create_task(self._every(self.heartbeat_s, self._beat, aux_stop)),
               asyncio.create_task(self._every(self.metrics_interval_s, self._emit_metrics, aux_stop))]

        await stop.wait()
        self.draining = self.dispatcher.draining = True
        log.warning("drain started in_flight=%d local_queue=%d", self.dispatcher.active_calls, self.queue.qsize())
        intake.set()
        for t in sched:
            t.cancel()
        await asyncio.gather(*sched, return_exceptions=True)

        released = 0
        while not self.queue.empty():          # claims nobody started: hand back now, not after the lease
            item = self.queue.get_nowait()
            released += await self.store.release_queued(item.borrower_id, item.claim_seq)

        done, pending = await asyncio.wait(workers, timeout=self.drain_timeout_s / self.clock.speed)
        for t in pending:
            t.cancel()
        await asyncio.gather(*pending, return_exceptions=True)

        summary = {"released": released, "cancelled_in_flight": self.dispatcher.metrics["dial_cancelled"],
                   "workers_cut": len(pending)}
        log.warning("drain finished released=%d cancelled_in_flight=%d", released, summary["cancelled_in_flight"])
        self.heartbeat()
        await asyncio.to_thread(self.protection.want, False)
        try:
            self.emit(await self.metrics_record())
        except Exception:
            log.exception("final metrics flush failed")
        aux_stop.set()
        await asyncio.gather(*aux, return_exceptions=True)
        return summary


def install_signal_handlers(stop: asyncio.Event) -> None:
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError, ValueError):   # Windows event loops
            try:
                signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop.set))
            except (ValueError, OSError):
                pass


async def serve() -> dict:
    env = os.environ
    cfg = PacerConfig(max_concurrency=int(env.get("MAX_CONCURRENCY", "40")),
                      workers=int(env.get("WORKERS", env.get("MAX_CONCURRENCY", "40"))),
                      trunk_id=env.get("TRUNK_ID", "trunk-1"))
    clock = SimClock(datetime.now(IST), speed=1.0)
    setup_logging(env.get("LOG_PATH") or None, stdout=env.get("LOG_STDOUT", "true") == "true")
    store = Store(clock)
    queue: asyncio.Queue = asyncio.Queue()
    dispatcher = Dispatcher(store, queue, MockTelephony(clock), SlotPool(cfg.max_concurrency), clock, cfg)
    schedulers = [Scheduler("sched", store, queue, clock, cfg)] if env.get("RUN_SCHEDULER", "true") == "true" else []
    svc = Service(store, queue, dispatcher, schedulers, clock, cfg,
                  drain_timeout_s=float(env.get("DRAIN_TIMEOUT_S", "100")),
                  heartbeat_path=env.get("HEARTBEAT_PATH", HEARTBEAT_DEFAULT),
                  metrics_interval_s=float(env.get("METRICS_INTERVAL_S", "60")),
                  protection=TaskProtection())
    stop = asyncio.Event()
    install_signal_handlers(stop)
    return await svc.run(stop)


if __name__ == "__main__":
    asyncio.run(serve())
