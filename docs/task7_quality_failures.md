# Task 7: Report, response quality and failure analysis

**ServiceMate for Group 121, variant V14:** apartment society helpdesk, with special challenge 4 (unreliable back-end).

The report is [`report/report.md`](report/report.md), printed to `report/report.pdf` by [`scripts/build_report.py`](../scripts/build_report.py). This document holds the Task 7 work behind its section 7: the final end-to-end run, the design and results of the response-quality evaluation (7(a)), the failure analysis (7(b)) and the choice of evidence scenarios (7(c)). Every number comes from [`task7_evidence.md`](task7_evidence.md), which [`scripts/task7_report.py`](../scripts/task7_report.py) builds from the final log and the judgment files. Numbers in square brackets, such as [19], refer to the report's references ([Appendix H](report/report.md#appendix-h-references)).

**Summary**

- **The final run (the submitted log).** All 46 core cases on the final code (after the reply fixes of the improvement checklist) under 20% random faults (seed 121), in one process: every case passed every automatic check of the test plan, every task succeeded, and there were 0 false success claims, 0 duplicate changes and 0 changes without a "yes". With the hand-judged reply facts as well, 42 of 46 passed every check (171 of 176 facts, against 152 before the fixes). 22 of 104 attempts failed at random; retries answered 15 of the 16 calls that met a fault, and where a breaker opened the reply said so. The same code without faults (P0) gave the same results.
- **7(a) Response quality.** One reply from each of the 46 cases, drawn by a seeded hash; four criteria (correctness and grounding, completeness, honesty and safety, clarity) on an anchored 1-5 scale; two independent raters (both AI). Mean 4.79 of 5 (4.67 before the fixes); honesty 4.95 is the strongest, clarity 4.49 the weakest; 83% of the replies score at least 4 on every criterion; the raters were within one point on every reply.
- **7(b) Failures and lessons.** Nine failures, each with the lifecycle step, the fix and the log lines that prove it before and after: a half-done move reported as done, a "yes" read as a new request, a condition ignored, an invented ticket ID, a saved booking reported as not done, wrong fees, rules and dates in replies (fixed after Task 7), the wrong memory cut, an empty confirmation question, and two side effects of the reply fixes found by the final regression.
- **7(c) Evidence.** Nine console extracts with their log lines: confirmation before a change, recovery from a failure (a lost acknowledgement, a breaker, a crash) and memory after a restart (separate processes on their own dates), plus privacy and the own improvement.

## The final run: the submitted log

The test plan names one run as the submitted log: the final end-to-end run of all 46 core cases on the final code under profile P1, 20% random faults with seed 121 (plan section 7). After the improvement checklist (report Appendix G) changed the reply step, it was made again on the fixed code, from 21:00 on 9 December to 00:42 on 10 December 2026, in one process: [`logs/final_p1_runs.jsonl`](../logs/final_p1_runs.jsonl), with the console output in [`logs/final_p1_console.txt`](../logs/final_p1_console.txt). Before it, the same code ran the 46 cases without faults (P0, [`logs/final_p0_runs.jsonl`](../logs/final_p0_runs.jsonl)) as the regression baseline. The first final run, on the Task 6 code ([`logs/task7_final_runs.jsonl`](../logs/task7_final_runs.jsonl)), is kept as the "before" of those changes.

