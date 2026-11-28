"""Replay the paging alarms in infra/main.tf against a simulated day.

    python -m sim.run_campaign --seed 7 --timeline out/timeline.json
    python -m sim.alarm_replay out/timeline.json

The timeline holds 5-minute aggregates only (CDR starts and CDR-side harm,
vendor 429s, due backlog, rows in progress). This script applies the same
rules as the CloudWatch alarms, so the original and fixed pacer can be
compared on the same signals. The DLQ alarm has no simulator equivalent.
Hung CDRs stand in for DialTimeouts + ReapedCallLeases (alarm 4).
"""
import json
import sys
from datetime import datetime, timedelta

from pacer.compliance import may_start_call
from pacer.config import PacerConfig


def evaluate(doc: dict) -> dict:
    cfg = PacerConfig(max_concurrency=doc["max_concurrency"])
    step = timedelta(seconds=doc["bucket_s"])
    rows = doc["rows"]
    c = cfg.max_concurrency
    for r in rows:
        t = datetime.fromisoformat(r["bucket_start"])
        r["window"] = may_start_call(t, cfg) or may_start_call(t + step - timedelta(seconds=1), cfg)
        r["stall_breach"] = (r["window"] and r.get("due_backlog", 0) >= c and r["dials"] < c / 4)
        r["harm"] = r["outside_window"] + r["after_ptp"] + r["dup_10min"] + r["over_cap"]

    def first(pred):
        for i in range(len(rows)):
            if pred(i):
                return i
        return None

    def page_at(i):
        return None if i is None else (datetime.fromisoformat(rows[i]["bucket_start"]) + step).strftime("%H:%M")

    stall = first(lambda i: i >= 1 and rows[i - 1]["stall_breach"] and rows[i]["stall_breach"])   # 2 of 2
    harm = first(lambda i: rows[i]["harm"] > 0)
    v429 = first(lambda i: i >= 2 and sum(rows[j]["vendor_429"] > 5 for j in (i - 2, i - 1, i)) >= 2)
    unknown = first(lambda i: i % 3 == 2 and sum(rows[j]["hung"] for j in (i - 2, i - 1, i)) > 20)
    closed = [r for r in rows if not r["window"]]
    evening = first(lambda i: rows[i]["outside_window"] > 0)
    return {
        "stalled_first_page": page_at(stall),
        "stalled_breach_buckets": sum(r["stall_breach"] for r in rows),
        "stall_onset": next((r["bucket_start"][11:16] for r in rows if r["stall_breach"]), None),
        "cdr_harm_first_page": page_at(harm),
        "cdr_harm_buckets": sum(r["harm"] > 0 for r in rows),
        "first_out_of_window_page": page_at(evening),
        "vendor_429_first_page": page_at(v429),
        "unknown_outcomes_first_page": page_at(unknown),
        "quiet_buckets": len(closed),
        "quiet_buckets_with_backlog": sum(r.get("due_backlog", 0) > 0 for r in closed),
        "quiet_stall_breaches": sum(r["stall_breach"] for r in closed),
        "rows": rows,
        "stall_index": stall,
    }


def main(argv):
    doc = json.load(open(argv[1]))
    res = evaluate(doc)
    rows = res.pop("rows")
    i = res.pop("stall_index")
    for k, v in res.items():
        print(f"{k:30s} {v}")
    if i is not None:
        print("\nstall replay (5-minute buckets ending at the page):")
        print(f"{'bucket':>8s} {'window':>6s} {'due':>6s} {'in_prog':>7s} {'dials':>5s} {'429':>4s} {'breach':>6s}")
        for r in rows[max(i - 3, 0):i + 1]:
            print(f"{r['bucket_start'][11:16]:>8s} {int(r['window']):>6d} {r.get('due_backlog', 0):>6d} "
                  f"{r.get('in_progress', 0):>7d} {r['dials']:>5d} {r['vendor_429']:>4d} {int(r['stall_breach']):>6d}")


if __name__ == "__main__":
    main(sys.argv)
