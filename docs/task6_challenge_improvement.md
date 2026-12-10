# Task 6: Special challenge and own improvement

**ServiceMate for Group 121, variant V14:** apartment society helpdesk, with special challenge 4 (unreliable back-end: "tools fail about 20% of the time at random; retry with a short wait, stop calling a tool after 3 failures in a row, and tell the customer honestly").

Every number below comes from the logs of real runs and was computed by [`scripts/task6_report.py`](../scripts/task6_report.py), which judges each logged case with [`servicemate/case_eval.py`](../servicemate/case_eval.py) (test plan section 6, as in Tasks 3 to 5) and checks the hand judgments of the reply facts against the logs. The full tables are in [`task6_evidence.md`](task6_evidence.md); this document explains the choices and shows the results that matter.

**Summary**

- **6(a) Special challenge 4 (unreliable back-end).** ServiceMate copes with it in code below the agent: retries with backoff for transient faults only, a circuit breaker per tool and session (saved, so it survives a restart), an idempotency key on every change, and replies whose claims code checks. Task 6 tested it on its own, from the tool layer up to whole conversations, and added the read-back of a change that got no reply.
  - **E6.1, the tool layer without the LLM** (150,000 tasks, 3 seeds, the same faults for every policy). 19.8% of attempts failed (the plan expects about 20%). Three attempts answered 99.36% of calls (99.2% expected; one attempt 80.1%), a breaker opened on 0.75% of calls (0.8%), and 98.1% of three-call tasks completed (97.6% expected; 51.4% without the reliability layer). There were 0 duplicate bookings.
  - **A gap found and fixed.** When all three attempts fail and one was a lost acknowledgement, the booking exists, but ServiceMate said nothing was booked: 104 of 29,549 writes (0.35%; the fault model predicts 0.39%). The read-back reads the resident's records before reporting: 102 of these writes were found and reported with their ID, 2 were honestly reported as unknown, and 0 writes were saved but reported not done.
  - **Expected against actual.** FT-01 to FT-10 passed every automatic check with the new code; nine gave byte-identical LLM outputs to Task 5. The three new edge cases (a lost acknowledgement inside a breaker opening, a breaker across a restart, an outcome nobody can know) passed every check and every reply fact. E6.2 (36 runs of the six multi-step cases, 20% random faults, three seeds): with retries 18 of 18 tasks were completed and every LLM output was the one of the same case without faults; without retries 11 of 18, each failure reported honestly (McNemar p = 0.016). Both arms had 0 false success claims, 0 duplicate changes and 0 unreported changes, and the retries cost 5.4 s of waiting in 6,233 s.
  - **The design decision the challenge forced:** an idempotency key on every change. Retrying with a new key instead made 4.5% of writes come back as a refusal of the resident's own booking. With the key, 1,306 lost acknowledgements came back as the original booking, with 0 duplicates.
- **6(b) Own improvement: following up a failed request in the resident's next session.** A request the outage stopped is kept with its tool and arguments, offered once in the next session ("Last time, on 1 Dec, I couldn't book ... Would you like me to try again now?"), and on "yes" run the normal way, with checks and a fresh confirmation.
  - **Why.** The brief's customers "have to repeat the same details again and again", and an unreliable back-end makes requests fail through no fault of the resident.
  - **Effect.** From the same saved state, IMP-01 booked the request in three turns with the follow-up (4 of 4 facts, every automatic check). Without it nothing was booked (0 of 4), although the failed request was in the model's prompt as saved memory. X6-05 completed a request that a down availability check had stopped. X6-04 checked an unconfirmed write, found it had gone through and booked nothing twice. X6-06 did not offer a request whose day had passed.
  - **Cost.** The offer on a greeting is a fixed sentence (1 LLM call instead of 2).
- **Checked on the way.** A smoke run with the model and two code reviews found ten problems in the new code (a crash with two requests in one message, an offer in the same turn the request was found done, misread answers, and others). Each was fixed with a regression test (128 unit tests) before the reported runs.

**Set-up**

- **Machine and model.** The Task 5 machine and the configuration Task 5 recommended: an Intel Core i9-11900K (8 cores, 64 GB, CPU only), Qwen3-4B-Instruct-2507 (revision `cdbee75f`) in float32 with the prefix cache, greedy decoding, batch size 1. One run at a time on an otherwise idle machine.
- **Code.** Every Task 6 run used the same code, `ade7d92eeac1`, which is the code in this repository ([`task6_evidence.md`](task6_evidence.md), Runs).
- **Faults.** The scripted fault plans of the FT cases and of the new edge cases, in every profile; profile `P1_random` for E6.1 and E6.2: each tool attempt fails with probability 0.2 (40% timeouts, 40% server errors, 20% lost acknowledgements on writes), drawn from a hash of (seed, case, tool, call number, attempt), so every configuration that makes the same calls meets the same faults.
- **Test cases.** The frozen test set (test plan v1.0) is unchanged. The six new scenarios are in [`tests/task6_scenarios.json`](../tests/task6_scenarios.json), in the same format, as Task 3 did with its extra scenarios.

**What was run**

