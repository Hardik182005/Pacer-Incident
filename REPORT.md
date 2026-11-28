# INC-2411: VOIZ Pacer root cause, fix and way forward

Lender A collections campaign, 24 Nov 2026. Original code: commit `12deaac`, the organizer snapshot with secrets redacted. Fix: the commits after it (`git log --oneline 12deaac..`). All numbers come from the bundled simulator and the unmodified `sim/report.py`; `pacer/telephony.py` and `sim/report.py` are byte-identical to the snapshot. Raw aggregates are in `docs/evidence/`, and `python docs/evidence/summarize.py` rebuilds section 3. Nothing was deployed. "Simulated" means measured here; "hypothesis" means not reproducible here. Page count: `python docs/render_report.py`.

## Summary

- **Two defects caused the outage and most of the harm.**
  1. A hung call leaked its channel forever. `asyncio.TimeoutError` was never caught, so the pacer slowly ran out of its 40 channels: about 800 dials in the first hour, barely dialing by 11:00.
  2. Work was never claimed. Every scheduler replica, task and stale queue copy could dial any borrower that looked due. That gave duplicate calls, calls after a promise to pay (PTP) and calls after 19:00.
- **A third defect made both worse.** Each process paced itself against a per-trunk vendor quota, and the attempt was charged before the vendor accepted the call. Every 429 burned one of the borrower's three daily attempts and was requeued in a hot loop, the likely source of the CPU that triggered the 2→6 scale-out.
- **The fix:** a database claim with a fencing token; one atomic `begin_dial` that re-checks eligibility, lender, window, cap and trunk capacity before reserving the attempt; a bounded call timeout; `review` for lost results, never redialed blindly; a 429 refund with jittered retry; a SIGTERM drain with scale-in protection; no PII in logs.
- **Results.** On seven matched scenarios the fixed pacer has zero duplicate, post-PTP, over-cap and after-hours dials, zero stuck rows and zero PII log lines. It places 6.2× the dials (11,616 vs 1,876 on seed 7) and gets 6.7× the PTPs.
- **Do not raise `max_concurrency` from 40 to 120.** On the original code it produced 20,125 vendor 429s and 406 duplicate dials. On the fixed code it adds only 25–32%, because the vendor's 30 starts per minute becomes the limit. Doubling throughput needs a second vendor quota (section 5).

## 1. Root causes (Part A)

Original anchors are `file:line` in `git show 12deaac:<file>`; fix anchors are in the current tree. "Orig default7" means `python -m sim.run_campaign --seed 7` on the original code. **Wrong claims:** "nothing is stuck in the DB", "more channels means more throughput", and "health checks were green" as proof of health. **Misleading:** GLM latency (an effect), "CPU was high" (most likely the 429 loop, not load), and the original's zero after-hours dials (dialing had died).

