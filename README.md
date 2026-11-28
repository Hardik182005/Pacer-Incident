# VOIZ Pacer: INC-2411 fix

**Walkthrough video (5:37):** https://youtu.be/6EFtE1num34

The pacer decides **who gets called, when, and how fast** in an outbound collections
campaign run by an AI voice agent. It sits between the borrower book (database) and the
telephony vendor (SIP trunk).

```
 borrowers DB ──► Scheduler (x2 replicas) ──► queue ──► Dispatcher workers ──► Telephony vendor
                  claims due rows under a lease      admitted in the DB        40 channels, 30 starts / 60 s
```

On 24-Nov the Lender A campaign called borrowers twice within minutes, called one borrower
again right after they promised to pay, called after 19:00, and lost most of its throughput
by mid-morning. This repository holds the fixed service, the tests that reproduce each fault
on the original code, the infrastructure review, and the evidence.

- **What happened, why, and what changed:** [REPORT.md](REPORT.md) (6 pages, with file/line
  anchors, a before/after table, alarms, cost and the 50-lender design).
- **How AI tools were used and checked:** [AI_LOG.md](AI_LOG.md).
- **The incident as reported:** [INCIDENT.md](INCIDENT.md).

## Approach in one paragraph

Each borrower row moves `pending → queued → in_progress → done` (or `review`) under a
`claim_seq` fencing token with leases, so a replica, a restart or a late worker cannot
enqueue or dial the same borrower twice. The decision to start a call (calling window,
attempt cap, channel count, the vendor's 30-per-60 s start quota and a trunk cooldown)
happens in one database transaction at transaction time, and the window is checked again
at dial time, not only when the row is queued. Every call has a hard timeout, so a hung
INVITE frees its channel. A vendor 429 refunds the attempt and retries later. A call whose
result was lost (lease reaped, unexpected error) goes to `review` and is never redialled
automatically. Logs carry no phone numbers, and a redacting formatter catches what slips
through. The service drains on SIGTERM, reports real health, emits CloudWatch EMF metrics
and holds ECS scale-in protection while calls run.

## Layout

| Path | What it is | Changed? |
|---|---|---|
| `pacer/` | The service | Yes |
| `pacer/telephony.py` | Mock vendor, behaves like the vendor's API docs | **No, byte-identical** |
| `sim/report.py` | Measurement harness: reads vendor CDRs and the DB | **No, byte-identical** |
| `sim/run_campaign.py` | Replays one calling day (07:55–20:00 IST) in about 40 s | Additive flag only (`--timeline`) |
| `sim/alarm_replay.py` | Applies the CloudWatch alarm rules to a `--timeline` file | New |
| `tests/` | Original tests plus regression tests for every fault | Yes |
| `infra/main.tf` | Production AWS stack (ECS Fargate, SQS, RDS, IAM, CloudWatch), now `ap-south-1` | Yes |
| `Dockerfile`, `.env.example` | Container build; placeholder settings only | Yes |
| `docs/evidence/` | Aggregate before/after results and alarm-replay timelines | New |
| `docs/cost_model.py`, `docs/render_report.py` | Cost arithmetic; report page-limit check | New |

Protected-file SHA-256 (LF line endings, pinned by `.gitattributes`):

```
c1727cf04ed8746a04bbacc8359a22791eb72854326efdc486184e6d66949f28  pacer/telephony.py
6edc52f845ca80e03ff6246b80c0fbb991e6f3a7b8dbe6037f0ebb6d55ed1342  sim/report.py
```

Check with `sha256sum pacer/telephony.py sim/report.py` (Linux, WSL, Git Bash) or
`Get-FileHash pacer\telephony.py, sim\report.py` (PowerShell).

## Prerequisites

- Python 3.11 or newer. Tested with 3.13.2 on Windows 11. The service uses only the
  standard library; tests need pytest. On Windows, `requirements.txt` also installs `tzdata`,
  because Windows has no time-zone database and `ZoneInfo("Asia/Kolkata")` fails without it.
  A fresh clone found this; the original snapshot had the same gap.
- Optional: Terraform 1.6+ for the static infra checks (validated with 1.15.8 and AWS
  provider 6.74.0); `markdown`, `pypdf` and Chrome or Edge for the report page check.
- No AWS account, Docker daemon, network or real telephony is needed, and nothing here
  deploys anything.

## Setup

Linux, macOS or WSL:

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

Windows PowerShell:

```powershell
py -3 -m venv .venv
.venv\Scripts\Activate.ps1          # if blocked: Set-ExecutionPolicy -Scope Process RemoteSigned
pip install -r requirements.txt
```

## Tests

```bash
python -m pytest -q                 # 49 passed, about 15 s
```

| Test file | Incident symptom it pins down |
|---|---|
| `test_dispatch_safety.py` | Duplicate dials across replicas, a dial after a PTP, the attempt cap, leaked channels after a hung call, 429 storms, late or lost results, lender isolation |
| `test_calling_window.py`, `test_compliance.py` | Starts only in `[08:00, 19:00)` IST, including a queue built at 18:59 and a stalled event loop |
| `test_leases.py` | Lease reaping, fencing, a late PTP after a reaped lease, `review` for lost results |
| `test_lifecycle.py` | SIGTERM drain, health check, EMF metrics without borrower data, ECS task protection |
| `test_redaction.py` | Phone numbers, DSN credentials, tokens and emails masked in logs |
| `test_retry.py`, `test_slots.py` | Retry timing; slot accounting raises on a double release |

To see the same tests fail on the original code, run them in a scratch worktree:

```bash
git worktree add --detach ../pacer-orig-tests 12deaac
rm -rf ../pacer-orig-tests/tests && cp -r tests ../pacer-orig-tests/tests
(cd ../pacer-orig-tests && python -m pytest -q -p no:cacheprovider --continue-on-collection-errors)
git worktree remove --force ../pacer-orig-tests
```

Result on 2026-11-28: 28 failed, 10 passed, and 2 files (`test_lifecycle.py`,
`test_redaction.py`) cannot import because the original has no drain, health or redaction
code. The nine behavioural tests in `test_dispatch_safety.py` are the direct evidence. Some
lease tests fail only because the original has no lease or `review` API.

## Run a simulated day

```bash
mkdir -p out                        # PowerShell: New-Item -ItemType Directory -Force out
python -m sim.run_campaign --seed 7 --log out/fixed7.log --json out/fixed7.json
```

The JSON writer does not create folders, so make `out/` first. Use a new file name per
run, because the logger truncates a reused log file.

| Flag | Default | Meaning |
|---|---|---|
| `--seed` | 7 | Borrower book and call outcomes |
| `--borrowers` | 8000 | Borrowers due today |
| `--concurrency` | 40 | Licensed SIP channels (also the worker count unless `--workers` is set) |
| `--workers` | = concurrency | Dispatcher coroutines |
| `--replicas` | 2 | Scheduler replicas (the incident ran two) |
| `--hang-rate` | 0.02 | Share of calls whose INVITE never returns |
| `--speed` | 1200 | Simulated seconds per real second |
| `--log` | `logs/pacer.log` | Service log (git-ignored) |
| `--json` | none | Write the `sim/report.py` result to this path |
| `--timeline` | none | Write 5-minute aggregates for `python -m sim.alarm_replay` |

**Expected kind of output.** A report with `dials_placed`, `vendor_429s`, `reached_rpc`,
`ptp_borrowers`, `never_dialed`, `stuck_in_progress`, the four harm counters
(`dup_dials_within_10min`, `dials_after_ptp`, `borrowers_over_attempt_cap`,
`out_of_window_dials`), `attempts_burned_without_dial`, `log_lines_with_phone_numbers`,
`latest_dial`, and hourly dials and queue depth. On the fixed code expect about 10.5–12k dials
at 40 channels, every harm counter, `stuck_in_progress` and the PII count at 0, the last dial
just before 19:00, and zero to a few hundred refunded 429s. On the original expect a few
thousand dials or fewer, dialing that dies before evening with 40 rows stuck, nonzero harm
counters and thousands of log lines with phone numbers. Exact counts vary between runs (below).

## Original versus fixed: how the evidence was measured

The original is commit `12deaac` (the organizer snapshot with secrets and PII examples
removed; its `pacer/`, `sim/` and `tests/` are identical to the snapshot). Measure both with
the same flags, one run at a time, on an otherwise idle machine:

```bash
git worktree add ../pacer-orig 12deaac
cp sim/run_campaign.py ../pacer-orig/sim/       # only to get --timeline; the report is unchanged
cd ../pacer-orig
python -m sim.run_campaign --seed 7 --log ../orig7.log --json ../orig7.json --timeline ../orig7_timeline.json
cd -
python -m sim.run_campaign --seed 7 --log out/fixed7.log --json out/fixed7.json --timeline out/fixed7_timeline.json
python -m sim.alarm_replay ../orig7_timeline.json
python -m sim.alarm_replay out/fixed7_timeline.json
git worktree remove ../pacer-orig
```

The original writes borrower phone numbers to its log. Keep that log outside the repo and
delete it after counting. The scenarios behind the committed table, with their flags, are in
`SCENARIOS` in `docs/evidence/summarize.py`:

```bash
python docs/evidence/summarize.py               # prints the before/after table in REPORT.md
```

`hang0_7` (`--hang-rate 0`) matters. With hangs on, the original stops dialing before 19:00
because hung calls leak every channel, so its zero after-hours count proves nothing. With
hangs off it keeps dialing and places 1,144 calls after 19:00.

## Alarms, cost and infrastructure checks

```bash
python -m sim.alarm_replay docs/evidence/replay/orig7_timeline.json   # stall pages 09:05
python docs/cost_model.py                                             # today and 500k dials/day, USD and INR
terraform -chdir=infra init -backend=false
terraform -chdir=infra validate
terraform fmt -check -recursive infra
pip install markdown pypdf && python docs/render_report.py            # fails if REPORT.md > 6 pages or Part D > 1.5
```

`docker build .` is expected to work but was **not** run here (no Docker daemon on the
build host).

## Configuration that matters

All in `pacer/config.py` (`PacerConfig`). Defaults are the values measured in REPORT.md.

| Setting | Default | Why it is set this way |
|---|---|---|
| `window_start`, `window_end` | 08:00, 19:00 (end-exclusive) | Calling hours in IST |
| `start_cutoff_margin_s` | 60 | No new start in the last minute, which covers check-to-vendor latency |
| `max_attempts_per_day` | 3 | Starter's cap. A refunded 429 does not count. |
| `dial_timeout_s` | 600 | Hard cap per call, so a hung INVITE frees its channel |
| `vendor_start_limit`, `admission_headroom_starts`, `admission_window_pad_s` | 30, 2, 5.0 | Admit at most 28 starts per 65 s, under the vendor's 30 per 60 s |
| `rate_limited_retry_s` | (20, 90) | Jittered retry after a 429, plus a 5 s trunk cooldown |
| `queued_lease_s`, `call_lease_grace_s` | 1800, 120 | When a claimed or in-progress row is reaped |
| `quarantine_timeouts` | False | Set True if the vendor can connect a call it never answered, so timeouts go to `review` too |
| `lender_id`, `trunk_id` | `LENDER_A`, `trunk-1` | Every claim, reap and dial is scoped to one lender and trunk |

## Operating it

- **`review` rows.** A call whose result was lost (lease reaped mid-call, unexpected dial
  error) is held in `review` and never redialled automatically. A late result from the
  original worker settles it. Otherwise a CDR reconciliation job settles it, and that job is
  **not built yet** (REPORT §6). Until then such a borrower is under-called that day, never
  over-called.
- **Alarms** (`infra/main.tf:573-737`, each 1 of 1 on a 300 s period, so each pages within
  10 minutes):

  | Alarm | Fires when |
  |---|---|
  | `stalled` | Window open, backlog ≥ channels and starts below half the expected 5-minute rate (44 at 40 channels; normal is 88). `channel_seconds_per_start` sets the expected rate. |
  | `cdr-customer-harm` | A harm count from CDR reconciliation is above 0. Missing data counts as breaching, and the emitter is not built, so this alarm sits in ALARM until the job exists. Until then, audit the vendor CDRs by hand every hour. |
  | `vendor-429` | More than 50 vendor 429s in 5 minutes |
  | `unknown-outcomes` | More than 10 lost or unknown results in 5 minutes |
  | `dlq-not-empty` | Any message in the dead-letter queue |

  Replayed offline: on the original day the stall alarm pages at 09:05 and the harm and 429
  alarms at 08:05. A `--workers 10` day at 24% of normal throughput pages at 08:05. No fixed
  40-channel day pages. The c120 experiment pages once, on its 08:00 ramp.
- **Deploys.** Tasks hold ECS scale-in protection while calls run, so a rolling deploy
  waits until the last call ends: about 19:10, because starts stop at 18:59 and a call can
  last 600 s. Gate the deploy on zero calls in flight, not on the clock. A daytime hotfix
  drains each old task for 100 s (`stopTimeout` 120 s). A call with more than 100 s left is
  abandoned without a hang-up, keeps its channel counted until its lease expires, then waits
  in `review`.
- **Reopen INC-2411** on any of the criteria at the end of REPORT §6.

## Known limits

- Postgres locking is designed (`store.py:22-35`) but was run only on SQLite. SQS, the DLQ
  and CloudWatch were not exercised.
- Not implemented: the daily attempt reset, an SQS outbox, a pre-send deadline check, a
  `review`-age metric, the CDR reconciliation job and its harm emitter.
- A 429 costs the borrower its queue position. 7–13 borrowers per capacity-bound run went
  undialed for that reason.
- A failed ECS protection request is only logged as a warning; there is no metric for it.
- The channel count is per lender (one trunk per lender deployment). A second trunk for the
  same lender needs a trunk column on call rows.
- One trunk is channel-bound at about 17.6 starts per minute. Doubling demand needs a second
  vendor quota, not more workers. The `--concurrency 120` runs are an experiment, not a
  recommendation.

## How the work was reviewed

Claude Code (Opus 5.5) wrote and tested the fix. Carbon, an independent reviewer run by the
candidate, reviewed commit `b8322d6` and reran the simulator on its own machine. Five of its
nine findings changed code in `af1bf88`: lost results held in `review`, lender-scoped
queries, transaction-time claims, wider log redaction and waking the dispatcher on drain.
Every finding was re-derived from the code before any change, and Carbon's patch was used as
a reference, not applied. [AI_LOG.md](AI_LOG.md) has the prompts, the verdict on each
finding, and every AI mistake with its correction.

## Commit history

Each commit is one coherent change with its measurement in the message:

| Commit | Change |
|---|---|
| `12deaac` | Original snapshot, secrets and PII examples replaced by markers |
| `92b496f` | Fencing, leases, atomic admission, window at dial time, hard timeout, 429 refund |
| `ac12d74` | SIGTERM drain, health check, EMF metrics, scale-in protection |
| `1be11e9` | Infrastructure moved to ap-south-1, secrets and IAM gaps closed |
| `9109cf5` | Alarm replay, and a stall alarm that can actually fire |
| `1d1f66a` | The 429 test runs at 120× so timer lag cannot fake a 429 |
| `b475970` | Stall alarm pages within 10 minutes; aggregate evidence published |
| `b8322d6` | Backup replication to Hyderabad |
| `cc186fe` | Admission on transaction time; a late PTP after a reaped lease still counts |
| `675f049` | Evidence rerun on the corrected store |
| `8451736` | Every alarm 1 of 1 on 300 s |
| `af1bf88` | `review` status, lender scoping, wider redaction, drain wake (Carbon review) |
| `20603ff` | REPORT.md and its page-limit check |

Later commits add this README and AI_LOG.md, then fixes from two independent critiques:
a lender-scoped channel count, a stall alarm based on expected starts, and a harm alarm that
pages when its feed is missing (`git log --oneline`).

## Where the evidence is

| Path | Contents |
|---|---|
| `docs/evidence/original/*.json`, `docs/evidence/fixed/*.json` | `sim/report.py` aggregates for seven matched scenarios. No borrower data. |
| `docs/evidence/replay/*_timeline.json` | 5-minute aggregates for the alarm replay |
| `docs/evidence/summarize.py` | Builds the REPORT table and records when and how each set was run |
| `tests/` | Reproductions that fail on `12deaac` and pass here |
| Commit messages | What each change fixed and the measurement that showed it |

## Assumptions

- The vendor's start quota is 30 per rolling 60 s per trunk and 40 channels, as
  `pacer/telephony.py` implements. The pacer admits 28 per 65 s to leave room for clock skew.
- The calling window is 08:00–19:00 IST, end-exclusive, with no new start in the last 60 s.
  Three attempts per borrower per day is the starter's configuration, not a legal claim.
- One pacer deployment and one trunk serve one lender (`lender_id`). Every query is scoped to it.
- Costs use public ap-south-1 list prices read on 2026-11-28 and an assumed ₹85/USD.
  Telephony, model and staffing costs are excluded.

## Local versus production

| Here | Production | What does not carry over |
|---|---|---|
| SQLite, one connection | RDS PostgreSQL | Locking: Postgres needs `SELECT … FOR UPDATE SKIP LOCKED` and `now()` in the same transaction (`store.py:22-35`). SQLite results say nothing about Postgres isolation. |
| `asyncio.Queue` | SQS | Redelivery, visibility timeout and the DLQ. The row lease, not the message, is the source of truth. |
| `MockTelephony` | The vendor's SIP/API | A real vendor can accept a call and lose the response. That is why lost results go to `review` for CDR reconciliation. |
| `SimClock` at 1200× | Wall clock | Timer lag. Real time is far less sensitive. |
| One process | 2+ ECS tasks | Channel and start admission live in the database, so they are shared by every task that uses it. The in-process `SlotPool` is a local guard only, not a distributed limiter. |
| EMF lines on stdout | CloudWatch metrics and alarms | Alarm timing was replayed offline (`sim/alarm_replay.py`), not observed in CloudWatch. |

Nothing was deployed, no real call was placed, and no AWS API was called.

## Windows and WSL notes

- **Timer resolution.** Windows timers tick every 15.6 ms, about 19 simulated seconds at
  1200×. Expect ±10% run-to-run drift, the last dial at 18:58–18:59 rather than 18:59:59, and a
  few refunded 429s when event-loop lag pushes a 31st start into the vendor's window. The same
  seed does not give identical counts twice. Compare runs on one machine, run them one at a
  time, and use several seeds. A lower `--speed` gives finer simulated time but a longer run.
  A fresh clone of `1cc4b46` (new venv, `pip install -r requirements.txt`), run while another
  process loaded the CPU, gave 10,478 dials and 79 refunded 429s, with every harm counter,
  `stuck_in_progress` and the PII count at 0, and 49 tests passing.
- **Line endings.** `.gitattributes` keeps LF in every checkout, so the protected-file hashes
  above match on Windows clones too.
- **Console encoding.** If a script fails on a non-ASCII character in PowerShell, set
  `$env:PYTHONIOENCODING = "utf-8"`.
- **WSL.** Use the Linux commands. Clone inside the WSL filesystem (`~/…`), not `/mnt/c`,
  for faster I/O. Timing under WSL was not measured.

## Security

- `.env` is git-ignored and never committed. `.env.example` holds placeholders. In AWS,
  `DB_URL` and `VENDOR_API_KEY` come from Secrets Manager through the task definition.
- The original snapshot shipped a populated `.env` (a vendor key and a database URL with a
  password), the same secrets as literals in `infra/main.tf`, and a borrower's name, phone and
  amount in an `INCIDENT.md` example log line. These were replaced with markers before the
  first commit (`12deaac`) and are not in this repository's history. Treat any credential from
  the original handoff as exposed and rotate it.
- Simulator logs from the original code contain phone numbers. `logs/*.log` is git-ignored.