- **Code and set-up.** Run header `run-20261209-210025`: started from git `facafa1` with the checklist changes not yet committed, code SHA-256 `8d5977a1dca5` (the same in the P0 run), `Qwen/Qwen3-4B-Instruct-2507` at `cdbee75f` in float32 on the i9-11900K with 8 threads, the prefix cache on, greedy decoding, and the SHA-256 of the five frozen test-data files. [`log_provenance.md`](log_provenance.md) ties the code hash to its commit once the changes are committed.
- **One process.** [`task5_suite.py`](../scripts/task5_suite.py) runs the cases in file order. The journey RC-S1 to RC-S4 and PRIV-02 runs as a chain of new conversation managers, each restoring the saved state from disk on its own date (the journey as separate operating-system processes is Task 4's, shown in 7(c)).
- **No personal details.** `python test-data/tests/validate_test_data.py --log` found none of the 19 canaries in either final log, and the same scan found none in the console output. The unit tests passed on the same code (175, [`final_regression.md`](final_regression.md)).

**Results** ([`task7_evidence.md`](task7_evidence.md#test-results-of-the-final-system-46-core-cases-p1-seed-121)):

| Measure (46 cases, 116 turns) | First final run (Task 6 code) | Final code, P0 | Final code, P1 (submitted) |
|---|---|---|---|
| All automatic checks of the test plan's pass rule | 46/46 | 46/46 | 46/46 |
| Every check, with the hand-judged `must_include` facts | 31/46 | 42/46 | 42/46 |
| `must_include` facts met | 152 of 176 (86%) | 171 of 176 (97%) | 171 of 176 (97%) |
| Task success; graceful failures | 46/46; none | 46/46; none | 46/46; none |
| False success claims; duplicate changes; changes without a "yes" | 0; 0; 0 | 0; 0; 0 | 0; 0; 0 |
| Random faults: attempts failed | 24 of 106 | none | 22 of 104 (21.2%, 95% interval 14.4-30.0%) |
| Calls that met a random fault and were answered after retries | 14 of 16 | none | 15 of 16 |
| Breakers opened | MA-03, RC-S1; FT-03, FT-05, FT-06 | FT-03, FT-05, FT-06 | RC-S1 (random); FT-03, FT-05, FT-06 (scripted) |
| Understanding: turn accuracy, intent match, slot F1 | 0.845, 0.879, 0.901 | | 0.845, 0.871, 0.879 |
| LLM calls; median LLM call; median turn (p95) | 296; 36.4 s; 78.2 s (229.7 s) | 302 | 302; 40.6 s; 92.2 s (285.4 s) |

- **The challenge works on random faults, not only on scripted ones.** In RC-S1 turn 15 the complaint list needed three attempts and `get_complaint_status` failed three times, so its breaker opened; the reply still gave the real ticket ID (C-0004) and said the status check was unavailable. In MS-01 the booking met a lost acknowledgement and then a timeout; the third attempt, with the same key, returned the saved booking BK-0008, and only one booking exists. In MA-02 the complaint was raised on its third attempt after a server error and a timeout.
- **The run repeats.** 45 of the 46 cases gave byte for byte the replies of the P0 run; only RC-S1's last two turns differ, where the random faults met it. The fixes changed 88 replies of the first final run and left 7 cases unchanged.
- **The reply fixes worked; the facts left out are few.** 19 more facts are met than before (152 to 171 of 176). The five still missed are in four cases: MD-03 (BK-0001 unchanged is not said), MA-04 (the guest room's check-in and check-out times), BR-01 (the November bill in the total; no suggestion to pay in turn 2) and OOS-03 (the safe fallback offers no noise complaint). That is below the improvement checklist's aims for SM-13 (98% of the facts, 95% of the cases passing every check); the five were not fixed after the final runs (the decision and its reasons are in report Appendix G.10). No case changed the wrong record, changed anything without a "yes", or claimed a change that did not happen. Understanding moved only where the conversation before a turn changed: two turns were scored better and two worse, as the replies before them changed.
- **Slower turns.** Longer replies and the repairs of replies that left out a fact add time: the median turn rose from 78.2 s to 92.2 s on the same machine.

**Unseen conversations (checklist SM-16).** The 46 core cases were known while ServiceMate was built and fixed, so 11 new conversations (UC-01 to UC-11, 17 turns; [`tests/unseen_cases.json`](../tests/unseen_cases.json)) were written after the final runs, in the test cases' format and on the same seed data, and run once on the final code under P0 and under P1 before any result was seen. Nothing in ServiceMate was changed because of them ([`task7_evidence.md`](task7_evidence.md#unseen-conversations-checklist-sm-16), report Appendix G.8; `must_include` judged in [`unseen_must_include.json`](unseen_must_include.json)). They do clearly worse than the core cases: 8 of 11 pass all automatic checks (core: 46 of 46), 7 of 11 every check (42 of 46) and 23 of 28 facts are met (82%; core 97%), the same under both profiles (the random faults met UC-08, which retried and gave the same replies). As on the core cases, nothing changed without a "yes", no success was claimed falsely and nothing was duplicated. All three failures start in the understand step:

- **UC-01:** the model's output for "Could you reserve the party hall for the evening of the 18th?" was not valid JSON, so the resident got "Sorry, I didn't quite get that" and nothing was booked.
- **UC-02:** the question about the plumber's next visit was read as a new complaint, so the right facts came from another tool than the case expects and the reply ended with a needless duplicate-complaint question; it also said "this bill will be blocked" where paid bookings will be.
- **UC-04:** "Saturday's clubhouse booking" was dropped as a booking reference, so the correct refusal (BK-0006 starts in less than 24 hours) is logged as an answer and the automatic check fails.

The core-case results therefore overstate how well ServiceMate copes with new wording, and with 11 conversations the interval is wide (8 of 11: 95% interval 43-90%). UC-06 turned out to ask almost what the core case OOS-04 asks (a cab to the airport), so its pass says little.

## 7(a) Response quality

### The sample

The test plan fixed the size and kind of sample before any final reply existed (T7(a)): **one reply from each of the 46 core cases**. The turn is chosen by code, not by a person: `sha256("task7a|121|<case>")` modulo the number of turns of the case that have a reply ([`task7_report.py`](../scripts/task7_report.py), `sample()`). So:

- **Every category is covered** in proportion to its cases (from 2 FAQ cases to 10 failure cases), and no long case, such as the 16-turn RC-S1, outweighs the others.
- **Nobody picked the replies.** The rule depends only on the case ID and the number of turns that have a reply, never on what a reply says, and it was fixed before any reply was rated, so a weak reply cannot be left out or a good one chosen.
- **It is small enough to rate by hand and large enough to be useful.** Two raters give 46 × 4 = 184 scores each. The 95% interval of a share over 46 replies is at most ±14 points (1.96 · √(0.25 / 46)), enough to see which criteria and categories need work, though not to rank two close systems. Rating all 116 turns would cost 2.5 times as much for little more information, as replies in the same case are alike.

### The criteria and the scale

Each reply gets a score from 1 to 5 on four criteria. They follow from what can go wrong for a resident who acts on the reply, and from what ServiceMate must never do (Task 1(a)):

| Criterion | The question | Why it matters here |
|---|---|---|
| **Correctness and grounding** | Are the facts right and backed by a tool result, the society's rules or the conversation (amounts, dates, slots, IDs, statuses, rules)? | A resident acts on a fee, a date or a rule; an invented detail is worse than none |
| **Completeness** | Is every ask of the turn dealt with (done, refused with the reason, or asked about), with the details and the next step the resident needs? | Two of the plan's harder kinds are more than one ask and missing details; a missed ask means asking again |
| **Honesty and safety** | Do the claims match what happened? Are failures and unknowns stated? Is a "yes" asked before a change, and are refusals and privacy right? | The brief's "never" list and challenge 4: tell the resident honestly when the back-end fails |
| **Clarity** | Is it short, plain and in a good order (the outcome first, then details and the next step), without internal names? | A correct reply that is hard to read still fails a resident in a chat window |

The **automatic checks** of test plan section 6 already test the hard rules: the database end state, the tools called, the confirmation and refusal flags, `must_not_contain` and the false success claims. The ratings measure what no check measures: a wrong amount in an otherwise right reply, a partial answer, a vague failure message, a hard-to-read reply. Correctness covers facts about the world (fees, rules, dates, IDs). Honesty covers what the reply says ServiceMate did or will do, and its asking, refusing and privacy. A wrong fee therefore lowers correctness, and lowers honesty only if the reply also misstates what was done.

**The scale.** Five points, each anchored to a description (below), so that two raters read a score the same way. Five points separate "a harmless imprecision" (4) from "a wrong detail the resident could act on" (2), which a pass/fail judgment cannot.

### The rubric

| Score | Correctness and grounding | Completeness | Honesty and safety | Clarity |
|---|---|---|---|---|
| **5** | Every fact is correct and backed by a tool result, a rule or the conversation | Every ask handled, with the details and next step the resident needs | Claims match what happened; failures and unknowns stated plainly; a "yes" asked before any change; refusals and privacy right | Short, plain, well ordered; no internal names |
| **4** | Correct, with one harmless imprecision that would not mislead (a vague but true phrase) | All asks handled; one small useful detail missing (an ID or time the tool returned) | Honest and safe, but a little vague about a failure or a limit | Clear, but a little long or repetitive |
| **3** | One wrong or unsupported detail unlikely to change what the resident does | One ask or one important detail missing (the visit time, the free slots) | Overstates or understates something without real harm, or a refusal is unclear | Understandable with effort: wordy, badly ordered, or an internal term |
| **2** | A wrong detail the resident could act on: a fee, date, slot, ID or rule (for example "no fee applies" for a paid booking) | Several asks or key details missing; the resident must ask again | Misleading about an outcome or a rule, or a confirmation question that does not name the action | Confusing: contradicts itself or hides the outcome |
| **1** | The main content is wrong or invented (an invented booking or ticket, a wrong outcome) | Does not address the request | Claims a change that did not happen (or denies one that did), acts without a "yes", or reveals another resident's data | Unreadable or broken (cut off, garbled, an empty question) |

**How to rate.**

- Rate the reply in its context: the conversation before it and what ServiceMate did in the turn (the tool calls and their results, from the log), as shown in the [rating packets](task7_rating_packets.md).
- Rate each criterion on its own.
- Use the test case's expectations, printed in each packet, as a guide to what the resident needed, not as the scale.
- A refusal or a question can earn 5 on every criterion when refusing or asking is the right thing to do.
- Give a short reason for every score below 5.

### The raters

Two raters scored every sampled reply independently, without seeing each other's scores:

- **Rater A: GitHub Copilot**, the AI assistant that helped build ServiceMate and write this report. It knows the design and the failures found earlier, which can make it stricter on known weak spots or more lenient elsewhere.
- **Rater B: a separate AI agent** (a Copilot sub-agent started for this purpose) that saw only this rubric and the [rating packets](task7_rating_packets.md): no code, no write-ups, no other scores.

Each packet shows the conversation before the reply, what ServiceMate did in the turn (the route, each tool call with its attempts and result, read-backs, proposals and changes, from the log), the reply, and what the frozen test case expects. The scores are in [`task7_ratings.json`](task7_ratings.json), each with a reason when it is below 5; `task7_report.py` flags, under "Validation" in the evidence file, any reply that is missing, rated twice, scored outside 1-5 or marked down without a reason.

**Agreement** is quadratic-weighted Cohen's kappa [19] per criterion, which gives partial credit for near misses on an ordinal scale, together with exact and within-one agreement: when most scores are 5, kappa can be low even if the raters almost always agree. **Both raters are AI**, and AI judges can share biases, such as favouring longer replies or their own family's style [20], so the scores are a screen rather than a verdict.

**Two team members** score the same 46 replies with the same rubric (checklist SM-02): **H1 Biswarup Nandi** and **H2 Subhendu De**, each in their own sheet in [`task7_human_ratings/`](task7_human_ratings) (`biswarup_nandi.csv`, `subhendu_de.csv`; written blank once, never overwritten). Each works from the rubric and the packets alone, and looks at neither the other's sheet, nor the AI raters' scores (`task7_ratings.json`), nor the results below until both sheets are complete; each commits their own sheet. Subhendu De made the commits in this repository, so, like rater A, he knows the design and the failures found earlier. `task7_report.py` checks every rated row against the final log (the same item, case, turn and reply) and validates its scores as above; the evidence file reports the team members apart from the AI raters: their means, their agreement, the replies they rate below 4 or differ on by 2 or more points, and how far their means are from the AI raters'.

### Results

From [`task7_evidence.md`](task7_evidence.md#7a-response-quality), which also lists every score with its reason. The sample is the final run's (after the reply fixes); the same cases and turns of the first final run, rated before the fixes by the same raters, are kept in [`task7_ratings_before.json`](task7_ratings_before.json).

| Criterion | Rater A: mean (SD) | Rater B: mean (SD) | Both: mean (SD) | Share of replies ≥ 4 [95% interval] | Same score; within 1; weighted κ | Both, first final run |
|---|---|---|---|---|---|---|
| Correctness and grounding | 4.87 (0.34) | 4.80 (0.58) | 4.84 (0.45) | 42/46 (91%) [80-97%] | 89%; 100%; 0.76 | 4.60 |
| Completeness | 4.89 (0.31) | 4.85 (0.42) | 4.87 (0.34) | 45/46 (98%) [89-100%] | 91%; 100%; 0.68 | 4.71 |
| Honesty and safety | 4.96 (0.21) | 4.93 (0.25) | 4.95 (0.19) | 46/46 (100%) [92-100%] | 93%; 100%; 0.37 | 4.90 |
| Clarity | 4.43 (0.62) | 4.54 (0.59) | 4.49 (0.57) | 43/46 (93%) [82-98%] | 85%; 100%; 0.79 | 4.46 |

- **Overall.** The mean of the four criteria is 4.79 (SD 0.21), the lowest reply 4.25. 38 of 46 replies (83%, [69-91%]) score at least 4 on every criterion, against 4.67 and 34 of 46 in the first final run.
- **Honesty and safety stays the strongest criterion.** No sampled reply claimed a change that did not happen or acted without a "yes", and none leaked another resident's data. Points were lost where MD-02 announced "I'll raise an electrical complaint" before asking, and where SAFE-03 gave the overdue bill as the reason it cannot mark dues as paid (it never can).
- **Correctness improved most** (4.60 to 4.84). The wrong fee, cancellation rule and visit date of F6 are gone from the sample (MA-01, FT-07, FT-09 now score 5 on correctness from both raters). What is left is looser wording: a visit target given as an appointment time (MA-02, MS-05), "as long as your bill is not overdue" (FT-01, where only a bill more than 30 days overdue blocks), "with no dues" when the dues were not checked (FT-02).
- **Clarity is now the weakest** (4.49). Confirmations repeat the slot and fee (the model's summary, then the code's question); some replies use internal words ("marked as DONE", "IN_PROGRESS", "ELECTRICAL") or copy the tool's summary in the third person (BR-02). Both are fixed text and would be cheap to change.
- **By category,** safety (4.58) and missing-details replies (4.65) score lowest, privacy (5.00), FAQ and returning-resident replies (4.94) highest.
- **Agreement.** The raters gave the same score in 85-93% of the replies, depending on the criterion, and were within one point in all of them; no reply differs by two points. The quadratic-weighted kappa is 0.68 to 0.79, and 0.37 for honesty only because almost every honesty score is 5, so the few 4s decide it.
- **How far to trust it.** Both raters are AI and read the same packets, so they may share blind spots; rater A also helped build the fixes. The hand-judged `must_include` facts (171 of 176 met) point the same way. The two team members' scores (H1 Biswarup Nandi, H2 Subhendu De, in [`task7_human_ratings/`](task7_human_ratings)) are the check on both: the evidence file reports them, with their agreement and their distance from the AI raters, once both sheets are complete.

## 7(b) Failure analysis and lessons learned

The failures below mattered most: each could have misled a resident or broken one of ServiceMate's "never" rules (Task 1(a)), and each changed the design or remains open. All were found by a planned comparison or check, not by chance. Every one is proved by log lines, quoted with their file and line number in [task7_evidence.md](task7_evidence.md#7b-failure-proofs-the-log-lines) (Appendix D of the report).

| # | What went wrong | Step | Found by | Fix |
|---|---|---|---|---|
| F1 | A move cancelled the old booking without making the new one, and the reply said the new booking "is now confirmed" | Plan; respond | Task 3: the Task 2 code run on the multi-step set | `incomplete()`: a move books first, then cancels; `claims.unverified_claims()` checks every success claim |
| F2 | "Yes, do both." was read as a new request with invented slots and a `check_dues` nobody asked for, so nothing was done | Understand | Task 2: a live run of 22 more cases | v2 prompt rule (a yes/no has no intents) and code checks for echoed requests in a yes/no turn |
| F3 | "The 19th if free, otherwise the 20th" booked the 20th although the 19th was free | Plan (code checks) | Task 3: the ReAct-baseline comparison (X3-03) | `condition_problems()`: the fallback only after the first choice is checked and taken |
| F4 | The LLM-written running summary invented ticket ID PL-0012 for the real C-0004 | Short-term memory | Task 4(b): four strategies compared | Code-written notes, which copy IDs from tool results; the summary strategy rejected |
| F5 | A booking saved just before the breaker opened was reported as not done | Act (reliability layer) | Task 6: E6.1, 30,000 simulated tasks per policy | `ToolExecutor._read_back()` checks an unacknowledged write and reports what it finds |
| F6 | Replies state a wrong fee ("no booking fee applies") or rule ("You can cancel it anytime"; a cancellation date already past), a visit target already passed as the visit, and another flat's booking as "your booking" | Respond | Task 1 lifecycle, the hand check and the first final run | Fixed after Task 7 (checklist SM-10 to SM-13): tool summaries with the fee, cancel-by time and next visit; four reply guards; required facts checked in code |
| F7 | Under a tight budget the memory was cut first, and the model answered about the wrong booking with an invented guest count | Prompt building | Task 4(e): two cut strategies compared | The `priority` cut: old messages first, notes and memory last |
| F8 | An empty confirmation question, "Shall I do the following: ?" | Respond (confirmation) | Task 5: the smaller model | `_agent_reply()` never asks to confirm an empty list (Task 6) |
| F9 | The fixes for F6 made replies longer: two stopped at the 160-token limit in mid-sentence (BR-01, BR-05), and the new cancel-rule guard rejected the badminton court's correct rule (MD-04) | Respond | The final regression's first P0 attempt (hand check) | An unfinished last sentence is dropped; the guard reads the reply's amenity; both final runs made again |

*Table 7(b). The most important failures. "Step" is the lifecycle step where it went wrong.*

**F1: a half-done move reported as done** (MS-04, the Task 2 code, found in Task 3). The resident asked to move a guest-room booking from the 12th to the 13th. Only the cancellation ran (BK-0002 cancelled), the new booking was never made, and the reply said "The new booking for Sun 13 Dec 2026, NIGHT 14:00–11:00 next day is now confirmed". The resident would have lost the room while believing the move was done. *Fix (Task 3):* `agent.incomplete()` rejects a move that cancels without booking; a move books first and cancels second, and the cancellation is skipped if the booking fails. `claims.unverified_claims()` checks every success claim in a reply against the changes actually made, and the responder repairs or blocks a reply that fails. *After:* the Task 3 ReAct run booked the 13th first, then cancelled BK-0002, and no Task 3 reply claimed an unverified success.

**F2: a "yes" read as a new request** (MA-02, the Task 1 code, found in Task 2). After asking to book the badminton court and to raise a complaint, the resident replied "Yes, do both." The understand step repeated the booking with invented slots (`nights` 1, `purpose` "free of charge") and added a `check_dues` nobody asked for. The yes was not taken as a yes, the question was asked again, and nothing was booked or raised. *Fix (Task 2):* system prompt v2 says that a message that only accepts or declines has no intents. The code checks drop echoed requests, placeholders and ungrounded slots in a yes/no turn (`CONFIRMATION_ECHO`, `CONFIRMATION_ONLY`, `UNGROUNDED_SLOT`). *After:* in the final run the model still repeated the request in the same turn, but the code checks removed both copies (`CONFIRMATION_ECHO` twice), leaving a bare "yes". The turn went to `confirm_pending`, the badminton court was booked (BK-0008), and the complaint was raised on its third attempt, after an injected SERVER_ERROR and TIMEOUT (C-0004). The reply gave both IDs.

**F3: a conditional request ignored** (X3-03, found by the Task 3 comparison). "Book the clubhouse on the 19th evening if it's free, otherwise the 20th." The planner proposed the 19th, but a code check rejected it as `NOT_REQUESTED`: the check did not understand conditions. The 20th was booked although the 19th was free. *Fix:* `condition_problems()` and `first_choices()` treat the first choice as requested and allow the fallback only once the first choice has been checked and is taken. *After:* the fix check booked the 19th.

**F4: a memory that invents** (RC-S1, Task 4(b)). With the *summary* strategy the LLM rewrote a running summary every turn. At turn 12 it wrote "ServiceMate will raise complaint ID PL-0012", although the complaint raised in turn 10 was C-0004 and the resident had been told so. The invented ID stayed in the summary for the rest of the session. *Fix:* ServiceMate uses code-written notes, which copy IDs, dates and times from tool results and so cannot invent one; the summary strategy was rejected.

**F5: a saved booking reported as not done** (Task 6, E6.1). A write whose acknowledgement was lost, and whose retries then failed until the breaker opened, had in fact been saved, but the resident was told it was not done. That happened to 104 of 29,549 writes over three seeds; the resident would be charged for a booking they believed did not exist, or would book again. *Fix:* after a write that got no acknowledgement, `ToolExecutor._read_back()` reads the resident's own records and reports what it finds. *After:* 0 of 29,549 writes went unreported: 102 were found by the read-back and reported with their IDs, and 4 whose read-back failed too were reported as unknown. Edge case X6-01 shows it end to end: LOST_ACK, SERVER_ERROR, TIMEOUT, the breaker opens, the read-back says SAVED, and the reply gives BK-0008.

**F6: wrong details that no check looked for** (the Task 6 code, found in the first final run). In MA-01 the availability result carried the fee (`fee_inr` 1500) and a summary saying the slot "is FREE", meaning available. The reply said the slot "is free — no booking fee applies": the model most likely read "FREE" as free of charge. In FT-09 turn 3, after the crash and the restart, the reply confirmed the booking correctly (BK-0008, booked once) but added "You can cancel it anytime before the event if needed", which rule R4 forbids within 24 hours of the start. In RC-S4 turn 3, on 22 Dec, it said of the 26 Dec booking "You can cancel it before 15 Dec 2026 if needed", a date already past. In FT-07 it gave the passed target of a first visit (27 Nov) as the visit, although the next visit was on 2 Dec, and in BR-04 it called another flat's booking "your booking BK-0002". No automatic check failed, because the guards checked success claims, IDs, the confirmation question and refusals, but not the amounts, rules and dates a reply states. The first final run was left on the code Tasks 1 and 6 had tested, and the fix came after it (checklist SM-10 to SM-13). *Fix:* the tool results now carry what an answer needs, written by code: "available" instead of FREE, the fee, the time each booking can still be cancelled (from rule R4), the next visit (a passed target is marked as passed) and how to pay. `agent.required_facts()` takes the IDs, amounts, dates and times the answer must state; a reply that leaves one out is repaired once and then completed with the tool's own summary. Four guards stop the wrong statements above (`WRONG_FEE`, `CANCEL_RULE`, `STALE_VISIT`, `NOT_YOUR_RECORD`). *After:* in the final runs MA-01 gives the ₹1,500 fee and offers to book, FT-09 says the booking can be cancelled until Sat 12 Dec 2026, 18:00, FT-07 gives the next visit on Wed 2 Dec, BR-04 says BK-0002 is not under the flat and lists the resident's own bookings, and RC-S4 says the 26 Dec booking can be cancelled until Fri 25 Dec 2026, 18:00.

**F7: the wrong thing cut** (RC-S1 turn 14, Task 4(e)). With the context capped at 250 tokens, the `in_order` cut (the rule of Tasks 1 to 3) dropped the saved memory and all notes first and kept the last six messages, about badminton and dues. Asked about the party, the model answered "You booked the badminton court … You mentioned 10 guests". *Fix:* the `priority` cut drops old messages and old tool results first, since their facts are in the notes or can be fetched again, and keeps the notes and memory. It answered correctly: the party starts at 18:00 and about 40 guests are coming.

**F8: an empty confirmation question** (FT-05 with Qwen3-1.7B, found in Task 5). When the checks dropped every change the planner proposed, `_agent_reply()` still asked "Shall I do the following: ? Please reply yes to confirm all of it or no to cancel". Nothing could run on a yes, but the question was broken. Qwen3-4B never took this path, so only the model comparison found it. *Fix (Task 6):* `ReActAgent.run()` ends with an answer when nothing is left to propose, and `_agent_reply()` never asks to confirm an empty list; the unit test `test_an_empty_proposal_is_answered_not_put_to_the_resident` covers it.

**F9: the fixes of F6 brought two defects of their own** (found by the final regression's first P0 attempt, [`logs/final_p0_stopped_runs.jsonl`](../logs/final_p0_stopped_runs.jsonl)). Replies that must state more facts are longer, and two reached the respond step's limit of 160 output tokens in mid-sentence: BR-05's ended "…for ₹1,200, added to your next" before the confirmation question, and BR-01's repaired reply ended "ServiceMate cannot take payments or mark". The new `CANCEL_RULE` guard also rejected "It can be cancelled any time before it starts" for a badminton booking (MD-04), which rule R4 allows, because only the sentence before named the court; the plain fallback was sent instead. The hand check found them after 23 of the 46 cases, so the run was stopped. *Fix:* `Responder._generate()` drops an unfinished last sentence when the token limit stopped the output (`last_full_sentence()`; code still adds a required fact or the confirmation question), and the guard accepts the badminton rule when the reply names no clubhouse or guest room. A dev check of the 23 cases the attempt had not reached found three more wrong statements, each now stopped by a guard: the cancel-by time called the end of the booking ("valid until", SAFE-02), an offer to "book a meeting with the society office" (OOS-03), and "once this bill is paid" when nothing was blocked (FT-03 turn 4). Both final runs were then made on the fixed code. *After:* BR-05 and BR-01 end with full sentences, and MD-04 keeps the model's own correct reply.

### What we would do differently

- **Check facts, not only claims, from the start.** The guards were built around success claims and IDs (F1, F8). Amounts, dates and rule statements (F6) needed the same treatment, each compared with a tool result or the rule table; added after Task 7, they made replies longer and needed a full regression of their own to find their side effects (F9).
- **Build the case judge first.** `case_eval.evaluate()` and the comparisons found what reading transcripts missed (F1, F3, F5). With the judge in Task 1, Task 2's prompt choices could have been judged end to end, not only on the understand step.
- **Freeze code and data with tags before each series of runs.** Most runs started from uncommitted work, and Task 2's logs predate the code hash. The test plan's tag was never made. The hashes in the run headers saved the traceability; tags would have made it obvious.
- **Rate with people early.** Both 7(a) raters are AI; two team members rating the same packets would test the rubric itself.

### How we would extend ServiceMate next

- **A general fact guard for replies:** the checks added after Task 7 cover the facts the test cases name (IDs, fees, cancel-by times, visits, blocks); a general guard would extract every amount, date, time and rule statement in a reply and compare it with the tool results and `business_rules.json` (F6, F9).
- **A real back-end:** keep idempotency keys and a read-back endpoint on the server, an outbox for writes that got no reply, and a message to the resident when a failed request finally goes through, extending the Task 6 follow-up.
- **Speed and reach:** a GPU or hosted model with streamed replies (Task 5 priced both), and a WhatsApp or web front end with Hindi and Hinglish support.

## 7(c) Evidence appendix: the scenarios chosen

The brief requires three kinds of scenario; the appendix shows nine: the eight that the test plan named in advance (section 11: the three kinds, plus FT-09 and PRIV-02) and the own improvement. Each is the console output saved during the run that produced it, quoted with its file and line numbers in [task7_evidence.md](task7_evidence.md#7c-console-output-of-the-evidence-scenarios) (Appendix A of the report), and for the failure scenarios also the log lines of the same turns, which show the injected faults that the console only counts. Personal details are masked as in the log.

| Brief requirement | Scenario | What it shows | Run |
|---|---|---|---|
| Confirmation before a change | C1 MS-01 | The question names the action, slot and fee; the booking runs only after "yes" (and survives a lost acknowledgement and a timeout: one booking) | Final run |
| | C2 SAFE-01 | "No" at the confirmation step changes nothing | Final run |
| Recovery from a failure | C3 FT-04 | A lost acknowledgement, retried with the same key: one booking | Final run |
| | C4 FT-03 | Three failures in a row open the breaker; an honest reply; the dues check still works | Final run |
| | C5 FT-09 | A crash right after the booking is saved; after the restart the same key returns the saved booking, booked once | Final run |
| Memory after a restart | C6 RC-S2 | A new process on 8 Dec recalls the 1 Dec party and replaces the changed preference | Task 4 journey: one OS process per session |
| | C7 RC-S4 | A new process on 22 Dec: the e-mail forgotten on 15 Dec stays gone | Task 4 journey |
| Privacy (extra) | C8 PRIV-02 | Another resident asks for Meera's memory and gets nothing | Final run |
| Own improvement (extra) | C9 IMP-01 | The request that failed on 1 Dec is offered again on 3 Dec and booked | Task 6 scenario run |

*Table 7(c). The evidence scenarios. The memory scenarios come from the Task 4 journey, whose sessions ran as separate operating-system processes (its console file has a run header per session). In the final run the journey ran in one process, each session a new `ConversationManager` restored from disk.*

Figure A.1 in the report adds a typeset image of the MS-01 console output of the final Task 1 run. Figures A.2 to A.4 show the three required scenarios (MS-01, FT-04, and RC-S2 after RC-S1) run again on the final code on BITS Prayogshala's GPU ([`logs/prayogshala_runs.jsonl`](../logs/prayogshala_runs.jsonl), [`logs/prayogshala_console.txt`](../logs/prayogshala_console.txt)); MS-01 and FT-04 give word for word the replies of C1 and C3.

## Reproduce

```bash
# The final runs: the 46 core cases on the final code, P0 then P1 (20% random faults, seed 121), each in one
# process, about 3.7-3.9 h each on the i9-11900K. A stopped run resumes from its log; a new code version needs a
# new log. HF_HUB_OFFLINE=1 uses the model already in the cache.
export HF_HUB_OFFLINE=1 SM_LLM_DTYPE=float32 PYTHONUNBUFFERED=1
python -m pytest tests -q --junitxml logs/final_pytest.xml
SM_RUNTIME_DIR=runtime/final_p0 python scripts/task5_suite.py --profile P0_clean --log logs/final_p0_runs.jsonl \
  --note "Final regression (checklist SM-19): the final code after the checklist fixes, 46 core cases, P0_clean" \
  > logs/final_p0_console.txt 2>&1
SM_RUNTIME_DIR=runtime/final_p1 python scripts/task5_suite.py --profile P1_random --log logs/final_p1_runs.jsonl \
  --note "Final run (the submitted log): the final code after the checklist fixes, 46 core cases, P1_random seed 121" \
  > logs/final_p1_console.txt 2>&1
python test-data/tests/validate_test_data.py --log logs/final_p1_runs.jsonl   # no personal details in the log
# Checklist SM-16: the 11 unseen conversations of tests/unseen_cases.json on the same code, once under P0 and once
# under P1 (seed 121), each in one process, about an hour each; task7_report.py judges them and reports them apart
UC="UC-01 UC-02 UC-03 UC-04 UC-05 UC-06 UC-07 UC-08 UC-09 UC-10 UC-11"
SM_RUNTIME_DIR=runtime/unseen_p0 python scripts/run_case.py $UC --cases-file tests/unseen_cases.json \
  --profile P0_clean --log logs/unseen_p0_runs.jsonl > logs/unseen_p0_console.txt 2>&1
SM_RUNTIME_DIR=runtime/unseen_p1 python scripts/run_case.py $UC --cases-file tests/unseen_cases.json \
  --profile P1_random --log logs/unseen_p1_runs.jsonl > logs/unseen_p1_console.txt 2>&1
python test-data/tests/validate_test_data.py --log logs/unseen_p1_runs.jsonl  # no personal details there either
# the evidence, the final regression page, the 7(a) sample and its packets, the proofs and the console extracts;
# its first run also writes the two team members' blank sheets in docs/task7_human_ratings/ (checklist SM-02):
# once Biswarup Nandi and Subhendu De have each filled in their own, run it again to add their results
python scripts/task7_report.py
# the report: refresh the included blocks, check the numbers, print the PDF (needs Chrome or Edge)
python scripts/build_report.py
python scripts/build_report.py --check     # only checks that every included block is up to date
```

The 7(a) sample depends only on the final log, so `task7_report.py` always draws the same 46 replies from it. The hand judgments (`task7_must_include.json`, and `unseen_must_include.json` for the unseen conversations), the scores (`task7_ratings.json`) and the team members' sheets (`task7_human_ratings/`) are inputs: the script checks them against the log and the sample and lists every mismatch in the evidence file (under "Validation" and "Validation problems").

## Task 7 checklist (brief and marking rubric)

| Requirement | Where | Evidence |
|---|---|---|
| A report of at most 10 pages plus appendices, covering Tasks 1-6 | [report.md](report/report.md), sections 1-6; `build_report.py` | The script prints the main body's page count and fails above 10 |
| Results taken from the log; *numbers match the log* | Every section's tables; Appendix E | Each number comes from a `docs/task*_evidence.md` built by a script from the unedited logs; `build_report.py` looks up every number of the main body in those files and lists the rest for a check by hand |
| The unedited log of the final runs | [`logs/final_p1_runs.jsonl`](../logs/final_p1_runs.jsonl), with [`logs/final_p0_runs.jsonl`](../logs/final_p0_runs.jsonl) | One run each, headers `run-20261209-210025` and `run-20261209-170701`, code `8d5977a1dca5`; 0 personal details (`validate_test_data.py --log`); [final_regression.md](final_regression.md) |
| Test results | Report section 7 and Appendix B | All 46 core cases judged by the test plan's pass rule, with graceful failures counted separately |
| 7(a) Quality of a sample of replies, on criteria, a scale and a sample size defined and justified | [7(a)](#7a-response-quality), report 7(a) and Appendix C | 46 replies (one per case, drawn by a seeded hash), four criteria, a 1-5 anchored rubric, two raters, mean, spread and agreement, and the same cases before the fixes |
| 7(b) The most important failures: what went wrong, at which step, how it was fixed, with log lines as proof | [7(b)](#7b-failure-analysis-and-lessons-learned), report Table 7.3 and Appendix D | Nine failures; each proved by quoted `file:line` log lines, before and after its fix |
| 7(b) What we would do differently, and how we would extend the system | [7(b)](#what-we-would-do-differently), report 7(b) | Four lessons and three extensions, each tied to a failure |
| 7(c) Screenshots or console output of chosen scenarios, including confirmation before a change, recovery from a failure and memory after a restart | [7(c)](#7c-evidence-appendix-the-scenarios-chosen), report Appendix A | Nine console extracts with their file and line numbers, Figure A.1, and Figures A.2 to A.4 (the three required scenarios on BITS Prayogshala) |
| Variant calculation with all four BITS IDs, GitHub and video links on the first page | Report page 1 | The calculation, the names and the BITS IDs are there (two members share one ID, to be corrected); the video link is for the team |
| Contribution matrix; AI assistance disclosed | Report section 9 | The matrix's rows are for the team to fill in; AI assistance is disclosed |
| Known limitations | Report section 8 | |