| Reported symptom | Root cause (original) | Evidence | Fix |
|---|---|---|---|
| Called twice within minutes | Two scheduler replicas each `fetch_due` + `put` with no claim (`scheduler.py:38-40`, `store.py:77-84`). The dispatcher checks status, awaits, then marks (`dispatcher.py:28`, `:32-35`), so two copies both pass. A 429 re-puts the item (`:44-48`). | Simulated: 149 dials within 10 min of the previous one on orig default7, 54 on holdout101. | Conditional claim with a `claim_seq` fencing token (`store.py:171`). `begin_dial` re-reads status and token and reserves the attempt in one transaction (`store.py:206`). |
| Called again right after a PTP | The same stale copies. The status read at `dispatcher.py:28` is not atomic with the dial. | Simulated: 150 dials after a PTP (default7). | `begin_dial` returns `stale` unless the row is still `queued` with the same token. Test: `tests/test_dispatch_safety.py:36`. |
| CDR calls at 19:20 and 19:41 | `compliance.py:9` compares hours inclusively (`start.hour <= now.hour <= end.hour`), so 19:59 passes. The window is checked only at enqueue (`scheduler.py:34`), so a queue built at 18:59 drains after 19:00. | Simulated: 1,144 after-hours dials, the last at 20:03, with hangs off (`--hang-rate 0`); 26 at c120. Orig default7 shows 0 only because dialing had died by 17:53. | Window `[08:00, 19:00)` IST, end-exclusive and timezone-aware (`compliance.py:24`). Re-checked at vendor start with a 60 s margin (`compliance.py:30`, `config.py:29`). |
| Dials/hour cliff; "nothing stuck in DB"; restart recovered about 2 h | `wait_for` on the vendor call catches only `RateLimited` and `TelephonyError` (`dispatcher.py:40-50`). A hung INVITE raises `TimeoutError`, the worker logs "unhandled error", the slot taken at `:31` is never released, and the row stays `in_progress`. | Simulated: hourly dials on orig default7 were 800, 431, 208, 118, 98, 82, 64, 30. Every original run at 40 channels ends with 40 rows stuck `in_progress`, so "nothing stuck" was wrong. With hangs off there is no cliff (13,266 dials). A 2% hang rate at ~800 dials/h leaks 16 channels/h: all 40 gone in 2–3 h, matching the restarts. | Timeout settles the row as `timeout_unknown`: attempt counted, normal backoff (`dispatcher.py:97-101`). The slot is a context manager (`slots.py:31`), and `release` without `acquire` raises (`slots.py:24`). An expired call lease moves the row to `review` (`store.py:366`). |
| GLM p95 latency rose at 10:30 | Not reproducible: the simulator has no LLM, and the cliff reproduces without one. | Hypothesis: hung calls inflate per-call latency (an effect). Check Langfuse for the stuck call ids. | None needed. |
| 3/3 attempts used with 0–1 rings | The attempt is incremented before the vendor call (`dispatcher.py:33`) and not refunded on 429 (`:44-48`). Each task paces alone against a per-trunk quota (`slots.py`, one pool per process). | Simulated: 381 vendor 429s and 193 attempts burned without a dial (default7). | Trunk-wide admission in `begin_dial`: `in_progress` rows below the channel count, and at most 28 starts per 65 s from a `dial_starts` table. A 429 refunds the attempt and retries after 20–90 s (`store.py:276`, `dispatcher.py:86-94`). |
| "Bump `max_concurrency` to 120" | It multiplies the 429 storm: each extra slot is another blind request against a 30-per-minute quota. | Simulated at c120 on the original: 20,125 429s, 2,453 attempts burned, 406 duplicates, 26 after-hours dials. | Not adopted. Fixed c120 has zero harm but gains only +25–32%, with up to 8.5% of starts rejected (section 5). |
| DPO: names, mobiles and amounts in a log export | `dispatcher.py:37-38`, `:55` and `:61` log name, phone and amount. `logging_utils.py:5-14` logs to a file only. | Simulated: 4,093 log lines with phone numbers (default7). | Logs carry only ids, attempt and outcome. `RedactingFormatter` is a backstop for phone, email, DSN credentials and tokens, including tracebacks, and it counts what it masks (`LogRedactions`) (`logging_utils.py:17-39`). Output goes to stdout for awslogs. Tests: `test_dispatch_safety.py:86`, `tests/test_redaction.py`. |
| Scale 2→6 at 10:15 on CPU; 30+ calls cut at 18:00 scale-in | CPU target tracking (`infra/main.tf:158-172`) reacted to CPU, most likely from the hot 429 loop (hypothesis: the simulator does not measure CPU). Each task added another 40-channel `SlotPool` against the same 40-channel trunk. On scale-in, `main.py:20-33` has no SIGTERM handling and `stopTimeout` is 30 s (`main.tf:116`), so ECS kills tasks mid-call. | Simulated: three replicas add harm (holdout101, stress29). The kill is not simulated; `tests/test_lifecycle.py` covers the drain. | No autoscaling; 2 tasks for availability. SIGTERM drain: stop claiming, release unstarted claims, wait up to 100 s (`main.py:128-148`). `stopTimeout` 120 s (Fargate max). Scale-in protection while calls are live (`ecs.py:21`, `:47`). |
| Health checks green all day | The container health check is `exit 0` (`main.tf:125`). | Static. | Heartbeat freshness, plus "busy with no progress for 780 s" (`health.py:20`). |
| VAPT reached RDS from the internet; region question | `publicly_accessible = true` (`main.tf:58`), security groups open to `0.0.0.0/0` (`:38`, `:45`), unencrypted (`:60`), no backups (`:61`), password literal (`:57`, redacted here), us-east-1 (`:15`, `:133`). | Static. Borrower data sat in N. Virginia. | Private, Multi-AZ, encrypted with a customer-managed key, `rds.force_ssl`, 14-day backups replicated to Hyderabad, managed master password, ap-south-1 (section 4). |
| CloudWatch Logs bill grows every month | The log group has no `retention_in_days` (`main.tf:68-70`). | Static. | 30-day retention, KMS (`main.tf:361`). |
| (Found, not reported) secrets in the image and task definition | `Dockerfile` ran `COPY . .` with no `.dockerignore`, so `.env` shipped in the image. The DSN and vendor key are literals in the task definition (`main.tf:120-121`). | Static. | Secrets Manager `valueFrom` (`main.tf:511-512`), `.dockerignore`, pinned base image, non-root user. **Rotate the DB password and vendor key now**: both exist in old images and task-definition revisions. |
| (Found, not reported) no tenant boundary | Every row has `lender_id` (`store.py:19`) and the config names a lender (`config.py:33`), but `fetch_due` selects any lender's due rows (`store.py:80`). | Static. In a shared table, Lender A's pacer would call Lender B's borrowers. | Every claim, reap and backlog query filters on `lender_id`. `begin_dial` refuses another lender's row (`store.py:219`). Test: `tests/test_leases.py:140`. |

