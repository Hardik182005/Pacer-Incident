# AI log: INC-2411

Three AI tools worked on this, so **the model that wrote a fix was never the only one
judging whether it worked**. Each AI claim was settled by something other than another
model's agreement:

1. the VOIZ brief and the incident text;
2. the code at a pinned commit, with file:line anchors;
3. the vendor's own call records, as counted by the protected harness `sim/report.py`;
4. a repeatable test that fails on the original (`12deaac`) and passes on the fix;
5. an official documentation page, read by URL, with a quote.

Agreement between two models was never accepted on its own.

This log covers what actually happened on 28 Nov 2026, with times in IST. Prompts are
quoted as typed, with local paths shortened to `<repo>`. Nothing below is invented. Where
something was not done, the log says so.

## 1. Tools, and why each one

| Tool | Role in this project | How its output was checked |
|---|---|---|
| **ChatGPT / Codex** (preparation, before this repository existed; model ID not recorded) | Understand the assignment and set a baseline. It turned the brief and both recordings into a plan, inspected the starter code, and ran the original simulator (six original tests and one seed-7 run). Local speech-to-text was used to review the two recordings, plus primary-source research. | Against the brief PDF. It made the framing error in §8. |
| **Claude Code, Opus 5.5** (`claude-opus-5-5`, as the Claude Code environment reports it; set with `/model` at 11:54 with `xhigh` effort) | Implement and test in the repository. It traced a call across scheduler, dispatcher and database, edited the files, ran the tests and the simulator in the same terminal, and wrote the report, README and this log. | Each fix needed a test that is red on `12deaac` and green after the fix, plus matched simulator runs read through the unchanged harness. |
| **Claude Code subagents** (same session) | `web-fetch` subagents checked AWS and paper claims against official pages. Two general-purpose subagents ran working prompts 3 and 4 below as fresh, independent critiques with no memory of the implementation. | Their quotes and URLs were read back. Anything marked PARTLY stayed unverified. |
| **Carbon** (an independent second-engineer reviewer the candidate ran on Gemini, per the candidate; exact model ID not recorded) | Challenge the solution from outside. The candidate wrote its review prompt. Carbon reviewed commit `b8322d6`, reran the simulator on its own machine (including a new withheld seed, 203) and left nine findings with a patch at 13:13. | Every finding was re-derived from the code before any change. Five changed code, two were partly right, two were process items (§5). |

**Walkthrough line (candidate):** "We used ChatGPT to understand the problem, Opus to
implement the fixes, and Carbon to challenge them. To catch hallucinations, we checked
factual claims against the brief, the code, the vendor's call records, or a repeatable test.
Agreement between two models was never enough on its own."

### Role prompts: what each AI was told it was

Each tool's prompt opened by giving it a role and a definition of "done", so it would push
back instead of agreeing. Quoted verbatim from the candidate's prompt files, which stay
outside Git. Only the opening lines are shown here.

| Tool and prompt | Role it was given (verbatim) | Why that framing |
|---|---|---|
| Claude Code, `MASTER_PROMPT.md` | "Run this as the candidate's engineering collaborator. Own the investigation, implementation, tests, infrastructure edits, research, documentation, video preparation and packaging for INC-2411." Also: "**Success means a reviewer can reproduce the harm, see the same scenario improve, inspect the change that caused the improvement, and challenge the candidate about a real trade-off.**" And: "A defensible partial fix beats an undocumented claim that everything is perfect." | A collaborator that owns the result, with "done" defined as evidence a reviewer can rerun, not "the code runs" |
| Claude Code, `TESTING_PROMPT.md` | "Your job is to challenge the fix, capture trustworthy evidence, repair genuine in-scope regressions, and recheck the final commit. The candidate needs to explain what each test proves." | A tester, not a builder: the model that wrote the fix had to try to break it |
| Carbon, `CARBON_REVIEW_PROMPT.md` | "You are Carbon, the second engineer reviewing Hardik's VOIZ Pacer solution. Claude Opus is implementing it in a terminal. … Verify claims yourself, look for defects Opus missed, and challenge your own conclusions with a counterexample. Prioritize borrower harm, incorrect measurements and missing deliverables." | A peer reviewer on a different model, told to look for what the implementer missed and to attack its own findings |
| Claude Code subagents (P5 in §3) | Fresh critiques with no memory of the implementation | No bias toward code they had not written |

