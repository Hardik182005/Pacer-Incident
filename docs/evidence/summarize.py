"""Print the before/after table in REPORT.md from the aggregate run reports.

    python docs/evidence/summarize.py

original/*.json: sim/report.py output for the organizer snapshot (commit 12deaac code),
                 run 2026-11-28 ~12:30 IST.
fixed/*.json:    the same command and flags on the pacer/ code of the commit that last changed
                 these files (`git log -1 -- docs/evidence/fixed`), run one after another on an
                 otherwise idle host, 2026-11-28 13:26-13:31 IST.
Same Windows host and Python 3.13.2 for both sets. Flags per scenario are in SCENARIOS.
The JSON files hold aggregates only. replay/*_timeline.json are 5-minute aggregates from
the additive --timeline flag, read by sim/alarm_replay.py.
"""
import json
from pathlib import Path

HERE = Path(__file__).parent
SCENARIOS = {
    "default7": "--seed 7",
    "default29": "--seed 29",
    "stress29": "--seed 29 --replicas 3 --hang-rate 0.05",
    "holdout101": "--seed 101 --replicas 3",
    "c20": "--seed 7 --concurrency 20",
    "c120": "--seed 7 --concurrency 120",
    "hang0_7": "--seed 7 --hang-rate 0",
}
HARM = ("dup_dials_within_10min", "dials_after_ptp", "borrowers_over_attempt_cap", "out_of_window_dials")


def row(name, side):
    r = json.loads((HERE / side / f"{name}.json").read_text())
    harm = "/".join(str(r[k]) for k in HARM)
    return (f"{r['dials_placed']:,}", f"{r['vendor_429s']:,}", f"{r['reached_rpc']:,}", f"{r['ptp_borrowers']:,}",
            f"{r['never_dialed']:,}", str(r["stuck_in_progress"]), harm, str(r["attempts_burned_without_dial"]),
            f"{r['log_lines_with_phone_numbers']:,}", r["latest_dial"][11:16])


if __name__ == "__main__":
    print("| scenario | side | dials | 429s | reached | PTP | never dialed | stuck | dup/after-PTP/over-cap/after-hours"
          " | burned | PII lines | last dial |")
    print("|---|---|---:|---:|---:|---:|---:|---:|---|---:|---:|---|")
    for name, flags in SCENARIOS.items():
        for side in ("original", "fixed"):
            print(f"| {name} `{flags}` | {side} | " + " | ".join(row(name, side)) + " |")