## 2. Design choices (Part B)

| Issue | Option | For | Against | Decision |
|---|---|---|---|---|
| **Duplicate and stale dials across replicas** | A1. DB claim plus fencing token, then an atomic `begin_dial` | Safe for any replica count and for at-least-once SQS. Stale copies become no-ops. No new infrastructure. | About 4 DB transactions per dial (about 50/s at 500k/day). The vendor does not check our token, so the fence protects everything up to the HTTP send. | **Chosen** |
| | A2. Single leader scheduler plus SQS FIFO deduplication | Simple; one writer. | The FIFO dedup window is 5 min and does not stop a post-PTP stale copy. Failover leaves a gap. A dial-time re-check is still needed. | Rejected |
| | A3. In-process lock or in-flight set | Trivial. | Per process, which is exactly the bug once there are 2–6 tasks. | Rejected |
| **Vendor quota of 30 starts / 60 s per trunk** | B1. Shared admission in the DB: rolling `dial_starts` per trunk (28 per 65 s), channel count from `in_progress` rows | Holds across any task count, failures and deploys. Postgres serializes it with a per-trunk `FOR UPDATE` row (about 0.4 starts/s per trunk). | One more hot row per trunk. Must use the DB clock. | **Chosen** |
| | B2. Per-process token bucket (limit ÷ N) | No coordination. | N changes with scaling and crashes. It under-uses the quota after a task dies and overshoots during a deploy, so it is not a global limiter. | Rejected |
| | B3. React to 429s only (backoff/AIMD) | No state. | Every 429 is a wasted request: the original had 20,125 at c120. Vendors throttle or suspend abusive trunks. | **Backstop** only: refund, 20–90 s jitter, 5 s trunk cooldown |
| **A call whose outcome is unknown (hang, crash)** | C1. Bounded timeout, attempt counted. A timeout backs off normally. A reaped lease or unexpected error goes to `review`, which nothing claims, until a late result or CDR reconciliation settles it. | Frees the channel. A call that may have connected is never redialed blindly. | Under-calls. `review` rows wait for a reconciliation job that is not built. Timeouts are retried by default, because the simulated vendor never connects a hung call; `quarantine_timeouts` holds them too. | **Chosen** |
| | C2. Query the vendor's call status or CDR before deciding | Exact. | This contract has no status API. | Asked of the vendor (section 5) |
| | C3. No timeout; rely on restarts or health checks | None. | This is INC-2411. | Rejected |
| **Shutdown with calls of up to 10 min** | D1. Drain on SIGTERM plus ECS scale-in protection while busy | Scale-in and deploys skip busy tasks. A drain releases unstarted claims and wakes workers waiting for admission. | Deploys during calling hours wait until a task is idle (section 6). | **Chosen** |
| | D2. Longer `stopTimeout` | Simple. | Fargate caps it at 120 s, below a 600 s call. | Insufficient alone |

A forced kill (host failure, out of memory) still cuts live calls. Their leases expire after 600 + 120 s and the rows go to `review`. The attempt stays counted, and a late PTP or refusal still closes the borrower (`tests/test_leases.py:23-92`).