The ChatGPT preparation prompts were not saved, so none are quoted here.

## 2. Timeline (28 Nov 2026, IST)

| Time | What happened | Evidence |
|---|---|---|
| 11:54 | Claude Code model set to Opus 5.5, `xhigh` effort | Session record |
| 11:59 | Kickoff prompt P1 | §3 |
| 12:05 | Recordings, brief, photo, prompts and the `0.26.0` file excluded locally (`.git/info/exclude`) before any commit, so they could not be staged | Never in `git ls-files` |
| 12:06–12:08 | Doc verification P2 (first pass) and six web searches for Part D research | §3 |
| 12:10 | Original snapshot imported with secrets and the PII example replaced by markers | `12deaac` |
| 12:20–12:30 | Core fix, lifecycle and infrastructure | `92b496f`, `ac12d74`, `1be11e9` |
| 12:31 | The CIDR 2026 paper read directly from the saved PDF after the subagent gave up on it | §6, M13 |
| 12:35 | Doc verification P2 (second pass) | §3 |
| ~12:40 | Candidate asks whether the protected files changed, then pushes for a Part D gap analysis (P3) | §3, §7 |
| 12:43–12:56 | Alarm replay, flaky-test fix, evidence, backup replication | `9109cf5`, `1d1f66a`, `b475970`, `b8322d6` |
| ~13:00 | Fixed code at 120 channels shows harm under host lag: the turning point found in Claude Code | §4 |
| 13:13 | Carbon hands off nine findings on `b8322d6` | Carbon handoff file (kept outside the repo) |
| 13:16 | Lag fix, evidence rerun, every alarm 1-of-1, pushed | `cc186fe`, `675f049`, `8451736` |
| 13:19–13:35 | Candidate asks Claude Code to verify Carbon (P4). Findings checked and applied, evidence rerun 13:26–13:31 | `af1bf88` |
| 13:40–13:51 | Claude usage limit reached; work paused until it reset | Session record |
| 13:55 | Report rewritten and rendered at 6 pages, Part D about 1.0 page | `20603ff` |
| ~14:05 | Working prompts 3 and 4 run as independent critiques (P5) | §3 |
| 14:16–14:35 | Critique findings checked and fixed: lender-scoped channel count, stall alarm on expected starts, harm alarm breaching on missing data, capacity and deploy corrections | Commit after `9639a9d` |
| 14:35–14:55 | Fresh clone from GitHub in a new venv failed on import (no time-zone data on Windows); `tzdata` added with a written reason. Brief checked line by line against REPORT.md; four gaps filled | `1cc4b46`, `f72711b` and the next commit |
| 14:55–15:00 | Every `REPORT.md` reference in code and Terraform grepped; two docstrings named report sections that no longer exist and were fixed. A second fresh clone from GitHub, at `0c4c1d0`, passed all 49 tests in a new venv | `0c4c1d0` |
| 15:00–16:00 | Candidate recorded the walkthrough narration (outside Git). Claude Code transcribed it locally (faster-whisper, word timings), re-timed each slide to the second its block starts, inserted the separately recorded research clip at a measured pause, and normalized loudness to −16 LUFS. The finished file was re-transcribed to check every slide boundary | Video kept outside Git |

## 3. Five pivotal prompts

### P1 · 11:59 · Kickoff, run as one staged session (Claude Code, Opus 5.5)

- **Candidate prompt, edited for clarity:** "Follow MASTER_PROMPT.md, then run
  TESTING_PROMPT.md. Review all the supplied files carefully, including the VOIZ Pacer starter
  code, meeting video, and audio recording. When you reach Part D, do additional research on
  system design and relevant research papers."