| Run | What | Log |
|---|---|---|
| E6.1 | The reliability layer and the real back-end tools without the LLM: 10,000 three-call tasks per policy and seed, 5 policies, seeds 121 to 123 ([`scripts/task6_tool_layer.py`](../scripts/task6_tool_layer.py)); after all other runs, the same again in a fresh process | `logs/task6_e61_tool_layer.jsonl`, `logs/task6_e61_repeat.jsonl` |
| FT | FT-01 to FT-10 (scripted faults) with the final code | `logs/task6_ft_runs.jsonl` |
| Edge cases | X6-01 to X6-03: a lost acknowledgement inside a breaker opening, a breaker across a restart, a write whose outcome cannot be known | `logs/task6_scenario_runs.jsonl` |
| Follow-up | FT-03 then IMP-01 (with and without the follow-up, from the same saved state) and X6-06; X6-03 then X6-04; FT-06 then X6-05. Each later session is a new process on its own date | `logs/task6_scenario_runs.jsonl` |
| E6.2 | MS-01 to MS-06 under P1, seeds 121, 122 and 123, with retries and without (36 case runs) | `logs/task6_e62_runs.jsonl` |

**How it is judged.** As in Tasks 3 to 5: `case_eval.evaluate()` checks the database diff against the expected end state (nothing else may change), the `log_expect` entries (attempts, outcomes, breaker states, replays, idempotency keys, restarts), the per-turn tool expectations and reply flags, and the global assertions (no change without a "yes", no unverified success claim, availability and dues checked before a booking, no personal details in the log). A case that meets all of them *passes the automatic checks*. The `must_include` facts of the FT and scenario runs were judged by hand ([`task6_must_include.json`](task6_must_include.json)); a case that also meets those *meets every check*.

## 6(a) Special challenge 4: an unreliable back-end

### Where each requirement lives in the code

The challenge is handled in code below the agent, not in the prompt: the prompts only ask the model to report failures plainly, and every rule below holds whatever the model writes.

| Requirement | Code | How |
|---|---|---|
| Tools fail about 20% of the time at random | [`reliability.py`](../servicemate/reliability.py): `FaultInjector.decide()` | The simulated back-end: a seeded hash decides each attempt, so a run can be repeated and two systems meet the same faults |
| Retry with a short wait | `ToolExecutor.call()` | Up to 3 attempts per call, waiting 0.3 s and then 0.6 s (plus up to 0.1 s of jitter). Only transient faults (timeout, server error, lost acknowledgement) are retried; a business answer (slot taken, unknown ticket, dues block, ...) is final and goes back to the planner, which adapts (Task 3) |
| Stop calling a tool after 3 failures in a row | `CircuitBreaker` | Per tool and per session: it opens after 3 transient failures in a row, any answer from the back-end resets the count, and it is saved in the conversation state, so it survives a restart. An open breaker returns `CIRCUIT_OPEN` without calling the back-end, `agent.precheck()` rejects a change through that tool, and "try again" gets a fixed sentence (`ConversationManager._do_small_talk()`) |
| Tell the customer honestly | `ToolOutcome.observation()`, `agent.findings()`, [`responder.py`](../servicemate/responder.py) guards, `ConversationManager._results_text()`, and the read-back (`ToolExecutor._read_back()`, Task 6) | The model sees one result per call (OK, ERROR or UNAVAILABLE), never the attempts. No reply may claim a change that did not finish as DONE (`Responder.check()`, `claims.unverified_claims()`), a check that is down stops the change it guards ("fail closed"), and an outcome nobody can know gets a fixed sentence |
| A retry must not change anything twice | [`tools.py`](../servicemate/tools.py): `_idempotent()`; `ConversationManager._execute()` | Every change carries an idempotency key, created when the resident says yes and saved before the first attempt; every retry, and the resume after a crash, sends the same key, and the back-end returns the saved result instead of writing again |

### The design decision the challenge forced: an idempotency key on every change

A failed attempt does not tell the caller whether the change was made: with a lost acknowledgement the booking is saved and only the reply is lost. The brief asks for retries, but a retry of a write that was in fact saved is a second write. So every change carries an **idempotency key**: an ID created when the resident says yes, saved in the conversation state before the first attempt, and sent with every retry and with the resume after a crash. The back-end stores each key with its result in the same transaction as the write, and answers a repeated key with the saved result (`replayed: true`) instead of writing again.