## 3. Before and after (matched runs)

Same Windows host, Python 3.13.2, same flags on both sides, rc=0, runs one after another on an idle host: original about 12:30 IST, fixed 13:26–13:31 IST on commit `af1bf88`. Each cell reads **original → fixed**.

Harm counts: *dup* (a dial within 10 min of the previous one), *after PTP*, *over cap* (borrowers over 3 attempts), *after hours*. *Burned*: attempts charged with no call placed. *PII*: log lines with a phone number.

| Scenario (flags) | Dials | 429s | PTP | Never dialed | Stuck | Dup / after PTP / over cap / after hours | Burned | PII lines | Last dial |
|---|---|---|---|---|---|---|---|---|---|
| default7 (`--seed 7`) | 1,876 → 11,616 | 381 → 12 | 197 → 1,316 | 7,200 → 9 | 40 → 0 | 149/150/0/0 → 0/0/0/0 | 193 → 0 | 4,093 → 0 | 17:53 → 18:59 |
| default29 (`--seed 29`) | 1,513 → 11,531 | 368 → 0 | 168 → 1,355 | 7,391 → 0 | 40 → 0 | 204/167/176/0 → 0 | 178 → 0 | 3,354 → 0 | 14:27 → 18:59 |
| stress29 (`--seed 29 --replicas 3 --hang-rate 0.05`) | 814 → 10,551 | 282 → 0 | 92 → 1,161 | 7,600 → 0 | 40 → 0 | 28/71/0/0 → 0 | 181 → 0 | 1,870 → 0 | 13:48 → 18:58 |
| holdout101 (`--seed 101 --replicas 3`, held out) | 1,722 → 11,334 | 109 → 1 | 186 → 1,322 | 7,400 → 0 | 40 → 0 | 54/192/0/0 → 0 | 109 → 0 | 3,513 → 0 | 13:24 → 18:58 |
| c20 (`--seed 7 --concurrency 20`) | 659 → 5,750 | 36 → 0 | 76 → 702 | 7,663 → 2,250 | 20 → 0 | 0/73/59/0 → 0 | 36 → 0 | 1,334 → 0 | 13:28 → 18:58 |
| c120 (`--seed 7 --concurrency 120`) | 5,338 → 15,310 | 20,125 → 1,305 | 578 → 1,737 | 4,600 → 7 | 114 → 0 | 406/275/352/26 → 0 | 2,453 → 0 | 30,681 → 0 | 20:04 → 18:58 |
| hang0 (`--seed 7 --hang-rate 0`) | 13,266 → 12,446 | 3,214 → 8 | 1,452 → 1,459 | 2,309 → 8 | 40 → 0 | 3,729/1,220/828/1,144 → 0 | 1,894 → 0 | 29,706 → 0 | 20:03 → 18:59 |

- **Throughput.** Fixed default7 dials 999–1,107 per hour, flat from 08:00 to 19:00. Original holdout101 dials 801, 404, 286, 148, 72 and 11.
- **Fixed 429s are timing noise, and are refunded.** At 1,200× with 15.6 ms Windows timers, one tick is about 19 simulated seconds, so event-loop lag can put 31 starts in the vendor's window. Five fixed c120 runs gave 26, 174, 188, 1,305 and 322 429s, all with zero harm. In real time the 5 s admission pad dwarfs that lag.
- **Never dialed 7–9 (fixed)** occurs only with 429s: a 429 resets `next_attempt_at`, sending the borrower to the back of the queue (section 6). Fixed hang0 dials less because the original dialed after hours and redialed duplicates. At `--hang-rate 0.15` the fixed pacer places 8,030 dials with zero harm and zero stuck rows.
- **Tests.** 49 pass on the fixed tree (`python -m pytest -q`, 15 s). On the original code, 38 import and 28 fail; only the 9 in `test_dispatch_safety.py` exercise the original scheduler and dispatcher, and the other 19 call new APIs, so they are not evidence. A rate-limit test that failed once in ~11 runs at 300× now runs at 120×, assertions unchanged (`test_dispatch_safety.py:72`).

## 4. Infrastructure (Part C)

**Priorities.**