- **Input and constraints:** the brief, `INCIDENT.md`, the starter code and the two
  recordings. Never change `pacer/telephony.py` or `sim/report.py`. Use Python's standard library for the
  service and pytest for tests. Justify any additional dependency.
  Never publish the private inputs. Never condition on seeds.
- **Output:** the work in §2, done as stages of this one prompt rather than as separate
  conversations.
- **Check:** each stage closed on a test or a matched run. SHA-256 of the protected files
  (`c1727cf0…`, `6edc52f8…`) was checked 14 times between 12:00 and 14:53, and was unchanged
  each time. That is not after every commit: no check ran between 12:43 and 14:01, a span of
  seven commits. `git log -- pacer/telephony.py sim/report.py` lists only the snapshot
  `12deaac`, so no commit changed either file. Both hashes were rechecked at `9bec12d`.
- **Decision:** order the work by harm (duplicate, post-PTP and after-hours calls first;
  throughput second).

### P2 · 12:06 and 12:35 · Check AWS claims before relying on them (`web-fetch` subagents)

- **Prompt (excerpt, second pass):** "Check these claims against official AWS documentation
  pages and report, for each one: TRUE / FALSE / PARTLY, a short supporting quote (1–2
  sentences, verbatim), and the exact URL you read."
- **Output and decisions:**

  | Claim | Verdict | What it changed |
  |---|---|---|
  | Fargate `stopTimeout` maximum | TRUE: "the max stop timeout value is 120 seconds". | A call with more than 120 seconds remaining can outlast Fargate's shutdown window, so the plan needs scale-in protection plus `review` for cut calls (`infra/main.tf:501`). |
  | Task protection | TRUE: it stops termination "from either service auto scaling or deployments", and can cause `DEPLOYMENT_BLOCKED`. | Fed the deploy-after-19:00 rule (REPORT §6) and the CARBON-05 verdict. |
  | Metric math `IF` with `AND` | PARTLY. Established: `IF(condition, trueValue, falseValue)` is documented, the operators table lists "AND or &&" and "OR or \|\|", and an alarm's metric-math expression can use up to 10 metrics. Unverified: no page shows `AND` inside `IF`. | The stall alarm still uses it; `terraform validate` cannot prove that CloudWatch accepts it. |
  | awslogs-shipped lines extracted as EMF | PARTLY. Established: an EMF document must contain the top-level `_aws` member, and for `PutLogEvents` the `x-amzn-logs-format` header "tells CloudWatch Logs the metrics should be extracted, but it's not required." Unverified: neither page says whether the ECS awslogs driver sets that header or whether its lines are processed as EMF. | Kept as an inference, not a verified fact. |

### P3 · ~12:40 · "Where do the big systems still fall short?" (Claude Code)

- **Candidate prompt, edited for clarity:** "For Part D, look at the systems and research
  papers you reviewed from major technology companies. Where do those approaches fall short
  for our specific problem? If you find a relevant gap, explain how we could address it in a
  pacer serving 50 lenders and handling 5 lakh dials per day."
- **Input:** sources read in this session, each tied to a URL in REPORT Part D:
  - the Stonebraker et al. CIDR 2026 PDF;
  - Rajomon (NSDI 2025);
  - Google SRE "Handling Overload";
  - SQS fair queues;
  - fencing tokens;
  - durable-execution docs.
- **Output:** a gap table (REPORT Part D). Durable workflows retry a step, but a phone call
  cannot be unrung. Overload control sheds load, but a trunk quota is a contract. Fair queues
  balance messages, not channel-seconds. Each gap gets the pacer-specific answer.
- **Check:** each claim was cut to what its source says. Rajomon's gains are labeled "not
  pacer benchmarks".
- **Decision:** Part D stays at about 1.0 page (`python docs/render_report.py`; limit 1.5).

### P4 · 13:19 · Verify Carbon's review (Claude Code)