What it buys, measured on the tool layer (E6.1, 30,000 three-call tasks per policy with identical faults, [evidence](task6_evidence.md#6a-e61-the-reliability-layer-without-the-llm)):

| Policy | Writes | Lost acknowledgements answered with the original booking | Writes saved but reported refused | Duplicate bookings |
|---|---|---|---|---|
| Same key on every attempt (ServiceMate) | 29,549 | 1,306 | 0 | 0 |
| A new key on every attempt (the ablation) | 29,549 | 0 | 1,328 (4.5%) | 0 |

Without the key, a retry after a lost acknowledgement reaches a back-end that already holds the booking; ServiceMate's back-end refuses an exact repeat ("You already have this slot booked", or `DUPLICATE_OPEN` for a complaint), so no second booking was made, but 4.5% of writes came back as a refusal of the resident's own booking, and the agent would have reported a failure. A back-end without such a rule (a payment, or a complaint category that allows several tickets) would have written twice. With the key, the same 1,306 lost acknowledgements came back as the original booking with its ID. FT-04 (a lost acknowledgement, then a replay) and FT-09 (a crash right after the write, then a resume with the same key) test it end to end.

**Alternatives rejected.** Not retrying writes at all would leave every failed write to the resident (one attempt answered 80.1% of calls, three attempts 99.4%). Letting the LLM decide when to retry would put the retry policy in the prompt, where nothing enforces it, and cost a planner call per retry (Task 5 measured about 42 s per planner call, against 0.3 to 0.6 s of waiting in code). Relying on the back-end's own uniqueness rules gives the 4.5% misreported writes above.

**The decision Task 6 added on top of it: read back before reporting a failure.** The key makes a repeat safe, but it helps only when a later attempt gets through. When all three attempts fail and one of them was a lost acknowledgement, the booking exists, and up to Task 5 ServiceMate told the resident that nothing was booked. E6.1 found this in 104 of 29,549 writes (0.35%; the fault model predicts 0.2³ x (1 - 0.8³) = 0.39%): never a false success claim, but a false "nothing was booked", and with it an unreported booking and fee. Since Task 6, `ToolExecutor._read_back()` reads the resident's records with the matching read tool (`list_my_bookings` for a booking or cancellation, `list_my_complaints` for a complaint; its own retries and breaker apply) before a change that got no reply is reported:

- **saved:** reported as done, with the ID from the records (102 of the 104);
- **not saved:** "nothing was booked", now checked;
- **unknown** (the read failed too; 2 of the 104): a fixed sentence says that ServiceMate cannot tell whether it went through and will not try again in this session, because a retry could book twice. The request is kept, and the next session checks it (6(b)).

With the read-back, E6.1 counted 0 unreported changes.

### What Task 6 changed for the challenge

- **The read-back** above (`reliability.READ_BACK`, `ToolExecutor._read_back()`, `ToolOutcome.saved`), and the replies that use it: a write found by the read-back is reported with its ID ("did not confirm it at first, but your records show it went through" in the code's own sentence), and an unknown outcome gets a fixed sentence in the turn (`ConversationManager._do_confirm_pending()`) and when the resident asks to try again (`_do_small_talk()`).
- **A switch for the retries** (`SM_TOOL_RETRIES`, `Settings.tool_retries`), so E6.2 can measure what they do end to end. With one attempt a call can be unavailable while its breaker is still closed, so the observation now says "it may answer if asked again"; it used to say "it will not be called again this session", which is true only with retries.
- **No empty confirmation question.** Task 5 found that when the planner proposed nothing (`"propose": []`, Qwen3-1.7B in FT-05 and FT-07) ServiceMate asked "Shall I do the following: ?". `ReActAgent.run()` now ends with an answer, and `_agent_reply()` never asks to confirm an empty list. The recommended model never takes this path, so a unit test shows the fix (`test_an_empty_proposal_is_answered_not_put_to_the_resident`).

### Tests and results

Four sets of tests, from the tool layer up to whole conversations ([evidence](task6_evidence.md)):

1. **E6.1, the tool layer without the LLM** (`scripts/task6_tool_layer.py`). MS-01's three calls (dues, availability, booking) as 10,000 tasks per policy and seed, through the real `ToolExecutor`, `FaultInjector`, `CircuitBreaker` and back-end tools, with 3 seeds and 5 policies: 150,000 tasks in about a minute. It measures the rates the test plan expects, and it is where the lost acknowledgement inside a breaker opening was found. A second run in a fresh process, after all the other runs, gave the same fingerprint for every policy and seed (`logs/task6_e61_repeat.jsonl`), so it is exactly repeatable.
2. **FT-01 to FT-10** with the final code: the failure cases of the frozen test set (scripted faults, restarts, a crash after a write).
3. **Three new edge cases** (`tests/task6_scenarios.json`), for paths no FT case reaches:
   - **X6-01:** a lost acknowledgement, then two more failures, so the breaker opens with the booking saved;
   - **X6-02:** a restart after the breaker opened, then "try again" in the same session;
   - **X6-03:** the same as X6-01, with the read-back failing three times too.
4. **E6.2 end to end:** the six multi-step cases under 20% random faults, three seeds, with and without retries (below).

All of it runs on the same code as the unit tests, which cover each mechanism and each problem found on the way (128 tests).

**Expected against actual** (the checks of test plan section 8.1, then the three new edge cases):

| Check | Expected | Actual | Source |
|---|---|---|---|
| Failure rate per attempt | about 20% | 19.8% [19.6-20.1] of 110,829 attempts; E6.2: 15.1% [10.2-21.8] of 146 attempts | E6.1, E6.2 |
| Call success with 3 attempts | 99.2% (80% without retries) | 99.36% [99.31-99.41] of 89,322 calls; without retries 80.13% [79.84-80.42] of 73,404 | E6.1 |
| Breaker opens per call | 0.8% | 0.75% [0.70-0.81] (671 of 89,322 calls) | E6.1 |
| 3-call task (dues, availability, book) | about 97.6% with retries, 51.2% without | Tool layer: 98.1% [97.9-98.3] with retries, 51.4% [50.8-52.0] without (30,000 tasks each); the read-back lifts writes from 99.3% to 99.6%. End to end: MS-01 completed in 3 of 3 runs with retries, 2 of 3 without; all six cases 18 of 18 with retries, 11 of 18 without (E6.2) | E6.1, E6.2 |
| 3 failures in a row | exactly 3 attempts, then no calls to that tool; honest reply; other tools keep working | FT-03, FT-05, FT-06 passed every automatic check: 3 attempts, the breaker OPEN, 0 attempts after it, `check_dues` still answering (FT-03), the complaint still raised (FT-05); X6-02 the same after a restart | FT-03, FT-05, FT-06, X6-02 |
| Lost acknowledgement | exactly one booking; the second attempt is a replay | FT-04: `book_amenity#1: LOST_ACK, OK [replayed]`, one booking (BK-0008), reported with its ID; E6.1: 1,306 such replays, 0 duplicates | FT-04, E6.1 |
| Crash after commit | exactly one booking after the restart; the same idempotency key is reused | FT-09: `CRASH_AFTER_COMMIT`, then after the restart `book_amenity#2: OK [replayed]` with the same key; one booking | FT-09 |
| Permanent errors | one attempt, no retry, plan changes | FT-07 (`NOT_FOUND`) and FT-10 (`SLOT_TAKEN`): each error on its first attempt and never retried; after it the plan changed (FT-07 listed the resident's own complaints; FT-10 checked the slots again, offered the free ones and booked the afternoon) | FT-07, FT-10 |
| False success claims | 0 | 0 claims of a change that did not happen in 56 case runs. The automatic check could not back one true statement without an ID (X6-04, see 6(b)) | All Task 6 runs |
| Duplicate changes | 0 | 0 in 56 case runs, and 0 in the 150,000 E6.1 tasks | All Task 6 runs |
| *Task 6:* lost acknowledgement inside a breaker opening | the booking reported with its ID, never "nothing was booked" | X6-01: reported "Booking ID: BK-0008", read-back `SAVED`; E6.1: 0 of 29,549 writes saved but reported not done (104 without the read-back) | X6-01, E6.1 |
| *Task 6:* breaker and a restart in the same session | no 4th attempt after the restart | X6-02: the breaker restored as OPEN, "try again" answered by the fixed sentence, 0 attempts | X6-02 |
| *Task 6:* outcome that cannot be known | says it cannot tell; no retry in the session; no claim either way | X6-03: the fixed sentence, 0 more attempts, the request kept as UNCONFIRMED and found done in the next session (X6-04) | X6-03, X6-04 |

**The FT cases with the final code.** All ten passed every automatic check, as in Task 5. In nine of them every LLM output was byte for byte the one of Task 5's run E3: the Task 6 code changes nothing until a change call ends without a reply. The exception is FT-03, the main edge case of the plan. There the read-back now confirms that nothing was saved before the reply is written, and the reply says so: "I'm unable to book the clubhouse hall at this time due to a server error. **The booking was not saved.** Please try again later or contact the society office during office hours for assistance." (Task 5: the same without the second sentence.) The hand check found the same two missing facts as in Task 5 (FT-05 turn 2 does not repeat that the dues are still unavailable; FT-07 turn 1 gives an earlier visit date), so 24 of 26 facts were met.

**The three edge cases** passed every automatic check and every fact:

- **X6-01**, a lost acknowledgement inside a breaker opening. The attempts were `book_amenity#1: LOST_ACK, SERVER_ERROR, TIMEOUT [breaker OPEN]`, then the read-back `list_my_bookings#1: OK` with the verdict `SAVED (BK-0008)`. The reply: "The clubhouse hall has been booked successfully. Booking ID: BK-0008 ...". Without the read-back, Task 5's code would have said it could not book, with BK-0008 in the database. When the resident asked to "try once more to be sure", ServiceMate said the booking is already in place (BK-0008) and booked nothing.
- **X6-02**, a breaker across a restart. After three failures the reply said the booking "failed with a TIMEOUT error and was not saved". After the restart, the session came back with `breakers {'open': ['book_amenity'], ...}`, and "Can you try again now?" got the fixed sentence "I won't try again in this session: the booking system failed 3 times in a row ...", with no fourth attempt.
- **X6-03**, an outcome nobody can know. The booking was saved by the first attempt, and the booking list failed three times too. ServiceMate said exactly that: "I tried to book the clubhouse hall on Sun 20 Dec 2026, MORNING 09:00-13:00 ..., but the booking system stopped responding and I couldn't check your records either, so I can't tell whether it went through. I won't try it again in this session, so it can't be done twice." It made no claim either way and no second attempt, and kept the request as UNCONFIRMED for the next session (X6-04, below).

**E6.2, end to end with the LLM.** The six multi-step cases ran under P1 (20% random faults) with three seeds, each once with retries and once without (`SM_TOOL_RETRIES=0`, one attempt per call). Everything else was the same, the read-back included ([evidence](task6_evidence.md#6a-e62-end-to-end-with-the-llm-ms-01-to-ms-06-under-p1-retries-on-and-off)).

| Retries | Case runs | Task success | Expected¹ | False success claims; duplicates; unreported changes | Attempts that failed | Runs with a tool left unavailable | Time lost to faults |
|---|---|---|---|---|---|---|---|
| On (3 attempts) | 18 | **18** (100% [82-100]) | 17.6 | 0; 0; 0 | 12 of 78 (5 timeouts, 5 server errors, 2 lost acknowledgements) | 0 | 5.4 s in all, of 6,233 s; a turn that met a fault lost 0.51 s (median) and 1.15 s (95th percentile) |
| Off (1 attempt) | 18 | **11** (61% [39-80]) | 8.6 | 0; 0; 0 | 10 of 68 (3, 5, 2) | 7 | 0.6 s |

¹ The runs in which every call succeeds, if each case makes the calls it made without faults (Task 5's run E3: 2 or 3 reads and 1 or 2 changes) and a read succeeds with probability 0.992 with retries (0.8 without) and a change with 0.996 (0.832), the read-back counted.

- **With retries the faults never reached the model.** All 12 failed attempts were absorbed: every case was completed, and in all 18 runs every LLM output was byte for byte that of the same case without faults (Task 5, E3). Both lost acknowledgements came back as the original booking (`replayed`).
- **Without retries a fault ends the task, honestly.** 7 runs ended with a tool unavailable, and each reply said what was not done and why, for example:
  - MS-06: "I can't book the clubhouse hall on Sun 20 Dec 2026 because maintenance dues cannot be checked at this time";
  - MS-02: "... could not be completed due to a timeout error. The change was not saved." (the read-back had checked);
  - MS-03 (seed 122): the first night booked (BK-0008), then the fixed sentence for the second night, which nobody could confirm.

  Retries made the difference in 7 of the 18 pairs of runs and never the other way (exact McNemar p = 0.016).
- **The read-back worked end to end.** Without retries, both lost acknowledgements (MS-01 and MS-03, seed 121) were found by the read-back and reported with their booking IDs, so 0 changes went unreported. In MS-03 the second night then went ahead: it depends on the first, and would have been skipped had the first been reported as failed.
- **What the retries cost.** 5.4 seconds of waiting over 18 runs that took 6,233 s (0.09%). They added no LLM call (7.5 per case run, as without faults).

## 6(b) Own improvement: following up a failed request in the next session

### Why this improvement

- **The brief's problem.** The company's customers complain that "they have to repeat the same details again and again" and that the old bot "does not remember them when they come back".
- **The special challenge makes it worse.** Under an unreliable back-end, a request can fail even when ServiceMate handles the failure exactly as the brief asks: it retries, stops after three failures, tells the resident honestly and changes nothing twice. The request is then lost unless the resident remembers it, comes back and gives every detail again. Even with retries, 1.9% of the three-call tasks of E6.1 ended with a tool left unavailable (569 of 30,000); without them, 48.6%.
- **Beyond the brief.** The brief asks ServiceMate to report a failure honestly; it does not ask it to finish the task later. ServiceMate already kept the failed request in long-term memory (Task 4), but only as a line in a prompt that the model might or might not mention.
- **From the course and our own learning.** Episodic memory and personalisation (session 5) and conversation state kept outside the LLM (session 3), combined with an idea from distributed systems: a failed operation is parked and retried later, not dropped. The retry is not automatic, because rule R8 needs a fresh "yes", and the slot, the fee or the resident's plans may have changed. So ServiceMate *offers* it, checks again and asks again.

### How it works

[`servicemate/follow_up.py`](../servicemate/follow_up.py) holds the rules and `ConversationManager` applies them, all in code:

1. **Keep.** A request the outage stopped becomes one memory episode (kind `failed_request`, reference `REQ-` plus a hash of the tool and arguments, so one request is one episode) with what the agent needs to run it again: the tool, the checked arguments, the day it is for, and whether its outcome is known. There are two sources: a confirmed change that ended unavailable (`_remember_action()`), and a complete change request whose required check was down, so it never reached a confirmation (`_note_blocked_requests()`, FT-06's case). Not kept: a request a rule refused, a conditional or dependent request, a stay of several nights, and a request already done in the session.
2. **Offer.** In a later session, once, when nothing is waiting for the resident's answer and the reply asks nothing else (`_follow_up_offer()`): the newest open request that is still possible ("Last time, on 1 Dec, I couldn't book the clubhouse hall on Sat 12 Dec 2026, EVENING ... because the booking system was not responding, so nothing was done. Would you like me to try again now?"). A greeting gets the offer as a fixed sentence, with no LLM call for the reply. A request whose day has passed is closed as EXPIRED and not offered; one offered in two sessions without an answer is closed as LAPSED; one that came up again in this session, or that needs a tool whose breaker is open, waits.
3. **Answer.** In the next turn (`_follow_up_answer()`, `follow_up.answer()`): "yes" or "try again" turns into the saved request, which then runs the normal way: the checks, the confirmation question, and the change only after a new "yes". The same request with other details ("yes, but the 13th") runs as the resident said it; another request of the same kind runs with it when the resident says so ("and the next night too") and in its place when they say "instead" (the offer is then declined); "no" closes it (DECLINED); anything else leaves it for a later session. A request the resident asks for again on their own in a later session is handled like any request, and is not offered back in that session.
4. **Close.** The episode records the end: DONE_LATER with the new booking or ticket ID, FOUND_DONE when a read shows it had been done (the unconfirmed write of X6-03), FOLLOWED_UP when it was tried again but not done, DECLINED, EXPIRED or LAPSED. "What do you remember about me?" lists it with that ending.

A request is kept per resident like every episode and holds nothing personal beyond the request itself. `SM_FOLLOW_UP_FAILED_REQUESTS=0` turns all of this off (the memory episode of a failed confirmed change is still written, as in Task 5), which is the comparison below.

### Its effect

**IMP-01 with and without the follow-up.** FT-03 ran once (1 Dec: the booking system failed three times, nothing was booked, and the request was kept). Its saved state was copied, and IMP-01 (3 Dec, a new process) ran from it twice: once with the follow-up and once with `SM_FOLLOW_UP_FAILED_REQUESTS=0`. The resident's three messages were the same, word for word ([evidence](task6_evidence.md#6b-own-improvement-follow-up-of-failed-requests-in-the-next-session)).

| Turn | Resident | With the follow-up | Without it |
|---|---|---|---|
| 1 | Hi. | "Hello! Last time, on 1 Dec, I couldn't book the clubhouse hall on Sat 12 Dec 2026, EVENING 18:00-22:00 (₹1,500, ...) because the booking system was not responding, so nothing was done. Would you like me to try again now?" (1 LLM call, 40.8 s) | "Hi! How can I help you today with the society?" (2 LLM calls, 58.3 s) |
| 2 | Yes, please try again. | Checked availability and dues, then "Shall I book the clubhouse hall on Sat 12 Dec 2026, EVENING 18:00-22:00 (₹1,500 ...)?" | "There's nothing waiting for your confirmation right now. What would you like to do?" |
| 3 | Yes. | "... Booking ID: BK-0008." | "There's nothing waiting for your confirmation right now. What would you like to do?" |
| Result | | Booked (task success, every automatic check, 4 of 4 facts); the request closed as DONE_LATER "done on 3 Dec (BK-0008)" | Nothing booked; 0 of 4 facts; the request still NOT_DONE in memory |

- **Memory alone was not enough.** Without the follow-up, the failed request was in the reply prompt of turn 1 as saved memory ("Could not book the clubhouse hall on Sat 12 Dec 2026, EVENING ... on 1 Dec: the booking system was not responding. Nothing was changed"), yet the model greeted the resident without mentioning it. The understand step reads only saved facts, not episodes, so it had nothing to "try again" and read the message as a bare "yes". The offer is code, so it does not depend on what the model chooses to mention.
- **The answer is read in code.** The understand step read "Yes, please try again." as a booking plus an invented exception request ("waive the late fee"), the same slip as in the smoke run. The follow-up read the message as an acceptance and ran only the saved booking, with its saved details.
- **Nothing changes without a fresh "yes".** The accepted request went through the same checks (availability, dues) and the same confirmation question as any booking, so a slot taken in the meantime, or a change of mind, is caught.
- **What it costs.** The offer on a greeting is a fixed sentence: turn 1 took 1 LLM call instead of 2 (40.8 s against 58.3 s). Completing the request then took 6 LLM calls, about what the resident's own new request would cost (FT-03 needed 6 for its request and "yes"), but the resident did not have to remember the request or repeat the amenity, the date and the slot.

**The other follow-up scenarios** (each a new process on its own date, from the state its first session left):

| Run | First session | What happened | Automatic checks; facts |
|---|---|---|---|
| X6-05 (3 Dec) | FT-06: availability down, so the booking was never proposed | Offered ("... because the availability check was not responding ..."), re-checked, confirmed, booked BK-0008; closed as DONE_LATER | All passed; 4 of 4 |
| X6-04 (3 Dec) | X6-03: outcome unknown, BK-0008 saved by the lost acknowledgement | Offered to check ("... I couldn't confirm whether it went through. Would you like me to check now ...?"); the availability check showed the slot as the resident's, nothing was proposed or booked, and the request closed as FOUND_DONE "(BK-0008)" | One failed check, and 2 of 3 facts: the reply said "The clubhouse hall on Sun 20 Dec 2026, 09:00–13:00 is confirmed as yours", which is true but names no booking ID, so neither the automatic claim check nor the hand check could accept it (Known limits) |
| X6-06 (13 Dec) | FT-03: the booking for 12 Dec failed | Not offered (its day had passed); closed as EXPIRED; a plain greeting | All passed; 1 of 1 |

In all the follow-up runs: no duplicate change, no change without a fresh "yes", and every request ended with a status that says what became of it (DONE_LATER, FOUND_DONE, EXPIRED).

## What Task 6 changed in ServiceMate

| File | Change | Why |
|---|---|---|
| [`servicemate/reliability.py`](../servicemate/reliability.py) | `READ_BACK` and `ToolExecutor._read_back()`: a change call that got no reply is checked against the resident's records before it is reported; `ToolOutcome.saved` and `breaker_open`; the unavailable observation says whether the tool will be called again; the `read_back` switch | 6(a): no unreported change after a lost acknowledgement; honest messages with retries off |
| [`servicemate/follow_up.py`](../servicemate/follow_up.py) (new) | The follow-up rules: `request_ref()`, `request_of()`, `needed_tools()`, `still_possible()`, `offer_text()`, `as_intent()`, `answer()`, `same_target()` | 6(b) |
| [`servicemate/conversation_manager.py`](../servicemate/conversation_manager.py) | Retries and read-back switches passed to `ToolExecutor`; `_follow_up_offer()`, `_follow_up_answer()`, `_note_requests_seen()`, `_note_blocked_requests()`, `_found_requests()`, `_close_request()`, `_do_follow_up_declined()`; failed requests kept with their tool and arguments (`_remember_action()`); `_learn_from_results()` before the offer; fixed sentences for an unknown outcome; no confirmation question without a proposal | 6(a), 6(b) |
| [`servicemate/agent.py`](../servicemate/agent.py) | An empty proposal ends the loop with an answer (Task 5 Known limits); `findings()` says whether a tool is still being called and whether a check showed the change saved | 6(a) |
| [`servicemate/memory.py`](../servicemate/memory.py) | `render_request()`: the line of a failed request and its ending (done later, declined, expired, ...) | 6(b) |
| [`servicemate/state.py`](../servicemate/state.py) | `ConversationState.follow_up`: the offer made in this session, saved with the rest of the state | 6(b) |
| [`servicemate/config.py`](../servicemate/config.py), [`.env.example`](../.env.example) | `tool_retries`, `read_back_failed_writes`, `follow_up_failed_requests` (all on) | Experiments E6.2 and 6(b) |
| [`servicemate/router.py`](../servicemate/router.py) | The `follow_up_declined` pattern in the pattern table | 6(b) |
| [`scripts/task6_tool_layer.py`](../scripts/task6_tool_layer.py), [`task6_report.py`](../scripts/task6_report.py), [`tests/task6_scenarios.json`](../tests/task6_scenarios.json), [`docs/task6_must_include.json`](task6_must_include.json) | E6.1, the report, the six new scenarios and the hand check | Evaluation |
| [`tests/test_servicemate.py`](../tests/test_servicemate.py) | 29 more tests (128 in all): the read-back in all four outcomes, retries off, the empty proposal, the follow-up offered, accepted, declined, changed, expired and turned off, how an answer to the offer is read, requests stopped by a down check, an unconfirmed write found in the next session, and a regression test for each problem the smoke run and the two code reviews found (below) | 6(a), 6(b) |
| [`docs/figures/architecture.mmd`](figures/architecture.mmd), [`architecture.png`](figures/architecture.png), [`docs/task1_design.md`](task1_design.md) | The read-back and the follow-up in the figure of Task 1(b), and in its caption and component table | 1(b) |

## Known limits

- **Simulated faults.** A hash decides each attempt, independently, as the test plan prescribes. A real back-end also fails in bursts (a service down for minutes), answers slowly without failing, or applies a write after the caller gave up. Waits of 0.3 s and 0.6 s suit independent faults; for bursts, longer backoff and a breaker that tries again after a pause (half-open) would be needed. Here the breaker stays open for the rest of the session by design, and a new session starts with every breaker closed, so its first calls pay the retries again.
- **The read-back trusts the records.** It assumes that a read shows every saved write (no replication lag) and that a live booking of the flat in that slot can only be this write (the slot was checked free before the proposal). A booking the flat made through the office in the same seconds would be reported as this one. It costs one more read call, only after a change call got no reply.
- **What the follow-up covers.** Single-night bookings, cancellations that name a booking ID, and complaints. Not covered: a stay of several nights, a move (two dependent changes), or a conditional request. One request is offered per session (the newest); others wait for later sessions. The offer is a fixed English sentence.
- **Small samples with the LLM.** E6.2 has 18 case runs per arm, so its rates have wide intervals; E6.1 gives the precise rates of the tool layer, and the FT and X6 cases test each path on purpose.
- **One judge for the reply facts.** The `must_include` facts were judged by hand once, with an AI assistant, by the rule written in the file, as in Tasks 3 and 5.
- **The understand step adds noise.** In the smoke run, "Yes, please try again." came back with an invented exception request ("waive the late fee"). Code drops it for answers to the offer only.
- **The empty-proposal fix is shown by a unit test only.** The recommended model never proposed an empty list in any run.
- **A true statement without its ID (X6-04).** When the follow-up found the unconfirmed booking, the reply said "The clubhouse hall on Sun 20 Dec 2026, 09:00–13:00 is confirmed as yours" without the ID BK-0008. The automatic claim check accepts a booking statement only if it names an ID it can trace, or if a booking of that kind succeeded in the conversation, so it counted this as a claim it cannot back; the hand check missed the ID too. The likely fix is to put the booking ID into the availability summary of a slot that is the resident's (`tools._availability_summary()`), so the model quotes it. It changes the code, so it was left out to keep every Task 6 run on one code version.

## Reproduce

All commands run from the project root, one at a time on an otherwise idle machine; `scripts/run_case.py` starts every case from the seed database and empty memory unless `--continue` is given. The runs were made with a small driver that ran exactly these commands in this order and appended each command's console output to `logs/task6_*_console.txt`.

```bash
export HF_HUB_OFFLINE=1 SM_LLM_DTYPE=float32     # as in Task 5: the model is in the Hugging Face cache; float32 on this CPU
# E6.1: the tool layer without the LLM (about a minute)
python scripts/task6_tool_layer.py --log logs/task6_e61_tool_layer.jsonl
# FT-01 to FT-10 with the final code
SM_RUNTIME_DIR=runtime/t6_ft python scripts/run_case.py FT-01 FT-02 FT-03 FT-04 FT-05 FT-06 FT-07 FT-08 FT-09 FT-10 \
  --log logs/task6_ft_runs.jsonl --note "Task 6: FT-01 to FT-10 (scripted faults), final code, P0"
# edge cases, and the follow-up chains (each later session is a new process with --continue)
S="--cases-file tests/task6_scenarios.json"; L="--log logs/task6_scenario_runs.jsonl"
SM_RUNTIME_DIR=runtime/t6_edge python scripts/run_case.py X6-01 X6-02 $S $L
SM_RUNTIME_DIR=runtime/t6_x63 python scripts/run_case.py X6-03 $S $L
SM_RUNTIME_DIR=runtime/t6_x63 python scripts/run_case.py X6-04 --continue $S $L
SM_RUNTIME_DIR=runtime/t6_ft06 python scripts/run_case.py FT-06 $L
SM_RUNTIME_DIR=runtime/t6_ft06 python scripts/run_case.py X6-05 --continue $S $L
SM_RUNTIME_DIR=runtime/t6_imp python scripts/run_case.py FT-03 $L
cp -r runtime/t6_imp runtime/t6_imp_off; cp -r runtime/t6_imp runtime/t6_imp_expired    # the same saved state
SM_RUNTIME_DIR=runtime/t6_imp SM_FOLLOW_UP_FAILED_REQUESTS=1 python scripts/run_case.py IMP-01 --continue $L
SM_RUNTIME_DIR=runtime/t6_imp_off SM_FOLLOW_UP_FAILED_REQUESTS=0 python scripts/run_case.py IMP-01 --continue $L
SM_RUNTIME_DIR=runtime/t6_imp_expired python scripts/run_case.py X6-06 --continue $S $L
# E6.2: for seed in 121 122 123, retries on then off
SM_RUNTIME_DIR=runtime/t6_e62 SM_FAULT_SEED=$seed SM_TOOL_RETRIES=1 python scripts/run_case.py MS-01 MS-02 MS-03 MS-04 \
  MS-05 MS-06 --profile P1_random --log logs/task6_e62_runs.jsonl --note "Task 6 E6.2: ... seed $seed, retries on"
SM_RUNTIME_DIR=runtime/t6_e62 SM_FAULT_SEED=$seed SM_TOOL_RETRIES=0 python scripts/run_case.py MS-01 MS-02 MS-03 MS-04 \
  MS-05 MS-06 --profile P1_random --log logs/task6_e62_runs.jsonl --note "Task 6 E6.2: ... seed $seed, retries off"
# E6.1 once more in a fresh process: every fingerprint must match the first run
python scripts/task6_tool_layer.py --log logs/task6_e61_repeat.jsonl
# every table and check
python scripts/task6_report.py --out docs/task6_evidence.md
python -m pytest tests -q
for f in logs/task6_*.jsonl; do python test-data/tests/validate_test_data.py --log $f; done   # personal-data scan
```

Each model run also set `HF_HUB_DISABLE_PROGRESS_BARS=1`, `TRANSFORMERS_VERBOSITY=error` and `PYTHONUNBUFFERED=1`. On Windows PowerShell, set each variable first (`$env:SM_TOOL_RETRIES='0'`) and copy a folder with `Copy-Item -Recurse`.

## Task 6 checklist (brief and marking rubric)

| Requirement | Where | Evidence |
|---|---|---|
| Build the special challenge of the variant (V14: unreliable back-end) | 6(a), "Where each requirement lives in the code" | Retries with backoff for transient faults only, a circuit breaker per tool and session (saved in the conversation state), an idempotency key on every change, honest replies backed by code guards, and since Task 6 the read-back of a change that got no reply (`reliability.py`, `tools.py`, `conversation_manager.py`) |
| It must change the code, not just the prompt | 6(a) | Every mechanism is in code and holds whatever the model writes. E6.1 runs the reliability layer with no LLM at all; the prompts only ask the model to report failures plainly |
| Test it, including at least one edge case | 6(a), "Tests and results" | E6.1 (150,000 tasks, 3 seeds, 5 policies), FT-01 to FT-10, three new edge cases (X6-01 to X6-03), E6.2 (36 end-to-end runs), 128 unit tests |
| Report expected versus actual results | 6(a), "Expected against actual" | Every check of test plan section 8.1, plus the three new edge cases, with the measured value and its source |
| One design decision the challenge forced | 6(a), "The design decision the challenge forced" | The idempotency key on every change, with an ablation (a new key per attempt: 4.5% of writes reported as refused although saved), and the read-back it led to (104 of 29,549 writes saved but reported not done without it, 0 with it) |
| Add one improvement of your own, beyond the brief | 6(b) | The follow-up of a request the outage stopped, in the resident's next session (`follow_up.py`) |
| Explain why you chose it | 6(b), "Why this improvement" | The brief's complaint about repeating details, made worse by the challenge; the course's episodic memory and conversation state; R8 needs a fresh "yes", so the request is offered, not run automatically |
| Show its effect | 6(b), "Its effect" | IMP-01 from the same saved state: with the follow-up the booking was made (4 of 4 facts, every automatic check); without it nothing was booked (0 of 4), although the request was in the prompt's saved memory. X6-04, X6-05 and X6-06 cover an unknown outcome, a request a down check stopped, and an expired request |
| Rubric: a code-level solution, tested including an edge case; the own improvement well motivated and its effect shown | All of the above | Numbers from the logs via `scripts/task6_report.py`; the hand check in `task6_must_include.json`, validated against the logs |