- **P0, before the campaign restarts:** rotate the RDS password and vendor key; close public RDS access; remove CPU autoscaling; deploy the pacer fix.
- **P1, this week:** rebuild in ap-south-1 (Mumbai) and move the data out of us-east-1, so borrower data stays in India as the lender's infosec team expects; add log retention, the alarms and the CDR reconciliation job.
- **P2:** interface endpoints to cut the NAT path; a Hyderabad restore drill.

**An SQS message during a 10-minute call** (hypothesis: the SQS consumer is not in the repo). Visibility was 60 s (orig `main.tf:25`), so the message reappears mid-call. A copy that arrives mid-call is skipped (`dispatcher.py:28` checks only `in_progress`), but one that waits at `slots.acquire()` (`:31`) or arrives after the call ends dials again, even after a PTP. 4-day retention with no DLQ (`:26`) keeps stale copies past 19:00. Fix: delete the message once `begin_dial` commits (designed; no SQS here), and the fence makes any late copy a no-op (tested).

**Scaling: do not autoscale.** The trunk binds: fixed c20 5,750 dials, c40 11,616, c120 +25–32% with up to 8.5% of starts rejected. Extra tasks share the trunk's admission row and add no starts; 2 tasks give availability. CPU is the wrong signal: it most likely tracked the 429 loop, which scale-out fed. At fleet scale, size tasks to trunks (~80 calls each) and scale on calls in flight per task (not yet emitted); `AdmissionWait*` metrics show the trunk binding.

`infra/main.tf` passes `terraform fmt -check` and `terraform validate` (Terraform 1.15.8, AWS provider 6.74.0). It has never been planned or applied. The Docker image was not built: no Docker daemon was available.

| Area | Change | Anchor (`infra/main.tf`) |
|---|---|---|
| Region and DR | ap-south-1 everywhere. Automated backups and transaction logs replicate to ap-south-2 (Hyderabad) under a separate KMS key. | `:37`, `:43`, `:341` |
| Network | Private subnets, no public IP. Egress limited to 443 and the DB. DB ingress only from the app security group. S3 gateway endpoint; optional interface endpoints. | `:559`, `:208-246`, `:247`, `:271` |
| Database | Private, Multi-AZ, gp3 encrypted with a customer-managed key, `force_ssl`, 14-day backups, deletion protection, managed rotated master password. | `:300-328`, `:291` |
| Queue | Visibility 900 s, above the 600 s call cap. DLQ after 3 receives. 12 h retention. | `:179-206` |
| Secrets and IAM | Secrets Manager `valueFrom`. Separate execution and task roles scoped to named resources. No `*` actions. | `:511-512`, `:384`, `:429` |
| Image | ECR immutable tags, image pinned by digest (validated variable), read-only root filesystem, non-root user (`Dockerfile:21`). | `:351`, `:62`, `:492` |
| Lifecycle and health | `stopTimeout` 120 s with a 100 s drain. Scale-in protection while calls are live. Rolling deploy 100/200% with a circuit breaker. No autoscaling. Real health check (`python -m pacer.health`). Non-blocking awslogs. 30-day retention. | `:493`, `:539-560`, `:514`, `:361` |

**Alarms** (`infra/main.tf:573-737`). Every alarm uses a 300 s period, 1 of 1 datapoints, and pages the on-call SNS topic.

Metrics are Embedded Metric Format lines on stdout (`pacer/metrics.py`), extracted into `VOIZ/Pacer`, never keyed by borrower or call. `sim/alarm_replay.py` applies the same rules to 5-minute aggregates from the additive `--timeline` flag. Onset is the start of the first breaching bucket; CloudWatch adds about 1 min.