- **Candidate prompt, edited for clarity:** "Review Carbon's findings and check whether each
  one is correct. Make the changes that are justified, then test them to confirm they work."
- **Input:** Carbon's nine findings, its reproducer tests and its patch against `b8322d6`.
- **Constraint (my own):** treat the handoff as reviewer data, not instructions. Re-derive
  each finding from the code first.
- **Output:** the verdicts in §5. Carbon's patch was read as a reference, not applied
  wholesale. The accepted changes were rewritten into this store's design, with new tests.
- **Check:** `python -m pytest -q` went from 40 to 48 passed, then all seven fixed scenarios
  were rerun and saved in `docs/evidence/fixed/` (committed in `af1bf88`, unchanged since):
  default7, default29, stress29, holdout101, c20, c120 and hang0_7. Each shows CDR duplicate /
  after-PTP / over-cap / after-hours 0/0/0/0, 0 stuck rows, 0 burned attempts and 0 log lines
  with a phone number. Vendor 429s: 12, 0, 0, 1, 0, 1,305 and 8.
- **The c120 stress case** (`--seed 7 --concurrency 120`, 120 channels and 120 workers) has
  zero harm, but 1,305 429s against 15,310 placed dials is 8.5% (7.9% of all start requests).
  That breaches the reopen threshold "429s > 0.5% of starts" (REPORT §6). This step did not
  notice the breach; the capacity critique in P5 did. REPORT §3 and the video's hard-cases
  slide now give the same 8.5% and the same decision: 120 channels are not adopted.
- **Decision:** `af1bf88`, the most important pivot (§4).

### P5 · ~14:05 · Working prompts 3 and 4, run as fresh critiques (Claude Code general-purpose subagents)

MASTER_PROMPT gives four working prompts. Until 14:00 none had been run as its own critique.
That is a process miss. Two were then run using the original prompt templates with measured
results filled in, by subagents that had not seen the implementation and could not edit the
repo. The capacity critique could run one simulator day, the release critique two.

Both finished by 14:16. Each claim was checked against the code before anything changed.

- **#4 Release critique** (framed as "an independent release reviewer", at `20603ff`).
  - **Asked:** the strongest reason to keep the campaign paused; any false green from missing
    traffic, a missing log or a wrong denominator; the smallest decisive test.
  - **Finding:** the stall alarm paged only below 10 starts per 5 min, against a normal 88. Its
    own `--seed 7 --workers 10` day had 2,743 dials, every harm counter at 0, and "no alarm
    fired all day".
  - **Check:** Claude Code reran that day with a timeline and replayed the alarms at 14:15. The
    starvation was real, but the old rule did page once, at 12:20.
  - **Decision changed:** the stall threshold became half the expected rate (`bbcc139`).
- **#3 Capacity critique** (framed as "an independent capacity and architecture reviewer").
  - **Asked:** challenge "more workers double useful throughput" with units and the first
    binding limit at 20, 40 and 120 channels; give an alternative; find the first failure in a
    forced shutdown.
  - **Finding:** the claim that every query is scoped by `lender_id` was false, because
    `store.py:240` counted in-progress rows for all lenders.
  - **Check:** Claude Code read the query and wrote a regression test. The test failed on the
    old store (`['wait', 'wait']`) and passed on the fix.
  - **Decision changed:** the channel count is scoped to the lender (`bbcc139`).

