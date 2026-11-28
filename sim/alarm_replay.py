"""Replay the paging alarms in infra/main.tf against a simulated day.

    python -m sim.run_campaign --seed 7 --timeline out/timeline.json
    python -m sim.alarm_replay out/timeline.json

The timeline holds 5-minute aggregates only (CDR starts and CDR-side harm,
vendor 429s, due backlog, rows in progress). This script applies the same
rules as the CloudWatch alarms, so the original and fixed pacer can be
compared on the same signals. Every rule is 1 of 1 on a 300 s period, so a
page lands at the end of the first breaching bucket; CloudWatch adds about a
minute of EMF ingestion and evaluation on top. The DLQ alarm has no simulator
equivalent.

Alarm 4 counts hung CDRs as DialTimeouts. A hung call only becomes a timeout
dial_timeout_s after it started, so its count is moved forward by that much:
the replay sees it when CloudWatch would.
"""
import json
import sys
from datetime import datetime, timedelta

from pacer.compliance import may_start_call
from pacer.config import PacerConfig

VENDOR_429_PER_5MIN = 50       # infra/main.tf alarm 3: a third of the 150-start 5-minute quota rejected
UNKNOWN_PER_5MIN = 10          # infra/main.tf alarm 4: ~9% of a 40-channel trunk's 5-minute starts
CHANNEL_SECONDS_PER_START = 136  # infra/main.tf var.channel_seconds_per_start (fixed default7)


def stall_min_starts(cfg: PacerConfig, bucket_s: int = 300) -> int:
    """infra/main.tf local.stall_min_starts: half the expected starts in a bucket."""
    limit = cfg.vendor_start_limit - cfg.admission_headroom_starts
    admitted = bucket_s * limit / (cfg.vendor_start_window_s + cfg.admission_window_pad_s)
    return int(min(cfg.max_concurrency * bucket_s / CHANNEL_SECONDS_PER_START, admitted) // 2)


def evaluate(doc: dict) -> dict:
    cfg = PacerConfig(max_concurrency=doc["max_concurrency"])
    step = timedelta(seconds=doc["bucket_s"])
    lag = cfg.dial_timeout_s // doc["bucket_s"]
    rows = doc["rows"]
    c = cfg.max_concurrency
    floor_starts = stall_min_starts(cfg, doc["bucket_s"])
    for i, r in enumerate(rows):
        t = datetime.fromisoformat(r["bucket_start"])
        r["window"] = may_start_call(t, cfg) or may_start_call(t + step - timedelta(seconds=1), cfg)
        r["stall_breach"] = (r["window"] and r.get("due_backlog", 0) >= c and r["dials"] < floor_starts)
        r["harm"] = r["outside_window"] + r["after_ptp"] + r["dup_10min"] + r["over_cap"]
        r["timeouts"] = rows[i - lag]["hung"] if i >= lag else 0

    def first(pred):
        return next((i for i, r in enumerate(rows) if pred(r)), None)

    def hhmm(i, end=False):
        if i is None:
            return None
        t = datetime.fromisoformat(rows[i]["bucket_start"])
        return (t + step if end else t).strftime("%H:%M")

    rules = {
        "1_stalled": lambda r: r["stall_breach"],
        "2_cdr_harm": lambda r: r["harm"] > 0,
        "3_vendor_429": lambda r: r["vendor_429"] > VENDOR_429_PER_5MIN,
        "4_unknown_outcomes": lambda r: r["timeouts"] > UNKNOWN_PER_5MIN,
    }
    closed = [r for r in rows if not r["window"]]
    out = {}
    for name, pred in rules.items():
        i = first(pred)
        out[name] = {"onset": hhmm(i), "page": hhmm(i, end=True),
                     "breach_buckets": sum(bool(pred(r)) for r in rows),
                     "closed_window_breaches": sum(bool(pred(r)) for r in closed)}
    evening = first(lambda r: r["outside_window"] > 0)
    out["first_out_of_window_page"] = hhmm(evening, end=True)
    out["peak_429_per_5min"] = max(r["vendor_429"] for r in rows)
    out["peak_timeouts_per_5min"] = max(r["timeouts"] for r in rows)
    out["quiet_buckets"] = len(closed)
    out["quiet_buckets_with_backlog"] = sum(r.get("due_backlog", 0) > 0 for r in closed)
    out["rows"] = rows
    out["stall_index"] = first(rules["1_stalled"])
    return out


def main(argv):
    doc = json.load(open(argv[1]))
    res = evaluate(doc)
    rows = res.pop("rows")
    i = res.pop("stall_index")
    for k, v in res.items():
        print(f"{k:28s} {v}")
    if i is not None:
        print("\nstall replay (5-minute buckets ending at the page):")
        print(f"{'bucket':>8s} {'window':>6s} {'due':>6s} {'in_prog':>7s} {'dials':>5s} {'429':>4s} {'breach':>6s}")
        for r in rows[max(i - 3, 0):i + 1]:
            print(f"{r['bucket_start'][11:16]:>8s} {int(r['window']):>6d} {r.get('due_backlog', 0):>6d} "
                  f"{r.get('in_progress', 0):>7d} {r['dials']:>5d} {r['vendor_429']:>4d} {int(r['stall_breach']):>6d}")


if __name__ == "__main__":
    main(sys.argv)