| # | Signal and source | Unit, dims | Threshold · missing data | Gating | Responder → action | Time to page from onset (replay) |
|---|---|---|---|---|---|---|
| 1 | **Stalled or channel-starved.** `DialsStarted` (Sum), `DueBacklog`, `CallingWindowOpen` (Max), pacer EMF | Count; Service, Trunk | window open AND backlog ≥ C AND starts < ½ × min(C × 300 / 136 s, 129): 44 at C = 40, normal 88 · missing = **breaching** | Window and backlog are in the expression: nights and empty lists stay quiet | On-call engineer: compare `in_progress` with channels and the heartbeat, restart the task, page the vendor if starts fail | Orig default7: page 09:05 (C/4 paged 10:30). `--workers 10`, 24% of normal: 08:05 (C/4: 12:20). Fixed at 40: 0. c120 ramp: one page. |
| 2 | **CDR harm.** `CdrStartsOutsideWindow`, `CdrDialsAfterPtp`, `CdrDuplicateDials10m`, `CdrOverAttemptCap` (`VOIZ/Compliance`) from CDR reconciliation. **Emitter not built.** | Count; Trunk | sum > 0 · missing = **breaching** (ALARM until built) | None | Ops lead: pause the trunk credentials, tell lender compliance, pull the borrower ids | Orig default7: page 08:05; orig hang0 after hours: 19:05. Real time = CDR export lag + 5 min, so ≤ 10 min only if the vendor exports within ~4 min. Fixed: 0. |
| 3 | **Vendor 429s.** `Vendor429` (Sum), pacer EMF | Count; Service, Trunk | > 50 (⅓ of the 150-start quota) · not breaching | None | On-call: another client on the trunk or a contract change? Then admission settings | Orig default7: onset 08:00, page 08:05, **~6 min**. Fixed peak 36 per 5 min: never fires. |
| 4 | **Unknown outcomes.** `DialTimeouts` + `ReapedCallLeases`, pacer EMF | Count; Service, Trunk | > 10 (normal 2–6) · not breaching | None | On-call: vendor and network status, reconcile `review` rows against CDRs | Fixed `--hang-rate 0.15`: onset 08:10, page 08:15, **~6 min** (≈16 min after the first hung call, since timeouts surface at 600 s). Orig default7 peaks at 4. |
| 5 | **DLQ not empty.** `ApproximateNumberOfMessagesVisible` (Max), `AWS/SQS` | Count; QueueName | > 0 · not breaching | None | On-call: read the message ids (no PII), fix the cause, redrive | Not replayable; SQS publishes every minute, so ~6 min. |

- **10-minute replay, stall alarm, orig default7.** Starts per 5 min at C = 40 (floor 44; fixed default7 mean 88, minimum 65): 08:45 **61** · 08:50 **55** · 08:55 **52** · 09:00 **43** → page at 09:05. `in_progress` was 40 throughout while starts fell, so channels were held by hung calls, not by work.
- **Quiet-hour control.** 14 closed-window buckets a day, 13 with a due backlog: 0 breaches on every fixed timeline and orig default7. Orig hang0's 13 closed-window harm pages are real after-hours dials.

**Cost** (`python docs/cost_model.py`). USD and INR per month, ap-south-1, on demand. INR uses an **assumed ₹85/USD**, not a quoted rate. Prices: AWS Price List files read 2026-11-28; NAT and ECR are EST (not in those files). Telephony, LLM and staff costs are excluded.

| Scenario | Fargate ARM | RDS Multi-AZ | NAT + IPv4 (EST) | Metrics, alarms | Endpoints | Other | **Total USD** | **Total INR** | Per 1k dials |
|---|---|---|---|---|---|---|---|---|---|
| Today: 11.6k dials/day, 2 × 0.25 vCPU, t4g.small | 10.61 | 66.56 | 89.37 | 7.10 | 0 | 7.09 | **180.73** | **₹15,362** | $0.52 · ₹44 |
| 500k/day base: 20 × 0.5 vCPU, m7g.large | 212.07 | 380.62 | 97.57 | 174.10 | 113.97 | 118.86 | **1,097.19** | **₹93,261** | $0.073 · ₹6.2 |
| 500k/day high: 40 tasks, r7g.large, per-trunk metrics | 424.13 | 468.52 | 142.10 | 297.10 | 113.99 | 138.90 | **1,584.74** | **₹1,34,703** | $0.106 · ₹9.0 |

NAT (with its public IPs) and RDS are 86% of today's bill. A 43× increase in volume costs 6–9× more, so infrastructure is a rounding error next to telephony. Assumptions that move the result (in the script): one SQS long-poll consumer per task at 3 polls/min; send, receive and delete per dial; 2 log lines per dial; 10 KB of vendor traffic per dial, all counted as internet egress.

## 5. Way forward: 50 lenders and 5 lakh dials a day (Part D)

**Capacity.** All dials must fall inside 08:00–19:00, i.e. 660 minutes.