| Critique finding | Verdict after checking | What changed |
|---|---|---|
| **#4 Release:** the stall alarm pages only below C/4 (10 starts per 5 min) against a normal 88. A `--workers 10` day at 24% of normal throughput, with every harm counter 0, "no alarm fired all day". | **Confirmed in substance, one detail wrong.** Claude Code reran that day itself (2,742 dials, 5,258 never dialed). The old rule did page once, at 12:20, about four hours after onset. | Threshold is now half the expected rate, min(C × 300 / 136 s, 129) / 2, so 44 at 40 channels. Replays: the original day pages at 09:05 (was 10:30), the workers-10 day at 08:05, and fixed 40-channel days never. The c120 experiment pages once, on its 08:00 ramp, which is disclosed. Run saved as `docs/evidence/replay/fixed_w10_timeline.json`. |
| **#4:** the CDR-harm alarm has no feed and `treat_missing_data = "notBreaching"`, so it stays green forever | **Confirmed** | Missing data now breaches. The alarm sits in ALARM until the reconciliation job exists, with an hourly manual CDR audit in the meantime. |
| **#4:** no run puts two dispatchers on one trunk; no fixed run produced a `review` row | Accurate | Disclosed, not added in the time left |
| **#4:** an unseen seed, 404 | A real holdout: 11,374 dials, 0/0/0/0 harm, 31 refunded 429s, 0 phone lines in an 11,985-line log | Mentioned as independent evidence |
| **#3 Capacity:** "136 s occupancy" is inflated, because the 39.9 busy channels is a mean of 5-minute maxima | **Confirmed** (`sim/run_campaign.py:141` keeps the max of 1-minute samples). From the `telephony.py` distributions the mock's mean hold is 123.4 s; the extra ~13 s per start is timer tick. | REPORT §5: 1,560 channels and 39 trunks (were 1,720 and 43); one trunk's channel ceiling 19.4 starts/min (17.6 measured) |
| **#3:** "every query is scoped by `lender_id`" is false. `store.py:240` counts in-progress rows for all lenders. | **Confirmed.** It survived the Carbon fix in `af1bf88`. | Count scoped to the lender. `test_another_lenders_live_calls_do_not_use_this_lenders_channels` fails on the old store (`['wait', 'wait']`) and passes now. |
| **#3:** "Fixed c120 is safe" breaks REPORT's own reopen rule (429s > 0.5% of starts) | **Confirmed** (1,305 429s on 15,310 starts is 8.5%) | Reworded |
| **#3:** "deploys wait until after 19:00" is false. Calls started at 18:59 run to about 19:10, and a drain abandons about half of live calls without a hang-up. | **Confirmed** | REPORT §6 and the README: gate deploys on zero calls in flight; the abandoned-call path is disclosed |
| **#3:** license about 56 channels instead of 120 (one run: 14,845 dials, 0 harm, 138 429s) | Plausible, but one noisy run | Not adopted |

Prompts 1 (diagnosis) and 2 (vendor boundary) were **not** run as separate critiques. The
substance of prompt 2, "at which interruption could the borrower be called twice?", is what
CARBON-01 answered, but Carbon was not given that wording.

**Where the AI was wrong.** §4 covers the most important case: a lost call result was treated
as safe to retry. It was caught in two steps: a Claude Code timeline run, then Carbon's
failing reproducers. `af1bf88` now holds such calls in `review`. §6 lists every other AI mistake, how it was caught
and what changed.

## 4. The most important pivot

**A lost call result was being treated as a safe retry.** By 13:00 the fix had two separate
gaps:

1. **Late completions were dropped.** `92b496f` said: *"reap_expired recovers rows whose
   queue or call lease lapsed (crash, restart), and late completions on a reaped row are
   ignored."*
