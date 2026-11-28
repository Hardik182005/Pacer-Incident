"""Shutdown drain, health check, EMF metrics and ECS scale-in protection (production restarts at 13:10 / 17:30)."""
import asyncio
import json
import signal
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from _harness import Mini, at, run
from pacer.ecs import TaskProtection
from pacer.health import check
from pacer.main import Service, install_signal_handlers
from sim.report import PHONE_RE, build_report


def _service(m, **kw):
    lines = []
    svc = Service(m.store, m.queue, m.dispatcher, m.schedulers, m.clock, m.cfg, emit=lines.append, **kw)
    return svc, lines


def test_sigterm_drain_finishes_calls_and_hands_back_unstarted_claims():
    async def go():
        m = Mini(at(10, 0), n=600, replicas=1)
        svc, _ = _service(m, drain_timeout_s=900)       # > dial_timeout_s: every call can finish
        stop = asyncio.Event()
        task = asyncio.create_task(svc.run(stop))
        while m.clock.now() < at(10, 10):
            await asyncio.sleep(0.02)
        backlog_before = m.queue.qsize()
        stop.set()
        summary = await task
        return m, summary, backlog_before
    m, summary, backlog = run(go())
    counts = m.store.counts()
    assert backlog > 0 and summary["released"] > 0
    assert summary["cancelled_in_flight"] == 0
    assert counts.get("queued", 0) == 0 and counts.get("in_progress", 0) == 0
    assert m.slots.free == m.slots.capacity
    r = build_report(m.store, m.tel, [], m.cfg, "missing.log")
    assert r["attempts_burned_without_dial"] == 0 and r["stuck_in_progress"] == 0


def test_drain_deadline_cancels_hung_calls_and_reaper_holds_them_for_review():
    async def go():
        m = Mini(at(10, 0), n=5, concurrency=5, replicas=1, hang_rate=1.0)
        svc, _ = _service(m, drain_timeout_s=60)        # < dial_timeout_s: calls are cut at the deadline
        stop = asyncio.Event()
        task = asyncio.create_task(svc.run(stop))
        while m.dispatcher.active_calls < 5:
            await asyncio.sleep(0.01)
        stop.set()
        summary = await task
        in_progress = m.store.counts().get("in_progress", 0)
        later = m.clock.now() + timedelta(seconds=m.cfg.dial_timeout_s + m.cfg.call_lease_grace_s + 1)
        reaped = await m.store.reap_expired(later, m.cfg)
        return m, summary, in_progress, reaped
    m, summary, in_progress, reaped = run(go())
    assert summary["cancelled_in_flight"] == 5 and in_progress == 5
    assert reaped["in_progress"] == 5
    assert m.store.counts().get("review", 0) == 5      # cut mid-call: held for CDR review, not redialled
    assert m.slots.free == m.slots.capacity


def test_signal_handlers_start_the_drain():
    async def go():
        stop = asyncio.Event()
        old = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
        try:
            install_signal_handlers(stop)
            signal.raise_signal(signal.SIGTERM)
            await asyncio.wait_for(stop.wait(), timeout=2)
            return stop.is_set()
        finally:
            loop = asyncio.get_running_loop()
            for s, h in old.items():
                try:
                    loop.remove_signal_handler(s)
                except (NotImplementedError, RuntimeError, ValueError):
                    pass
                signal.signal(s, h)
    assert run(go())


def test_health_check_reports_stale_and_stalled_heartbeats(tmp_path):
    p = tmp_path / "hb.json"
    assert check(str(p))[0] is False                                    # no heartbeat yet
    p.write_text(json.dumps({"ts": 1000, "in_flight": 0, "local_queue": 0, "last_progress": 0}))
    assert check(str(p), now=1030)[0] is True                           # idle and fresh
    assert check(str(p), now=1100)[0] is False                          # loop wedged
    p.write_text(json.dumps({"ts": 5000, "in_flight": 40, "local_queue": 300, "last_progress": 4000}))
    ok, reason = check(str(p), now=5010)
    assert not ok and "no progress" in reason                           # INC-2411: full and idle


def test_service_heartbeat_and_emf_metrics_carry_no_borrower_data(tmp_path):
    async def go():
        m = Mini(at(10, 0), n=80, replicas=1)
        svc, lines = _service(m, heartbeat_path=str(tmp_path / "hb.json"), heartbeat_s=0.05,
                              metrics_interval_s=0.2, drain_timeout_s=900)
        stop = asyncio.Event()
        task = asyncio.create_task(svc.run(stop))
        await asyncio.sleep(0.6)
        healthy = check(str(tmp_path / "hb.json"))
        stop.set()
        await task
        return lines, healthy
    lines, healthy = run(go())
    assert healthy[0], healthy
    docs = [json.loads(x) for x in lines]
    names = {mm["Name"] for d in docs for mm in d["_aws"]["CloudWatchMetrics"][0]["Metrics"]}
    assert {"DialsStarted", "Vendor429", "DialTimeouts", "DueBacklog", "InFlightCalls", "CallingWindowOpen"} <= names
    assert sum(d["DialsStarted"] for d in docs) > 0
    assert not any(PHONE_RE.search(x) for x in lines)


class _Agent(BaseHTTPRequestHandler):
    calls = []

    def do_PUT(self):
        n = int(self.headers.get("Content-Length", 0))
        _Agent.calls.append((self.path, json.loads(self.rfile.read(n))))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *a):
        pass


def test_task_protection_talks_to_the_ecs_agent_endpoint():
    _Agent.calls = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Agent)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        tp = TaskProtection(agent_uri=f"http://127.0.0.1:{srv.server_address[1]}", expires_min=15, refresh_s=300)
        assert tp.want(True, now=0)
        assert not tp.want(True, now=100)          # unchanged, not yet due for refresh
        assert tp.want(True, now=301)              # refresh before expiry
        assert tp.want(False, now=302)
    finally:
        srv.shutdown()
    assert [c[1] for c in _Agent.calls] == [
        {"ProtectionEnabled": True, "ExpiresInMinutes": 15},
        {"ProtectionEnabled": True, "ExpiresInMinutes": 15},
        {"ProtectionEnabled": False}]
    assert all(c[0] == "/task-protection/v1/state" for c in _Agent.calls)
    assert TaskProtection(agent_uri="").want(True) is False     # outside ECS: no-op


def test_drain_wakes_a_dispatcher_waiting_for_admission():
    # A worker waiting out a long trunk cooldown must hand its claim back as soon as the drain starts.
    from pacer.scheduler import QueueItem

    async def go():
        m = Mini(at(10, 0), n=1)
        now = m.clock.now()
        (bid, seq), = await m.store.claim_due(now, m.cfg)
        m.store.db.execute("INSERT OR REPLACE INTO trunk_state (trunk_id, cooldown_until) VALUES (?, ?)",
                           (m.cfg.trunk_id, now.timestamp() + 3600))       # 3 s real at 1200x
        task = asyncio.create_task(m.dispatcher.handle(QueueItem(bid, now, seq)))
        await asyncio.sleep(0.05)
        m.dispatcher.draining = True
        await asyncio.wait_for(task, timeout=1.0)
        return m.dispatcher.metrics["released"], (await m.store.get(bid)).status
    assert run(go()) == (1, "pending")