| Quantity | Value |
|---|---|
| Starts needed | 500,000 / 660 ≈ **758 starts/min** on average; plan for about 1.3× in the morning peak |
| Mean channel occupancy | **123.4 s**, the mock's mean hold with 2% hangs at 600 s. The simulator measures 136 s per start; the extra ~13 s is timer tick. |
| Simultaneous channels | 758 × 123.4 / 60 ≈ **1,560** |
| One trunk's ceilings | Channels: 40 × 60 / 123.4 = 19.4 starts/min (17.6 measured). Starts: 30/min by contract, 25.8 admitted, 23.2 measured at c120. Today's trunk is channel-bound. |
| Trunks (independent quotas) | ≈ **39 trunks** of 40 channels, or ≈ **33** with at least 53 channels each (start-bound) |
| Database | ~4 transactions per dial ≈ 50/s; each trunk's `FOR UPDATE` row sees ~0.4 starts/s. Replace polling with one admission loop per trunk. |

**What breaks first, in order.** (1) The vendor quota: one trunk allows 30 starts/min, so 758/min needs about 39 trunks and admission across them. (2) Claiming: tick × batch × replicas caps claims at 400/min, below 758, so watermark and batch must scale per trunk (about 2× channels). Pods are not the limit: 1,560 async calls fit in 20 tasks. (3) Admission assumes one trunk per lender: channel and start counts need a trunk column. (4) Fairness: one FIFO lets a big lender starve the rest near 19:00. (5) Policy is global config, but windows, caps and PTP cool-off differ per lender.

**2× throughput for one lender.** A lender today gets about 1,050 dials/h. Twice that is 35 starts/min, above the 30/min one trunk allows at any channel count. More channels on one trunk give at most +25–32% (measured fixed c120: 1,269–1,496/h with zero harm, if the vendor licenses the channels). More pods give 0%. **2× needs a second vendor quota**, a second trunk or a higher account limit, with admission spread across both (item 3 above).

**Placement and isolation.** **Postgres (RDS, ap-south-1)** is the system of record: borrowers, claims, the attempt ledger, `review` rows, per-trunk `dial_starts`, per-lender policy. Every query is scoped by `lender_id` (done here); row-level security covers export and API paths. **SQS** carries wake-ups only. **S3** (Object Lock, per-lender KMS keys) holds CDR exports and redacted audit extracts. **Lenders are shuffle-sharded onto 2 of N trunks**, so a trunk throttled by one lender's lists never takes all of another lender's capacity. Builders' Library fairness assumes capacity can be added; trunks are contracted, so each lender gets a reserved share with borrowable slack.

**Where published systems fall short for outbound collections, and what we build instead**

| System or paper | What it gives | Gap for this problem | What we implement |
|---|---|---|---|
| Amazon SQS fair queues (Jul 2025) | Reorders delivery to cut noisy-neighbour dwell time per message group | Not deadline-aware (19:00 cutoff) or weighted by contract. Blind to the trunk quota and to eligibility changing while a message waits. | Admission in Postgres: weighted deficit round-robin across lenders per trunk, earliest cutoff first, eligibility re-checked at start. SQS stays a notifier. |
| Durable execution (Stonebraker et al., CIDR 2026; Temporal, AWS durable functions) | Once-and-only-once for steps inside the system | An external side effect needs idempotency, a status query or a human. A database transaction cannot unring a phone. | Intent ledger: the attempt commits before the dial (`begin_dial`); a lost result waits in `review`, never redialed blindly, until CDRs settle it. Ask the vendor for an idempotency key. |
| Overload control: Atropos (SOSP 2025), Rajomon (NSDI 2025) | Cancel culprit requests (Atropos); price tokens across services (Rajomon) | Cancelling after admission hangs up on a borrower. The quota is a contract, not a latency signal. | Admit before the irreversible step, within contract caps. Never shed live calls. |
| Fencing tokens (Kleppmann 2016) | Safety needs the protected resource to check the token | The vendor does not check ours. A worker paused between commit and HTTP send can dial late. | Fence at the last point we control: a pre-send deadline check, an admission-to-CDR skew alarm, and vendor-side rejection of stale references. |

**DR without double dialing.** Active-passive: Mumbai primary, Hyderabad restored from replicated backups; RPO minutes, RTO < 1 h, to be measured in a drill. Never run two regions active: they cannot share the fence. Cut-over: (1) disable Mumbai's trunk credentials at the vendor; (2) bump a region epoch in the database; (3) hold every unknown outcome from the gap in `review` until CDRs settle it.