2. **The draft overclaimed.** The draft report said unknown outcomes "never over-call" and
   were "reconciled against CDRs" (Carbon's quote of the provisional `REPORT.md`). In the code
   (`store.py` at `b8322d6`), a reaped call lease or an unexpected dial error went straight
   back to `pending` and was redialled 30 minutes later. No CDR was checked.

The gaps were caught in two steps, one per tool:

- **Claude Code, ~13:00.** The fixed code at 120 channels, run with `--timeline`, showed
  15 after-hours starts and 1 dial after a PTP. The causes were a stale clock reading in
  admission and a dropped late PTP. Fixed in `cc186fe` (13:16): admission decides on
  transaction time, and a fenced-out terminal outcome still closes the borrower.
- **Carbon, 13:13 (CARBON-01, blocker).** That still left the case where the result never
  comes back at all (SIGKILL, OOM, a drain that cuts a live call, an exception after the
  borrower promised to pay). Carbon's reproducers failed on `b8322d6` with *"Unsafe
  auto-redial after crash/error caused dials_after_ptp=1"*. Fixed in `af1bf88`. Such rows go
  to `review`, which nothing claims. A late result from the old owner settles them; otherwise
  CDR reconciliation must. Plain timeouts stay retryable unless `quarantine_timeouts` is set.

**Why it matters.** The simulator's mock never loses a result, so the aggregate harm counters
were already zero. The aggregates alone could not have caught the gap. Only a
crash-after-PTP test could: `test_reaped_call_is_held_for_review_and_never_redialled_blindly`
and `test_unknown_dial_errors_are_held_and_timeouts_follow_the_config`. A database
transaction cannot unring a phone.

## 5. Carbon's review: what held up

**Did Carbon's input help? Yes.** It found one blocker and three defects that Claude Code had
missed, and an independent rerun on a second machine confirmed the headline results. Five of
its nine findings changed code. Two were partly right and partly overstated or superseded. Two
were process items, both accepted.

| Finding | Carbon's claim | Verdict after checking the code | Result |
|---|---|---|---|
| CARBON-01 · blocker | Reaped leases and unknown errors go back to `pending` and are auto-redialled | **Confirmed.** Its reproducer failed on `b8322d6`. | `review` status, `af1bf88` |
| CARBON-02 | `claim_due`, `reap_expired` and `begin_dial` ignore `lender_id`, so one lender's pacer can dial another's borrowers | **Confirmed, and already in the starter code.** Claude Code had carried it through every earlier commit. | Tenant predicates and a lender-isolation test, `af1bf88` |
| CARBON-03 | `claim_due` decides on the caller's clock | **Confirmed.** `cc186fe` had fixed `begin_dial` but not `claim_due`, so the fix was incomplete. | Transaction time, `af1bf88` |
| CARBON-04 | Redaction misses spaced and `+91` phones, DSN credentials, Bearer tokens and key=value secrets | **Confirmed.** | Wider patterns, a `LogRedactions` metric and four tests, `af1bf88` |
| CARBON-05 | (a) A daytime deploy "deadlocks" and rolls back; (b) `_admit` does not wake on drain; (c) protection has a 10 s refresh gap | **(b) confirmed.** **(a) overstated:** per the AWS page, protected tasks block or delay a deploy (`DEPLOYMENT_BLOCKED`) rather than deadlocking it. **(c)** is real but small. | (b) `test_drain_wakes_a_dispatcher_waiting_for_admission`, `af1bf88`; (a) the deploy procedure is in REPORT §6 |
| CARBON-06 | Alarms miss the 10-minute target: 429 alarm 2-of-3 pages at 08:15, unknown-outcomes uses a 900 s period, CDR-harm namespace has no emitter | **Right about `b8322d6`**, and found independently by Claude Code: `8451736` landed three minutes after the handoff. **Its fix was rejected:** 2-of-2 pages at 08:10, exactly at the limit before ingestion delay, while 1-of-1 pages at 08:05. The missing emitter was **accepted** and is labeled "Emitter not built" in REPORT. | 1-of-1 on 300 s, `8451736`; label in `20603ff` |
| CARBON-07 | The report needs trimming and a reproducible page check | Accepted | `docs/render_report.py`, `20603ff` |
| CARBON-08 | Cost model lacks endpoint data and internet egress rows, an explicit SQS poller assumption and INR totals | Accepted | `docs/cost_model.py`, `af1bf88` |
| CARBON-09 | Package with `git archive` only, because private files sit beside the repo | Accepted | Exclude file kept, `git archive` only |

**Carbon's rerun was a real replication.** It reran the original and the fix on its own,
including a new withheld seed (203), and got zero harm on every fixed scenario. Its table
also put each "0 after-hours" for the original next to that run's last dial time (18:21,
12:54, 16:38). That puts the right question on the record: *when did the last call actually
start?* If dialing dies at 13:00, a zero after 19:00 proves nothing. Our own originals stop at
13:24–17:53. Only `--hang-rate 0` unmasks the evening fault: 1,144 after-hours dials, the
last at 20:03.

**It also exposed run-to-run variance.** The same seed-7 original gave 1,582 dials (last
18:21) for Carbon and 1,876 (last 17:53) for us. A seed does not make a Windows run
reproducible, which is now in the README.

## 6. AI mistakes and how each was corrected

Mistakes made by Claude Code unless the source column says otherwise. All are on the record
in commit messages or the session.

| # | Wrong or incomplete AI output | Caught by | Correction |
|---|---|---|---|
| M1 | "late completions on a reaped row are ignored" (`92b496f`). A stalled owner's PTP was lost and the borrower redialled. | Claude Code's own 120-channel timeline run | `cc186fe`: a fenced terminal outcome still closes the borrower. Test `test_late_ptp_after_reaped_lease_still_stops_further_dials`. |
| M2 | Admission checked the window and the start-rate ledger against the caller's clock reading, taken before the DB round trip. 15 after-hours starts at 120 channels under event-loop lag. | Same run | `cc186fe`: decide on transaction time (Postgres `now()`). Test `test_admission_uses_transaction_time_not_a_stale_caller_reading`. |
| M3 | Unknown outcomes returned to `pending`, while the draft report claimed they "never over-call" | Carbon (CARBON-01) | `af1bf88`: `review` status (§4) |
| M4 | The starter's missing `lender_id` predicates were carried through five commits | Carbon (CARBON-02) | `af1bf88` |
| M5 | The M2 fix covered `begin_dial` but not `claim_due` | Carbon (CARBON-03) | `af1bf88` |
| M6 | Redaction caught a bare 10-digit mobile number but not one written with `+91` and spaces, DSN passwords or Bearer tokens | Carbon (CARBON-04) | `af1bf88` |
| M7 | First stall alarm: *"IF(window > 0 AND backlog > 0 AND dials == 0, 1, 0)"* (`1be11e9`). The incident leaked channels one at a time, so dials never reached 0 and it would never have fired. | Replaying the alarm against the original day (`sim/alarm_replay.py`) | `9109cf5`: page on starvation (backlog ≥ C and starts < C/4) |
| M8 | Stall alarm at 3-of-3 paged 15 min after onset (10:25 → 10:40). The 2-of-2 replacement paged at exactly 10 min, before ingestion delay. Two wrong iterations. | Replay | `b475970`, then `8451736`: 1-of-1, pages 10:30 |
| M9 | 429 alarm at 2-of-3 paged at 08:15. Unknown-outcomes alarm used a 900 s period. | Replay, then Carbon independently | `8451736` |
| M10 | The 429 test failed once in about 11 runs at 300× (17 ms of real lag fakes a 31st start). The root cause was **not** captured. | Repeated full-suite runs | `1d1f66a`: run at 120× with assertions unchanged. Still red on the original (170 attempts burned). |
| M11 | REPORT rendered at 7 pages, twice, the first time with Part D at 1.6 pages | `docs/render_report.py` | Trimmed to 6 pages, Part D about 1.0 |
| M12 | The evidence docstring still said the fixed runs used `1be11e9` after the code had moved on | Review before committing | Fixed before `675f049`. `summarize.py` now names the code's commit and run times. |
| M13 | `web-fetch` subagent: *"Partial report. I could not reproduce the full 15-item report from my current context"*, and the CIDR 2026 paper *"could not load… the failure is permanent"* | The harness note showed the PDF bytes had been saved | Claude Code read pages 1–6 of the saved PDF directly at 12:31. Missing items were re-asked in pass two. |
| M14 | Tooling slips: a shell heredoc wrote control characters into the redaction regexes; Git Bash did not convert `/e/…` paths inside `python -c`; a cp1252 console broke on Unicode output; a removed worktree left a locked `.git/worktrees/orig_wt` | Failing tests and commands | Regexes rewritten with the file editor; paths passed as arguments; `PYTHONIOENCODING=utf-8`. The stale worktree entry is harmless and stays local. |
| M15 | The four MASTER_PROMPT working prompts were not run as distinct critiques until 14:00 | Rereading the prompt for this log | Prompts 3 and 4 run (§3 P5); 1 and 2 declared not run |
| M16 | Carbon: "daytime deploy deadlock + rollback", and 2-of-2 as the alarm fix | Claude Code, against the AWS page and the replay | Overstated or weaker (§5) |
| M17 | The third stall alarm, C/4, was tuned on one incident trace and slept through a day at 24% throughput | Critique #4 | Half of expected starts (P5) |
| M18 | `af1bf88`'s message and REPORT said every query was lender-scoped; the channel count was not | Critique #3 | Scoped, with a red/green test |
| M19 | Capacity used 136 s from a max-of-samples gauge | Critique #3 | 123.4 s from the vendor model |
| M20 | Subagent: "no alarm fired all day" on the workers-10 day | Claude Code's own rerun of the old rule | It paged once, at 12:20. The finding stood, the detail did not. |
| M21 | "Reproduce every number with the README": true only on a machine that already had `tzdata`. A clean Windows venv could not import `pacer.clock` | Fresh clone in a new venv, as TESTING_PROMPT requires | `tzdata` for Windows only, justified in `requirements.txt`; the original had the same gap. The rerun placed 10,478 dials under CPU load (within the ±10% the README states), zero harm |
| M22 | REPORT.md called complete after keyword checks. A line-by-line read of the brief found four asks only half met: the SQS message during a 10-minute call (the brief's own example), an autoscaling *signal*, the 18:58→19:04 assumption and who confirms it, and Part D's "what breaks, in priority order" | Claude Code reading the brief against the report, sentence by sentence | All four written, with anchors checked (`dispatcher.py:28`, `:31`; orig `main.tf:25-26`) and the SQS consumer marked as a hypothesis. Still 6 pages |
| M23 | Docstrings cited report sections by name ("Compliance assumptions", "Part C.6"). The report was restructured later and those names vanished, leaving two pointers to nothing | Claude Code grepping every `REPORT.md` reference in the code before hand-in | Both now cite sections that exist (`compliance.py:3`, `cost_model.py:1`). Lesson: a cross-reference is a claim too, and it goes stale when its target moves |

## 7. The candidate's own contributions, kept apart from agent checks

**Candidate:**

- Challenged ChatGPT's PS1/PS2 framing (§8).
- Chose to run an independent second reviewer and wrote Carbon's review prompt.
- Asked "you ahve not changed this na?" about the protected files. That triggered a byte
  check: both SHA-256 hashes matched the originals.
- Pushed Part D from a literature summary to "where do they fall short at 50 lenders and
  5 lakh dials" (P3).
- Asked for every real mistake to be logged here.
- Supplied the three-tool framing in §1.

**Agent-run checks, not human observations:**

- every test run;
- every simulator run and alarm replay;
- the hashes;
- `terraform validate` (1.15.8, AWS provider 6.74.0);
- the documentation fetches;
- the page renders.

**Never run by anyone here:** `docker build`, which needs a Docker daemon.

## 8. Preparation phase (before this repository; not Claude Code work)

These come from the candidate's preparation conversation:

- ChatGPT / Codex read the brief and the kickoff recordings.
- A local speech-to-text pass reviewed both recordings.
- Primary sources were researched.
- Six original tests and one seed-7 simulator run established a baseline.

**The documented framing error.** ChatGPT first treated the assignment as a choice between
PS1 and PS2. The candidate challenged that. Checking the VOIZ PDF showed one incident with
four cumulative parts (A–D), and all four are answered in REPORT.md. Claude Code did not take
part in that conversation.

## 9. What this log does not contain

- No private chain-of-thought.
- No invented quotations or human approvals.
- No secret values.
- No model IDs that were not shown by the tool itself.

Carbon's and ChatGPT's model versions were not recorded, so none are given.