| Horizon | Plan |
|---|---|
| Two weeks | Restart Lender A at 40 channels. Close P0 and P1. Wire the 5 alarms and build the CDR reconciliation job, which feeds alarm 2 and settles `review` rows. Reset attempts per calling day. Add an SQS outbox. Run a 10-lender staging load test against a mock vendor. |
| Quarter | Multi-trunk admission with weighted deficit round-robin. Per-lender policy (windows, caps, PTP cool-off, holidays, consent). Hyderabad restore drill. Vendor status API and idempotency key. DPDP retention and erasure workflows (obligations phased to May 2027, per secondary sources). Chaos tests: task kill mid-call, DB failover, 429 storm. |

**Assumed until confirmed:** 19:00 (RBI circular) binds the call *start*: 18:58→19:04 is compliant, and nothing starts after 18:59. If lender compliance says the *end* binds, the last start is 18:50 (600 s cap). A placed call is an attempt, timeouts included; a 429 means not placed; caps are per day; borrowers are in IST.

**Ask lenders:** is an attempt a ring or a connect; caps per day or week; PTP cool-off; CDR audit format, retention and residency; volume and peak hours. **Ask the vendor:** quota per trunk or account, and can it rise; channels per trunk; a call-status API and idempotency key; CDR export latency; can a call with no final response have connected; is "429 = not placed" guaranteed.

## 6. Risks and reopening criteria

- **Postgres is designed, not run.** Atomicity is shown on single-process SQLite; the Postgres transactions are written (`store.py:22-35`) but not run. No real SQS; the vendor model is the organizer's.
- **`review` needs the CDR reconciliation job, which is not built.** Until it exists, a borrower whose call was cut is not redialed that day unless the late result arrives. That under-calls rather than over-calls. Timeouts are retried after the normal backoff. If the vendor says an unanswered call can connect, set `quarantine_timeouts`.
- **A 429 costs the borrower its queue position.** On a capacity-bound day, 7–13 such borrowers went undialed per run. Fix: keep the queue position in a separate `due_at` column.
- **Deploys during calling hours.** Protected tasks hold a rolling deploy until the last call ends (about 19:10): gate on zero calls in flight, not the clock. A daytime hotfix drains for 100 s; a call with more left (about half) is abandoned, holds its channel until its lease expires, then waits in `review`. Protection follows the 10 s heartbeat, so a task that just went busy can be unprotected for up to 10 s.
- **Not built:** daily attempt reset, SQS outbox, pre-send deadline check, `review`-age metric. **Not reproduced:** the GLM latency link (hypothesis), the Docker build. c120 is an experiment, not a recommendation.

**Reopen INC-2411 if** a CDR harm count > 0; 429s > 0.5% of starts; two stall pages in a week; unknown outcomes > 2% of starts; a `review` row is open after 24 h; a phone number in logs or `LogRedactions` > 0; p99 admission-to-CDR skew > 30 s; or a planned scale-in or deploy cuts a call.

**Sources** (public, read 28 Nov 2026; no benchmark in them is a VOIZ measurement):
Stonebraker et al., [CIDR 2026](https://vldb.org/cidrdb/papers/2026/p9-stonebraker.pdf), §6.1 ·
[Atropos](https://homes.cs.washington.edu/~baris/public/targeted-task-cancellation.pdf), SOSP 2025 ·
Xing et al., [Rajomon](https://www.usenix.org/conference/nsdi25/presentation/xing), NSDI 2025 ·
[Amazon SQS fair queues](https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/sqs-fair-queues.html) ·
Builders' Library, [fairness](https://aws.amazon.com/builders-library/fairness-in-multi-tenant-systems/) and [idempotent retries](https://aws.amazon.com/builders-library/making-retries-safe-with-idempotent-APIs/) ·
Kleppmann, [distributed locking](https://martin.kleppmann.com/2016/02/08/how-to-do-distributed-locking.html), 2016 ·
AWS docs (ECS, Fargate, SQS, CloudWatch) ·
[RBI circular, 12 Aug 2022](https://www.rbi.org.in/scripts/FS_Notification.aspx?Id=12378) ·
[DPDP Rules 2025 (PIB)](https://static.pib.gov.in/WriteReadData/specificdocs/documents/2025/nov/doc20251117695301.pdf).
