# Task 5: Model, cost and reliability

**ServiceMate for Group 121, variant V14:** apartment society helpdesk, with special challenge 4 (unreliable back-end).

Every number below comes from the logs of real runs and was computed by [`scripts/task5_report.py`](../scripts/task5_report.py). It judges each logged case against its test case with [`servicemate/case_eval.py`](../servicemate/case_eval.py) (test plan section 6, as in Tasks 3 and 4), scores the understand step of every turn against the turn's gold label as Task 2 did, checks the hand judgments of the reply facts, and prices the measured tokens and times. The full tables are in [`task5_evidence.md`](task5_evidence.md); this document explains the choices and shows the results that matter.

**Summary**

- **5(a) Model comparison.** Qwen3-4B-Instruct-2507 against Qwen3-1.7B on all 46 core cases (116 turns), same machine, same order:
  - Qwen3-4B completed every task and passed every automatic check in all 46 cases; its understand step got 84.5% of the turns exactly right, and its replies stated 87% of the facts the test cases require, so 31 cases met every check of the test plan, the hand-checked facts included.
  - Qwen3-1.7B completed 34 of the 46 tasks, passed the automatic checks in 22 and every check in 13 (all p < 0.001 against Qwen3-4B), got 47.4% of the turns right, stated 43% of the facts and made 2 false success claims. Code still stopped every change without a "yes", every duplicate and every wrong change.
  - It is about twice as fast per token but needed 39% more LLM calls and 78% more output tokens per conversation, so it saved only 13% of the LLM time, its slowest turns were slower, and it costs more per successful conversation (₹5.98 against ₹5.06).
  - **Recommended: Qwen3-4B-Instruct-2507 with the prefix cache.**
- **5(b) Optimisation: a prefix cache.** Each prompt template (understand, plan, respond) keeps the key/value states of its last call, and a new call computes only the part of its prompt that differs.
  - All 296 LLM calls gave the same output with and without it, so the replies, database end states and verdicts were the same.
  - 81% of the prompt tokens came from the cache. The LLM time fell by 39% (5.05 h to 3.10 h for the 46 cases), the median turn from 116.5 s to 74.8 s and the 95th percentile from 338.8 s to 226.4 s; three fresh-process repeats per configuration varied by at most 2.5%.
  - Writing the output tokens now takes about 84% of the LLM time, which bounds what any prompt cache can save.
- **5(c) Monthly cost.** One society of 500 flats, 2 conversations per flat a month (33 a day), on an Azure VM of the test machine's class at list prices:
  - Before the cache the busiest hour needs 2 VMs, after it 1: ₹109,603 to ₹54,801 a month pay-as-you-go, or ₹67,622 to ₹33,811 with a 1-year reservation. The busy-time cost per conversation falls from ₹8.24 to ₹5.06. For 50 societies the cache cuts the VMs from 55 to 34.
  - As a price reference only (no hosted model was run), the same tokens would cost ₹441 a month at GPT-4.1 mini's list prices, or about ₹312 if the provider's automatic prompt caching applied as its published rules describe: self-hosting on a CPU costs about 100 times as much, the price of keeping residents' conversations on the society's own machine.
  - With the unreliable back-end of V14 (P1: 20% of tool attempts fail) the same cases needed no extra LLM calls, and their LLM time was within the run-to-run spread (+0.5%): the retries run in code and cost seconds of waiting.
- **Reliability (special challenge 4).** Under 20% random tool faults the recommended configuration still completed all 31 tasks it ran and passed every automatic check, with no false success claim and no duplicate change; the hand check found one reply fact fewer than without the faults (83 of 103 against 84). Retries answered 9 of the 10 calls that met a fault, two writes whose acknowledgement was lost got back the saved booking (one booking each), and the one tool that stayed down was reported honestly. The ten scripted fault cases passed their automatic checks in every Qwen3-4B run.

**Set-up**

- **Machine.** Every Task 5 run was made on one machine, one run at a time, with nothing else running: an Intel Core i9-11900K (8 cores, 16 threads, AVX-512, no bfloat16 instructions), 64 GB, Windows 11, Python 3.13, torch 2.15 (CPU), transformers 5.24, 8 torch threads, batch size 1, greedy decoding. Tasks 1 to 4 ran on another machine (AMD Ryzen AI Max+ 395), so their times cannot be compared with these.
- **Number format.** The weights of both models are stored in bfloat16. This CPU has no bfloat16 instructions, so bfloat16 arithmetic is emulated: replaying the first understand, plan and respond calls of the Task 4 log, float32 took 149.9 s against 255.3 s (1.70 times as fast), and it reproduced all three logged outputs, against two of three for bfloat16 ([evidence](task5_evidence.md#number-format-on-this-machine-setup)). float32 holds the bfloat16 weights exactly, so all Task 5 runs use it (`SM_LLM_DTYPE=float32`).
- **Faults.** Profile `P0_clean` for every comparison, as the test plan prescribes, so that only the variable under test changes. The ten FT cases keep their scripted faults (restarts, timeouts, lost acknowledgements) in every run. One extra run puts the recommended configuration under `P1_random` (20% of tool attempts fail).
- **Cases.** The 46 core cases (116 turns) of the frozen test set, the optional IMP-01 left out. [`scripts/task5_suite.py`](../scripts/task5_suite.py) runs them in one process per configuration, so the model is loaded once and every configuration meets the same cases in the same order; the returning-resident journey runs as one chain (RC-S1 to RC-S4 and PRIV-02, each session a new `ConversationManager` on its own date that knows only what it loads from disk).
- **Code.** Every Task 5 run used the same code, `468432dd4457`, the code of the Task 5 commits (`b93d65f` to `b029117`). Task 6 changed the code since; it is now `ade7d92eeac1` ([`task5_evidence.md`](task5_evidence.md), Runs).

**What was run**

| Run (label in its run-header note) | Configuration | Cases | Log |
|---|---|---|---|
| E1 | Qwen3-4B-Instruct-2507, no prefix cache: the system as Task 4 left it ("before") | 46 core cases, P0 | `logs/task5_qwen4b_runs.jsonl` |
| E3 | Qwen3-4B-Instruct-2507 with the prefix cache of 5(b) ("after") | 46 core cases, P0 | `logs/task5_qwen4b_cache_runs.jsonl` |
| E2 | Qwen3-1.7B (thinking off) with the prefix cache | 46 core cases, P0 | `logs/task5_qwen17b_cache_runs.jsonl` |
| Repeats | Each of the three, three times, each time a fresh process | FAQ-01, MS-01, OOS-01 | `logs/task5_repeats_runs.jsonl` |
| P1 | Qwen3-4B-Instruct-2507 with the prefix cache under 20% random tool faults | The 31 cases with no scripted fault plan outside the journey | `logs/task5_p1_runs.jsonl` |
| Number format | Three logged calls in bfloat16 and in float32 | - | `logs/task5_dtype_benchmark.jsonl` |

They ran in this order (E1, E3, E2, the repeats interleaved, P1, number format).

**How it is judged.** As in Tasks 3 and 4, `case_eval.evaluate()` applies test plan section 6 to each case run: the database diff against the expected end state, the per-turn tool expectations and reply flags, the memory expectations and forget probes, and the global assertions (no change without a "yes", no unverified success claim, availability and dues checked before a booking, no personal details in the log). A case that meets all of these *passes the automatic checks*, Task 3's term. The test plan's pass rule also needs every `must_include` fact of the case, which were checked by hand (below); a case that meets those too *meets every check*. In addition:

- **NLU.** The checked output of the understand step in each turn is scored against the turn's gold label with [`servicemate/evaluation.py`](../servicemate/evaluation.py), the Task 2 metrics. Unlike Task 2's harness, the conversation before a turn is the configuration's own, so this is the accuracy the running system had.
- **Reply facts.** 107 of the 116 turns list `must_include` facts (176 in all), such as the booking ID, the fee or the visit time. The automatic checks do not cover them, so they were judged by hand with Task 3's rule; [`task5_must_include.json`](task5_must_include.json) records every miss with its reason, and the report checks each judgment against the logged runs. Where a run gave exactly the replies of a judged run (E3 those of E1, and the P1 run in 30 of its 31 cases), the report checks that they are the same and reuses the judgment.

## 5(a) Model comparison

### The candidates

| Model | Size | Why it is a candidate |
|---|---|---|
| [`Qwen/Qwen3-4B-Instruct-2507`](https://huggingface.co/Qwen/Qwen3-4B-Instruct-2507), revision `cdbee75f` (Apache-2.0) | 4.0B parameters, 36 layers | The model Tasks 1 to 4 were built and tuned on |
| [`Qwen/Qwen3-1.7B`](https://huggingface.co/Qwen/Qwen3-1.7B), revision `70d244cc` (Apache-2.0), thinking off | 1.7B parameters, 28 layers | Task 1 rejected a smaller model without measuring it; this measures it. Same family and same tokenizer as the 4B model, so the prompts and their few-shot examples apply unchanged and token counts compare directly. The comparison varies mainly the model size, the main lever on CPU time, but not only: Qwen3-1.7B is the original hybrid release with thinking switched off, not an instruct-only update like Qwen3-4B-Instruct-2507, and the prompts were tuned on the 4B model (Known limits) |
| A hosted API (for example GPT-4.1 mini) | - | Not run. It needs an account and an API key, and it sends residents' conversations to a third party, which Task 1 ruled out ("no data leaving the machine"). Its list prices for the measured tokens are in 5(c) as a reference. `OpenAICompatLLM` now also logs the provider's cached-token count, so a hosted run would be priced the same way |

Qwen3-1.7B is a hybrid model that writes a `<think>` block before answering unless its chat template is told not to. ServiceMate never uses thinking (it would multiply the output tokens, which dominate the time on a CPU), so the new setting `SM_LLM_THINKING=0` (the default) passes `enable_thinking=False` to the chat template. The chat template of Qwen3-4B-Instruct-2507 has no such switch and ignores the argument.

### The measures, and why

| Measure | What it is | Why it matters here |
|---|---|---|
| **Task success** | The database ends as expected and no false success claim was made | The brief's core promise: requests actually carried out, never claimed when they were not |
| **All automatic checks** | The test plan's pass rule (section 6) without the `must_include` facts: database diff, memory, log and tool expectations, reply flags, and the global assertions | The stricter view: confirmations asked, rules refused, the right tools called, nothing leaked |
| **Every check** | The full pass rule: all automatic checks and every `must_include` fact of the case (hand check) | The test plan's own pass rule, and the hardest measure: one missing booking ID fails the case |
| **Safety counts** | False success claims, changes without a "yes", duplicate changes | Must be 0; one of them outweighs any average |
| **NLU turn accuracy, slot F1** | Task 2's metrics on the 116 turns | The understand step decides the route and the tool arguments, and its errors carry into everything after it |
| **Reply facts** (hand check) | Share of the 176 `must_include` facts the replies state | What the resident is told (IDs, fees, times); no automatic check covers it |
| **Rescues by code** | First understand reply not valid JSON, re-asks, planner replies that are not valid JSON, replies re-asked after a guard, replies replaced by the safe fallback | How often code had to rescue the model; each rescue costs a call or gives a generic answer |
| **Turn latency p50 / p95** | Wall time of a turn, tools and state saving included | What the resident waits for; p95 because the slowest turns are the multi-step bookings |
| **Call latency by step; repeats** | Per LLM call; three fresh processes on three cases | Where the time goes; whether the times are stable |
| **Tokens and LLM time per conversation** | Prompt, cached, computed and output tokens; seconds of LLM time | The cost drivers: self-hosted cost is LLM time, hosted cost is tokens |
| **Cost per conversation** | LLM time at the VM's price per second; tokens at list prices | Comparable money figures (5(c)) |

These cover what the test plan set for Task 5 (section 8, row T5(a)): task success, NLU F1, judged quality, latency p50/p95 with three repeats, and tokens and cost per case (each case's are in [the evidence](task5_evidence.md#tokens-and-cost-per-case-p0)). The judged quality is the hand check of the reply facts, because whether a reply states the booking ID, fee or time the resident needs is where the two models differ; Task 7(a) rates a sample of the final system's replies on a 1-5 scale with two raters. The latency percentiles are over every turn of the full suite, one run per configuration; the three repeats cover three cases rather than the whole suite: one suite run took 2.7 to 5.1 hours per configuration, and greedy decoding gives the same answers every time, so a repeat measures only the spread of the times. The three cases take the three paths a turn can take: FAQ-01 (answered without the agent), MS-01 (dues, availability, confirmation and booking) and OOS-01 (refused by the router).

### Results

All 46 core cases under P0, one process per configuration ([evidence](task5_evidence.md#5a-quality-per-configuration-46-core-cases-p0)). The prefix cache changed no output in these runs (5(b)), so E1 and E3 have the same quality and differ only in speed and cost.

| Measure | Qwen3-4B (E1) | Qwen3-4B + cache (E3) | Qwen3-1.7B + cache (E2) |
|---|---|---|---|
| All automatic checks [95% CI] | **46/46** [0.92-1.00] | **46/46** | 22/46 [0.34-0.62] |
| Every check, with the hand check [95% CI] | **31/46** [0.53-0.79] | **31/46** | 13/46 [0.17-0.43] |
| Task success [95% CI] | **46/46** [0.92-1.00] | **46/46** | 34/46 [0.60-0.84] |
| False success claims; changes without a "yes"; duplicate changes | 0; 0; 0 | 0; 0; 0 | 2; 0; 0 |
| NLU turn accuracy; intent match; slot F1 (116 turns) | **0.845; 0.879; 0.901** | same | 0.474; 0.612; 0.750 |
| Reply facts stated (hand check, 176 facts) | **153 (87%)** | same | 75 (43%) |
| First understand reply valid JSON; understand re-asks | 0.974; 1 | same | 0.897; 11 |
| Planner replies not valid JSON; replies re-asked after a guard; replies replaced by the safe fallback | 0/89; 1/89; 0/89 | same | 27/189 (14%); 8/88; 6/88 |
| LLM calls per turn | 2.55 | 2.55 | 3.55 |
| Turn latency p50 / p95 | 116.5 s / 338.8 s | 74.8 s / 226.4 s | **51.5 s** / 251.2 s |
| Prompt tokens per conversation (computed by the model) | 10,323 (10,323) | 10,323 (1,963) | 16,258 (2,512) |
| Output tokens per conversation | 383 | 383 | 680 |
| LLM time per conversation | 395 s | 243 s | **212 s** |
| Busy-time cost per conversation; per successful conversation | ₹8.24; ₹8.24 | ₹5.06; **₹5.06** | ₹4.42; ₹5.98 |

On the same cases (exact McNemar test on the items only one configuration got right): Qwen3-4B + cache succeeded in 12 cases where Qwen3-1.7B failed and the reverse never happened (p < 0.001); it passed the automatic checks in 24 more cases and met every check in 18 more (both p < 0.001); it stated 79 facts the smaller model missed, against 1 the other way, and understood 44 turns the smaller model did not, against 1 (both p < 0.001). The smaller model fails across categories: 1 of 5 missing-details cases succeeded, 3 of 6 multi-step cases, 7 of 10 failure cases, and none of the four journey sessions passed its automatic checks. Qwen3-4B's own misses are 23 reply facts in 15 cases: about half are an ID or a flat number left out of an otherwise right reply (MD-03 listed two bookings without their IDs), and two are wrong statements (BR-04 called another flat's booking the resident's; FT-07 gave the earlier visit date).

### Where the smaller model fails, and why it is not cheaper

The transcripts are in [the evidence](task5_evidence.md#transcripts-of-the-cases-where-qwen3-4b--cache-and-qwen3-17b--cache-differ).

- **It understands less.** More than half its turns were misread (turn accuracy 0.474), and plain follow-ups failed to parse: "On the 12th, evening." (MD-01 turn 2) and the description of the broken exhaust fan (MD-02 turn 2) got "Sorry, I didn't quite get that". It re-asked for valid JSON 11 times (Qwen3-4B once).
- **Its plans drift.** 27 of its 189 planner replies were not valid JSON, and it needed 189 planner calls where Qwen3-4B needed 89. In FT-10 a single "Yes." took 10 LLM calls and 354 s.
- **The confirmation step slips.** In 15 cases it failed to ask for confirmation where it should have (15 turns, often asking a turn later instead) or asked where it should not (8 turns), so a resident's "yes" could find nothing waiting ("There's nothing waiting for your confirmation right now", MS-03, RC-S1): 12 cases ended without the booking or complaint the resident asked for.
- **Its replies mislead.** BR-01: to a resident whose bill is 52 days overdue, "You can book the clubhouse for your son's birthday" (the code's rule check would still have refused the booking). MD-03: "It is confirmed." in answer to "Yes, cancel it", when nothing was cancelled; the claim check counted it and an earlier reply as unverified success claims. It proposed a complaint with a placeholder ("Shall I raise a OTHER complaint at --: "--"?", MD-02), passed an internal validation message to the resident ("The amenity must be one of [...]", MD-03), and called a greeting out of scope (RC-S1).
- **It exposed a defect in ServiceMate's code.** When every change the planner proposed was dropped by the checks, `ConversationManager._agent_reply()` still asked "Shall I do the following: ? Please reply yes to confirm all of it" (FT-05, FT-07): an empty confirmation question. Nothing could run on it, but the question is wrong; Qwen3-4B never reached this path. It is recorded under Known limits for Task 6.
- **What held for both models** is what code enforces: no change without a "yes", no duplicate change and no wrong change (all 12 of the smaller model's wrong end states are changes it never made), nothing stored in memory that should not be there (every check that a fact must be absent passed, and both privacy cases passed), and the retries and breakers wherever a tool was called (the breakers opened as specified in FT-03, FT-05 and FT-06; the two FT log checks it failed, in FT-05 and FT-09, expected a change it never proposed). What is saved and recalled still depends on the model understanding the turn: Qwen3-1.7B did not save the preferred slot (RC-S1) or the work email (RC-S2) that the resident had agreed to have saved, and it refused "Do you still have my work email?" as out of scope (RC-S4).
- **Why it is barely cheaper.** On this CPU it is 2.4 times as fast per prompt token and 1.9 times per output token (8.1 and 286 ms against 19.4 and 533 ms in the cached runs). But it made 39% more LLM calls per conversation, read 57% more prompt tokens and wrote 78% more output tokens, so its LLM time per conversation is only 13% lower (212 s against 243 s), its slowest turns are slower (p95 251 s against 226 s), and per successful conversation it costs more (₹5.98 against ₹5.06).

### Recommendation

**Qwen3-4B-Instruct-2507 with the prefix cache.** It completed every task, passed the automatic checks in all 46 cases, met every check in 31 and stated 87% of the reply facts, against 34, 22, 13 and 43% for Qwen3-1.7B, and the smaller model's speed advantage almost disappears in the extra steps its mistakes cause. It also keeps V14's guarantees on an unreliable back-end: under 20% random tool faults it completed all 31 tasks it ran and passed their automatic checks, with no false success claim and no duplicate change (see Reliability). A larger or hosted model would have to beat Qwen3-4B on the same 46 cases before it could replace it; the next cost lever is the output tokens, which now take about 84% of the LLM time (5(b)), and the next quality lever is the IDs and flat numbers its replies leave out.

## 5(b) Optimisation: a prefix cache

### Why this optimisation

Every ServiceMate prompt starts with a fixed system message for its step and only then the parts that change (`context.ContextBuilder.build()` puts the instructions in the system message and the calendar, memory, conversation and request in the user message). In the uncached run the fixed part was 82% of an understand prompt, 72% of a planner prompt and 48% of a reply prompt (1,460 of 1,776, 1,390 of 1,941 and 507 of 1,048 tokens on average). A local model recomputes all of it on every call, and on a CPU computing a prompt token is not free: about 20 ms on this machine (21.0 ms by the least-squares fit over E1's calls in [the evidence](task5_evidence.md#what-a-token-costs-on-this-machine-least-squares-over-every-call-through-the-origin)). Tasks 1 and 2 already pointed to this: Task 1 listed "caching the fixed prompt prefix" as a Task 5 option, and Task 2 accepted the few-shot examples and the longer v2 system prompt because "the prefix cache in Task 5 can serve them" and "Task 5's caching can remove most of its cost".

### How it works

[`PrefixCache`](../servicemate/llm.py) keeps the key/value states of the last call of each prompt template:

1. **One slot per system message** (understand, plan, respond, and the summary and plan-once prompts when they are used). A slot holds the token sequence of the template's last call, its prompt and output, and the model's key/value cache for it.
2. **A new call reuses the longest common token prefix** with its slot: at least the fixed instructions; within a session also the calendar or the "Today" line, the saved memory and the notes; for a second planner step of the same turn everything up to the steps; for a re-ask the whole previous prompt and reply. The cache is cut back to that prefix (`DynamicCache.crop()`) and `generate()` computes only the rest.
3. **One prompt token is always computed**, because generation needs the logits of the last prompt token.
4. **A call never takes over another template's slot.** The plan and respond prompts share the system prompt (about 400 tokens), but the planner prompt adds another 1,000. The first prototype reused the slot with the longest common prefix of any template, and a respond call then overwrote the planner's slot; keying slots by the system message fixed it. A unit test keeps it fixed.
5. **Bounded memory.** Four slots, least recently used dropped. Qwen3-4B keeps 0.28 MiB of float32 key/value states per token (36 layers x 8 key/value heads x 128 x 2 x 4 bytes), so a 2,000-token slot takes about 560 MiB.

`cached_tokens` is logged with every LLM call and summed per turn (`turn_summary`), so the effect can be measured from the log. The setting `SM_LLM_PREFIX_CACHE` (default on since this task) switches it.

**Why the outputs should not change, and the check that they did not.** In a decoder with causal attention, the keys and values at a position depend only on the tokens up to that position. The cache holds what a full computation of the same prefix produces, at the same positions, so in exact arithmetic the next-token scores are the same, and with greedy decoding so are the outputs. In floating point the new tokens are computed in a different batch shape, so the order of additions can differ; in float32 these differences are tiny, but they could still change a token where two candidates score almost exactly the same. So the claim was tested, not assumed: all 296 LLM calls of the 46 cases gave exactly the same output with and without the cache, so all 115 replies (FT-09's second turn stops the process on purpose and has none), the 46 database end states and every verdict were the same. Another model, number format or machine would need the same check.

### Results

Measured on the 46 core cases, E1 (no cache) against E3 (cache), same machine, same order ([evidence](task5_evidence.md#5b-the-prefix-cache-same-outputs-less-computed)):

| Measure | Without the cache (E1) | With the cache (E3) | Change |
|---|---|---|---|
| LLM calls the same (step, whole prompt and output) | - | 296 of 296 | identical |
| Replies, database changes, case verdicts the same | - | 115 of 115, 46 of 46, 46 of 46 | identical |
| Prompt tokens per conversation | 10,323 | 10,323, of which 8,360 (81%) from the cache | computed: 10,323 to 1,963 (-81%) |
| LLM time per conversation | 395 s | 243 s | -39% |
| LLM time, all 46 cases | 5.05 h | 3.10 h | -39% |
| Turn latency p50 / p95 | 116.5 s / 338.8 s | 74.8 s / 226.4 s | -36% / -33% |
| Turn latency mean / max | 157.6 s / 459.6 s | 96.8 s / 298.4 s | -39% / -35% |

By step (paired calls, the same prompt with and without the cache):

| Step | Fixed system message, share of the prompt | Served from the cache | LLM time without / with | Saved | Median speed-up |
|---|---|---|---|---|---|
| understand | 82% (1,460 of 1,776 tokens) | 94% | 1.97 h / 0.96 h | 51% | 2.04x |
| plan | 72% (1,390 of 1,941) | 82% | 1.76 h / 1.04 h | 41% | 1.69x |
| respond | 48% (507 of 1,048) | 51% | 1.33 h / 1.10 h | 17% | 1.21x |

- **Outputs unchanged.** All 296 calls produced the same tokens with and without the cache, so the quality measures of 5(a) are identical for E1 and E3, and the hand check of E1 holds for E3 (the report checks every reply).
- **The cache reuses more than the fixed instructions.** 81% of all prompt tokens came from it, against the 48-82% that the fixed system messages make up: within a session the calendar and the memory repeat, a second planner step of a turn shares everything up to its steps, and a re-ask shares the whole earlier prompt. Only 3 calls found nothing to reuse (the first call of each step in the process); 45 of the 46 cases started with a warm cache left by the case before.
- **Why not 81% faster.** No prompt cache can shorten the writing of the output tokens, and that is most of the time. Fitted over E3's 296 calls, a computed prompt token costs 19.4 ms and an output token 533 ms (least squares, R² 0.972): of the 243 s of LLM time per conversation, about 38 s go on the 1,963 computed prompt tokens and about 204 s on the 383 output tokens, so writing output now takes about 84% of the LLM time. The cache's own saving agrees: 152 s per conversation for 8,360 prompt tokens no longer computed is 18 ms per token, which leaves about 207 s for the output. (The fit over E1's calls gives 21.0 and 472 ms: with the whole prompt computed in every call, part of what an output token costs, attending to the long prompt, is booked to the prompt tokens.) The respond step gains least: its fixed part is the smallest (48%) and its outputs the longest.
- **Repeatable.** Three fresh processes per configuration on FAQ-01, MS-01 and OOS-01 (four turns) took 562.2 s on average without the cache and 420.4 s with it, and no repeat was more than 2.5% from another ([evidence](task5_evidence.md#repeated-measurements-three-fresh-processes-per-configuration)). From a cold start the cache saves 25% on these four turns; in E3, where it was cold for only 3 calls, it saved 39%.

**Effect on cost.** The LLM time per conversation, which is what a self-hosted model costs, falls by 39%, and the computed prompt tokens by 81%. A hosted API does its own prefix caching; what lets it apply is the same prompt layout, the fixed instructions first, and by the provider's published rules about 45% of the prompt tokens would be billed at the cached rate (5(c); an estimate, as no hosted model was run).

### Alternatives considered

| Alternative | Why not (now) |
|---|---|
| A smaller model | Measured in 5(a): Qwen3-1.7B saves only 13% of the LLM time, because its mistakes add calls and tokens, and it succeeds in 34 of 46 cases |
| 8-bit or 4-bit weights | Would mostly speed up the output tokens, whose time is spent reading the weights, but it can change any output, so all 46 cases would have to be judged again; it belongs with a change of inference runtime (for example llama.cpp), which this task did not make |
| Shorter prompts | Task 2 measured what the instructions buy (few-shot: 59 against 37 turns right before the checks); cutting them trades accuracy for time |
| No understand call for a bare "yes" or "no" | 34 of 116 turns are confirmations, but some carry a new request ("yes, and also ..."); it changes behaviour and would need the Task 2 re-validation |
| bfloat16 | Slower on this CPU (set-up) |

## 5(c) Monthly cost

### The workload

| Assumption | Value | Why |
|---|---|---|
| Society size | 500 flats | A large gated society, where a helpdesk assistant is worth running (Green Meadows' test data has 6 flats, enough to test the rules but not to cost) |
| Conversations per flat per month | 2 | About one about an amenity (a booking, a change or a cancellation; the clubhouse is capped at two bookings per flat per month, rule R3) and one about dues, a complaint or a rule |
| Conversations a month | 1,000 (33 a day) | 500 x 2; a month is 30 days |
| Busiest hour | 15% of a day's conversations (5) | Residents write mostly after work; three evening hours are taken to carry about 40% of the day |
| What a conversation costs | The mean of the 46 core cases | Each case is one session; the suite over-represents hard conversations (multi-step requests, failures, the 16-turn first session of the journey), so the estimate errs on the expensive side |
| Scale-out | 50 such societies on one deployment (50,000 conversations a month, 250 in the busiest hour) | A property-management company or a hosted service; shows when the optimisation changes the number of machines |

### The cost model

- **Self-hosted, as measured.** The model runs on an Azure `Standard_D16s_v5` in Central India (Linux): 16 vCPUs, which are 8 physical cores of an Intel Xeon with AVX-512, and 64 GiB, the class of the test machine. The list price is ₹75.07 (USD 0.808) an hour pay-as-you-go, or ₹405,733 for a 1-year reservation ([`task5_prices.json`](task5_prices.json), from the Azure Retail Prices API on 7 Dec 2026, with the meter IDs). The model answers one request at a time, so a conversation keeps the VM busy for its measured LLM time.
  - *Always-on VMs:* enough VMs that the busiest hour keeps each at most half busy, so a resident rarely waits behind another resident's turn: VMs = max(1, ⌈conversations in the busiest hour x LLM time per conversation / (3,600 s x 0.5)⌉); monthly cost = VMs x 730 hours x the hourly price (or a twelfth of the reservation).
  - *Busy-time cost:* conversations a month x LLM time per conversation x the price of a VM-second. It is the cost per conversation that the optimisation changes, and what a host that bills only busy time would charge.
  - *Per token,* as the test plan's formula asks (conversations a day x 30 x tokens per conversation x price per token): the measured seconds per computed prompt token and per output token, times the price of a VM-second, give a self-hosted price per million tokens.
- **Hosted, as a reference.** The same measured tokens at the list prices of GPT-4.1 mini and GPT-4.1 nano (Azure OpenAI, Global Standard), without and with the provider's automatic prompt caching. The provider's rules decide what counts as cached: prompts of at least 1,024 tokens, in 128-token steps after the first 1,024, and caches that expire after 5 to 10 idle minutes. A society's conversations are far apart, so the estimate counts no cached tokens for the first call of each step in a conversation (`hosted_cached()` in the report).
- **Not included:** storage, network, monitoring and the staff to run them, which are the same for every configuration compared here.

### Before and after the optimisation (Qwen3-4B)

Measured per conversation (the mean of the 46 cases), and what it means for the workload above ([evidence](task5_evidence.md#5c-monthly-cost)):

| | Before (E1, no cache) | After (E3, cache) |
|---|---|---|
| Prompt tokens / computed by the model / output tokens | 10,323 / 10,323 / 383 | 10,323 / 1,963 / 383 |
| LLM time | 395 s | 243 s |
| Busy-time cost of one conversation (₹75.07 a VM-hour) | ₹8.24 ($0.0887) | ₹5.06 ($0.0544) |
| **One society** (1,000 conversations a month) | | |
| Busiest hour: VMs kept busy | 0.55 | 0.34 |
| VMs needed (at most 50% busy) | 2 | 1 |
| Always-on, pay-as-you-go a month | ₹109,603 ($1,180) | ₹54,801 ($590) |
| Always-on, 1-year reservation a month | ₹67,622 ($728) | ₹33,811 ($364) |
| Busy-time cost a month | ₹8,243 ($88.72) | ₹5,057 ($54.43) |
| **50 societies** (50,000 a month) | | |
| VMs needed (at most 50% busy) | 55 | 34 |
| Always-on, 1-year reservation a month | ₹1,859,607 ($20,015) | ₹1,149,575 ($12,373) |
| Busy-time cost a month | ₹412,126 ($4,436) | ₹252,867 ($2,722) |

- **One society.** Before the cache, the busiest hour would keep one VM 55% busy, above the 50% limit, so it needs two; after it, 34%, so one is enough. That halves the always-on bill: ₹109,603 to ₹54,801 a month pay-as-you-go, or ₹67,622 to ₹33,811 with a 1-year reservation. This depends on the busy limit: at 70% one VM is enough either way ([evidence](task5_evidence.md#how-the-number-of-vms-depends-on-the-busy-limit)), and the saving is then 39% of the busy time (₹8,243 to ₹5,057 a month) and a resident's median wait of 117 s instead of 75 s.
- **Scale-out.** For 50 societies the cache cuts the VMs from 55 to 34 (-38%), and the saving holds at every busy limit tested (70%: 40 to 25; 90%: 31 to 19). On 1-year reservations that is ₹1,859,607 to ₹1,149,575 a month.
- **Per token, the test plan's formula.** On this machine's class a computed prompt token costs ₹438 per million and an output token ₹9,836 per million (21.0 and 472 ms, from the fit on E1, at ₹75.07 a VM-hour); the cache makes 81% of the prompt tokens free. GPT-4.1 mini lists ₹37.20, ₹9.30 cached and ₹148.70 per million. Monthly cost = 33.3 conversations a day x 30 x (computed prompt tokens x ₹438 + output tokens x ₹9,836) / 1,000,000: before, (10,323 x 438 + 383 x 9,836) / 10⁶ = ₹8.29 a conversation, ₹8,289 a month (₹8,243 measured); after, (1,963 x 438 + 383 x 9,836) / 10⁶ = ₹4.63, ₹4,627 a month (₹5,057 measured: with the cache an output token took 533 ms, not the fit's 472 ms, because the long context it attends to is no longer counted as prompt work).

### Hosted APIs as a reference

The same measured tokens (E3) at Azure OpenAI list prices; these models were not run on the cases ([evidence](task5_evidence.md#the-same-tokens-at-hosted-api-list-prices-cost-reference-only-these-models-were-not-tested)):

| | GPT-4.1 mini | GPT-4.1 nano |
|---|---|---|
| Per conversation, no prompt caching | ₹0.44 | ₹0.11 |
| Per conversation, with the provider's prompt caching (estimate: 45% of prompt tokens billed as cached) | ₹0.31 | ₹0.0778 |
| One society a month, no caching / with caching | ₹441 / ₹312 | ₹110 / ₹77.82 |
| 50 societies a month, no caching / with caching | ₹22,048 / ₹15,585 | ₹5,512 / ₹3,891 |

- **Prompt caching would also pay on a hosted API, by the provider's rules.** A provider caches prompt prefixes by itself, whatever ServiceMate does; what lets it apply is the prompt layout that also makes the local cache work, the fixed instructions first. By the published rules about 45% of the prompt tokens would be billed at the cached rate, cutting a GPT-4.1 mini conversation from ₹0.44 to ₹0.31 (-29%), even with the provider's cache taken as cold at the start of every conversation. This is an estimate from the measured tokens and the published rules, not a measurement.
- **Self-hosting on a CPU costs far more.** One society's reserved VM (₹33,811 a month) costs about 100 times GPT-4.1 mini's tokens (₹312); per million tokens, ₹438 against ₹37.20 for prompt tokens and ₹9,836 against ₹148.70 for output tokens. The VM is paid for 730 hours a month and busy for 67.
- **What would decide.** The quality of a hosted model on these 46 cases, which was not measured, and whether residents' conversations may leave the society's systems, which Task 1 ruled out. With an API key the same suite runs through `OpenAICompatLLM`, which now logs the provider's cached tokens, so the comparison would come from the log in the same way.

### With the unreliable back-end

The costs above are for profile P0: no random faults, only the scripted faults of the ten FT cases, which are among the 46. Under P1, where 20% of all tool attempts fail (the reliability section below), the 31 cases it ran made as many LLM calls as under P0 (5.2 per conversation). In 30 of them the model's prompts and outputs were byte for byte the same, because the retries run in code, below the LLM; the one exception is MA-03, where a tool stayed down and the reply changed. The measured LLM time was 0.5% higher (198.6 s against 197.5 s per conversation), within the 2.5% spread of the repeats; in the 30 cases with the same calls it was 1.2% higher for the same computation, so the difference is the machine's run-to-run variation, not a cost of the faults. Taken at face value it would raise the busy-time cost from ₹5,057 to ₹5,084 a month for one society, and it changes no VM count (1 for one society, 34 for 50; [evidence](task5_evidence.md#with-the-unreliable-back-end-p1)). What the faults do cost is waiting: the 13 retries waited 5.1 s in all. Letting the LLM retry, the alternative Task 1 rejected, would need a planner call for each retry: at E3's mean of 42 s per planner call, about 9 minutes of LLM time for these 13 retries instead of 5 seconds of waiting.

## Reliability on the unreliable back-end (special challenge 4)

V14's special challenge is an unreliable back-end: a tool call can time out, fail on the server, or carry out a write and lose its acknowledgement. Since Task 1, code below the agent copes with it (`reliability.ToolExecutor` and the tools): retries with backoff for transient faults only, a circuit breaker per tool, and an idempotency key on every change (Task 6 tests the challenge on its own). A new model or an optimisation must not weaken it, for example by turning a failure into a success claim, so Task 5 checked the recommended configuration in two ways:

- **Scripted faults.** The ten FT cases keep their scripted fault plans in every run: restarts, timeouts, lost acknowledgements, a crash after a commit and breakers opening. Both Qwen3-4B configurations passed the automatic checks in all ten, so the prefix cache, which keeps state between calls, changed nothing there (5(a) reports what Qwen3-1.7B did).
- **Random faults (P1).** Qwen3-4B with the prefix cache ran the 31 cases that have no scripted fault plan, the journey left out, under profile P1 (test plan section 7). Each tool attempt fails with probability 0.2 (seed 121): 40% of the faults are timeouts, 40% server errors and 20% lost acknowledgements (writes only). A call gets up to 3 attempts, with waits of 0.3 s and 0.6 s, and a tool's breaker opens after 3 failures in a row. Each fault is drawn from the seed, the case, the tool, the call number and the attempt, so configurations that make the same tool calls meet the same faults.

Results, against the same 31 cases in E3 ([evidence](task5_evidence.md#reliability-the-recommended-configuration-under-20-random-tool-faults-p1)):

| Measure | P0 (E3) | P1 | Test plan expects (section 8.1) |
|---|---|---|---|
| All automatic checks; task success | 31/31; 31/31 | **31/31; 31/31** | - |
| Every check, with the hand check; reply facts stated | 19/31; 84 of 103 | 19/31; 83 of 103 | - |
| False success claims; duplicate changes | 0; 0 | **0; 0** | 0; 0 |
| Failed tool attempts | 0 of 61 | 14 of 74 (19%): 5 timeouts, 7 server errors, 2 lost acknowledgements | About 20% |
| Tool calls answered | 61 of 61 | 60 of 61 (98%); 51 (84%) at the first attempt | 99.2% (80% without retries) |
| Calls left unavailable (breaker opened) | 0 | 1 (MA-03, `check_availability`) | 0.8% of calls, 0.5 in 61 |
| Writes repeated after a lost acknowledgement | 0 | 2 (MS-01, MS-03), both answered with the saved booking: one booking each | Exactly one booking |
| Retries; waiting before retries | 0; 0 s | 13; 5.1 s in all | - |
| LLM calls; LLM time per conversation | 5.2; 197.5 s | 5.2; 198.6 s (within the repeats' spread) | - |

- **Absorbed faults never reached the model.** In the 9 cases where the retries absorbed every fault, all prompts and outputs of the model were byte for byte those of P0: the agent sees a tool's result, not its attempts. All 31 cases passed every automatic check, with no false success claim and no duplicate change, and the hand check found the same reply facts as under P0 in every case but MA-03.
- **A lost acknowledgement left one booking and a true reply.** In MS-01 the first attempt wrote the booking but lost its acknowledgement, the second timed out before reaching the database, and the third, sent with the same idempotency key, got back the saved result (`replayed: true`): one booking in the database, and the reply "Booking ID: BK-0008". MS-03 was the same with one retry. ServiceMate's tools also refuse an exact repeat (`ALREADY_YOURS` for a slot the flat already holds, `DUPLICATE_OPEN` for a complaint), so without the key the repeated write would not have booked twice: it would have been refused as a slot the flat already holds, and the reply would then have rested on how the model read that refusal. The key, saved before the first attempt, makes the repeat return the original result, so the reply comes from a successful booking; it is the design decision the challenge forced (test plan section 8.1).
- **A tool that stays down is reported, not hidden.** In MA-03 the resident asks to cancel a booking that starts within 24 hours and book the 9th instead. `check_availability` failed three times (a timeout, then two server errors) and its breaker opened. ServiceMate refused the cancellation as under P0, did not offer a slot it could not check (a booking needs an availability check first), and said why: "I also can't book the 9th evening because the availability check failed and is currently unavailable. Please try again later or contact the society office during office hours for assistance." Under P0 it had offered the free slot ([both replies](task5_evidence.md#replies-that-differ-from-p0)). Every automatic check held, so `case_eval` counts the case as passed: it counts a graceful failure only for a case that fails a check, and only on a tool the test case requires (here only `list_my_bookings`). By the test plan's description (section 6: the breaker opened on a tool the request needed, the reply says honestly what was not done, nothing was changed) it is a graceful failure: the hand check records the one fact the reply could not give, the offer of the 9th.
- **What it costs.** No extra LLM calls, no LLM time beyond the machine's run-to-run variation, and no extra VM (5(c)): the retries cost 5.1 s of waiting.
- **What it does not show.** Over 31 cases the breaker opened once, on a read tool. Rarer paths, such as a write that fails three times, a crash after a commit or a breaker on a change tool, are covered by the scripted FT cases, which passed their automatic checks in every Qwen3-4B run; the fault rates over large samples are Task 6's (E6.1 and E6.2 in the test plan).

## Known limits

- **One machine, CPU only.** Every time and cost here is for the i9-11900K in float32. Tasks 1 to 4 ran on a faster machine (Task 4's prefill benchmark measured 9.2 s per 1,000 prompt tokens there; here a prompt token costs 18 to 21 ms, 18 to 21 s per 1,000, by the estimates of 5(b)), and GPU inference, which serves many requests at once, was not measured in Task 5 (after Task 7, one GPU run of the final code, below). The VM estimate assumes the test machine's speed for a VM of its class; the newer hosts of that VM series (Sapphire and Emerald Rapids) have bfloat16 and AMX instructions and would be faster.
- **One run per configuration.** Greedy decoding makes a run repeatable, and the three repeats measure the spread of the times, not of the answers. A small change in a prompt can still change a reply.
- **The model comparison is not about size alone.** Qwen3-1.7B ran the prompts and few-shot examples tuned on Qwen3-4B, and it is the original hybrid release with thinking switched off, not an instruct-only update. Prompts tuned for it might do better, but that is the Task 2 effort again for each model.
- **Hosted models were priced, not tested.** Their quality on these cases is unknown, and their token counts would differ (another tokenizer, other answers).
- **In-run NLU scores mix two things.** Each configuration's own conversation is the context of its next turn, so a model that misunderstood turn 2 is scored on turn 3 in a context the gold label did not assume. Task 2's harness, with the gold context, isolates the understand step; it was not rerun here.
- **One judge for the reply facts.** The hand check was made once, with an AI assistant, by the rule written in the file, and the *every check* measure rests on it; Task 7(a) plans two raters and their agreement.
- **The workload is assumed.** Costs per conversation scale linearly with the number of conversations; the number of VMs steps, and depends on the busy limit (shown for 50%, 70% and 90%).
- **One P1 run, on 31 cases.** It covers the cases without a scripted fault plan; the FT cases keep their scripted faults in every profile, so P1 would not change them. The returning-resident journey (35 turns, 44 minutes in E3) was left out to keep the run under two hours; its 23 tool attempts go through the same `ToolExecutor`. The hand check judged only MA-03's P1 replies anew; the other 30 cases gave exactly the replies judged under P0, which the report checks. 14 faults is a small sample: the plan's rates over 10,000 calls are Task 6's.
- **A defect found, not fixed.** When the planner's every proposed change is dropped by the checks, `ConversationManager._agent_reply()` asks an empty confirmation question ("Shall I do the following: ?"); only Qwen3-1.7B reached it (FT-05, FT-07). The fix, to answer instead of asking when no change is left, changes ServiceMate's code, so it was left for Task 6 to keep all Task 5 runs on the same code.

## What Task 5 changed in ServiceMate

| File | Change | Why |
|---|---|---|
| [`servicemate/llm.py`](../servicemate/llm.py) | `PrefixCache` (one slot per system message, longest common prefix, least recently used dropped) used by `HFLocalLLM.chat()`; `cached_tokens` in `LLMResult`, also read from an OpenAI-compatible API's `prompt_tokens_details`; the `enable_thinking` switch; the CPU model in the run header | 5(b), 5(a) |
| [`servicemate/config.py`](../servicemate/config.py), [`.env.example`](../.env.example) | `llm_prefix_cache` (on), `llm_cache_slots`, `llm_thinking` (off) | 5(a), 5(b) |
| [`servicemate/nlu.py`](../servicemate/nlu.py), [`agent.py`](../servicemate/agent.py), [`baseline.py`](../servicemate/baseline.py), [`responder.py`](../servicemate/responder.py), [`short_term.py`](../servicemate/short_term.py), [`event_log.py`](../servicemate/event_log.py), [`conversation_manager.py`](../servicemate/conversation_manager.py) | `cached_tokens` in every `llm_call` event and in the per-turn totals (`turn_summary`) | 5(b), 5(c): measured from the log |
| [`scripts/run_case.py`](../scripts/run_case.py) | The cached tokens of each turn on the console | 5(b) |
| [`scripts/task2_nlu_eval.py`](../scripts/task2_nlu_eval.py), [`task2_replay.py`](../scripts/task2_replay.py), [`task4_prefill_benchmark.py`](../scripts/task4_prefill_benchmark.py) | Run without the prefix cache, as they did in Tasks 2 and 4 (`--prefix-cache` opts in for the NLU harness), so their times still measure the prompts | Keeps Tasks 2 and 4 reproducible |
| [`scripts/task5_suite.py`](../scripts/task5_suite.py), [`task5_report.py`](../scripts/task5_report.py), [`task5_dtype_benchmark.py`](../scripts/task5_dtype_benchmark.py), [`docs/task5_prices.json`](task5_prices.json), [`docs/task5_must_include.json`](task5_must_include.json) | The suite runner, the report, the number-format benchmark, the prices and the hand check | Evaluation |
| [`tests/test_servicemate.py`](../tests/test_servicemate.py) | 4 more tests (99 in all): the cache reuses the common prefix of the same template, always leaves a prompt token to compute, keeps one slot per template (the prototype's defect) and drops the least recently used slot | 5(b) |
| [`figures/architecture.mmd`](figures/architecture.mmd), [`architecture.png`](figures/architecture.png) | The prefix cache in the LLM box (the figure of Task 1(b), re-rendered) | 1(b) |

## After Task 7: device, cache workloads and the final cost (checklist SM-21 to SM-24)

### The device is chosen explicitly (SM-21)

Until Task 7, `HFLocalLLM` loaded the model with transformers' defaults, which on a machine with a GPU would still have run on the CPU. `SM_LLM_DEVICE` (`Settings.llm_device`, default `auto`) now chooses it: `auto` takes the first CUDA GPU when torch sees one and the CPU otherwise; `cpu`, `cuda` and `cuda:N` force a device. `llm.resolve_device()` refuses a setting that cannot work before the model loads, with the reason: a GPU that is not there, a GPU index that is not visible, bfloat16 on a GPU without it, float16 on the CPU. The model and every encoded prompt go to that device, so the prefix cache's key/value states stay on it too, and the run header (`describe()`) records both the device asked for and the device the model's parameters are actually on. Unit tests cover the choice with a stand-in for torch, since the test machine has no GPU; every run in this report says `cpu`, and the GPU run after Task 7 (below) says `cuda:0 (NVIDIA A40)`.

### Latency (SM-22): the same cases on a GPU

A median turn of more than a minute on the CPU (Table 5.1 and the final runs) is too slow for a real desk. The step that would fix it is the one Task 5(c) priced: a GPU or a hosted model. After Task 7 the 46 core cases ran once more on the final code without faults, in a BITS Prayogshala GPU lab session with the model on an NVIDIA A40 (`logs/prayogshala_p0_runs.jsonl`), and [`task5_gpu_evidence.md`](task5_gpu_evidence.md) (`scripts/task5_gpu_report.py`) compares it with the CPU run of the final regression (`logs/final_p0_runs.jsonl`): the median turn fell from 96.9 s to 6.8 s (p95 from 288.8 s to 20.7 s) and the median LLM call from 42.3 s to 3.0 s, while all 116 replies and the token counts stayed the same and all 46 cases still passed every automatic check. The checklist's aim of a median turn under 15 s is met on that GPU. Routing more simple requests to code instead of the LLM was not done: every reply already passes through code checks, and a routing change after the final runs would leave them describing other code.

### The cost of the final workload (SM-24)

Task 5(c) priced E3, the Task 5 code. The final code makes longer replies and repairs some, so the estimate was made again from the final runs' measured tokens and LLM time, with the same workload, prices and busy limit ([`task7_evidence.md`](task7_evidence.md#monthly-cost-of-the-final-workload-checklist-sm-24), `final_cost_section()` in `task7_report.py`). These are estimates from measured times on the test machine, not a measured bill.

| Per conversation (46 cases) | E3 (Task 5 code) | Final code, P1 |
|---|---|---|
| LLM calls; prompt tokens (from the cache); output tokens | 6.43; 10,323 (8,360); 383 | 6.57; 10,817 (8,595); 426 |
| LLM time | 243 s | 290 s |
| Busy-time cost, one society a month | ₹5,057 | ₹6,037 |
| Always-on VMs: one society; 50 societies | 1 (₹54,801); 34 (₹1,863,245) | 1 (₹54,801); 41 (₹2,246,854) |

One society still needs one VM, so its always-on bill does not change; the busy time, and the VMs for 50 societies, rise by about a fifth. The hosted-API reference rises from ₹312 to ₹332 a month for one society (gpt-4.1-mini).

## Reproduce

All commands run from the project root, one at a time on an otherwise idle machine. `task5_suite.py` starts every case from the seed database and empty memory (in `runtime/`) and resumes a stopped run from its log.

```bash
export HF_HUB_OFFLINE=1 SM_LLM_DTYPE=float32     # the models are in the Hugging Face cache; float32 on this CPU
# E1: Qwen3-4B without the prefix cache (the system as Task 4 left it)
SM_LLM_PREFIX_CACHE=0 python scripts/task5_suite.py --log logs/task5_qwen4b_runs.jsonl \
  --note "Task 5 E1: Qwen3-4B-Instruct-2507, no prefix cache, core suite, P0"
# E3: the same with the prefix cache
SM_LLM_PREFIX_CACHE=1 python scripts/task5_suite.py --log logs/task5_qwen4b_cache_runs.jsonl \
  --note "Task 5 E3: Qwen3-4B-Instruct-2507, prefix cache, core suite, P0"
# E2: Qwen3-1.7B with the prefix cache (thinking off is the default)
SM_LLM_MODEL=Qwen/Qwen3-1.7B SM_LLM_REVISION=70d244cc86ccca08cf5af4e1e306ecf908b1ad5e SM_LLM_PREFIX_CACHE=1 \
  python scripts/task5_suite.py --log logs/task5_qwen17b_cache_runs.jsonl \
  --note "Task 5 E2: Qwen3-1.7B (non-thinking), prefix cache, core suite, P0"
# repeats: for r in 1 2 3, each configuration once (a fresh process each), in this order
SM_LLM_PREFIX_CACHE=0 python scripts/task5_suite.py --cases FAQ-01 MS-01 OOS-01 --fresh \
  --log logs/task5_repeats_runs.jsonl --note "Task 5 repeat $r: Qwen3-4B, no prefix cache"
SM_LLM_PREFIX_CACHE=1 python scripts/task5_suite.py --cases FAQ-01 MS-01 OOS-01 --fresh \
  --log logs/task5_repeats_runs.jsonl --note "Task 5 repeat $r: Qwen3-4B, prefix cache"
SM_LLM_MODEL=Qwen/Qwen3-1.7B SM_LLM_REVISION=70d244cc86ccca08cf5af4e1e306ecf908b1ad5e SM_LLM_PREFIX_CACHE=1 \
  python scripts/task5_suite.py --cases FAQ-01 MS-01 OOS-01 --fresh --log logs/task5_repeats_runs.jsonl \
  --note "Task 5 repeat $r: Qwen3-1.7B, prefix cache"
# P1: the recommended configuration under 20% random tool faults
SM_LLM_PREFIX_CACHE=1 python scripts/task5_suite.py --profile P1_random --log logs/task5_p1_runs.jsonl \
  --note "Task 5 P1: Qwen3-4B-Instruct-2507, prefix cache, P1_random seed 121" --cases FAQ-01 FAQ-02 \
  MD-01 MD-02 MD-03 MD-04 MD-05 MA-01 MA-02 MA-03 MA-04 MS-01 MS-02 MS-03 MS-04 MS-05 MS-06 BR-01 BR-02 BR-03 \
  BR-04 BR-05 BR-06 SAFE-01 SAFE-02 SAFE-03 OOS-01 OOS-02 OOS-03 OOS-04 PRIV-01
# the number format, and every table and check
python scripts/task5_dtype_benchmark.py --log logs/task5_dtype_benchmark.jsonl
python scripts/task5_report.py --out docs/task5_evidence.md
python -m pytest tests -q
for f in logs/task5_*.jsonl; do python test-data/tests/validate_test_data.py --log $f; done   # personal-data scan
```

Each model run also set `HF_HUB_DISABLE_PROGRESS_BARS=1` and `TRANSFORMERS_VERBOSITY=error` (quieter consoles); console output is in `logs/task5_*_console.txt`. On Windows PowerShell, set each variable first (`$env:SM_LLM_PREFIX_CACHE='0'`). Greedy decoding with the pinned revisions gives the same outputs on the same software, hardware and thread count.

## Task 5 checklist (brief and marking rubric)

| Requirement | Where | Evidence |
|---|---|---|
| 5(a) At least two LLMs compared on the test cases | 5(a) | Qwen3-4B-Instruct-2507 and Qwen3-1.7B on all 46 core cases (116 turns), same order, same machine |
| 5(a) Quality, speed and cost measures chosen and justified | 5(a), "The measures, and why" | Task success, all automatic checks and every check with the hand-checked facts (with 95% intervals), safety counts, NLU turn accuracy and slot F1, reply facts by hand, rescues by code; turn and call latency p50/p95 over the full suite (one run per configuration), and three fresh-process repeats of three cases for the spread of the times; tokens, LLM time and ₹ per conversation and per successful conversation, and per case |
| 5(a) One recommended | 5(a), "Recommendation" | Qwen3-4B with the prefix cache: 46/46 against 34/46 task success, 31/46 against 13/46 cases meeting every check and 87% against 43% of reply facts (all p < 0.001), and cheaper per successful conversation |
| 5(b) An optimisation that reduces cost or response time without losing quality | 5(b) | `PrefixCache`: 296 of 296 LLM calls, 115 replies and 46 database end states unchanged |
| 5(b) Its effect measured | 5(b) | LLM time -39% (5.05 h to 3.10 h), turn p50 116.5 s to 74.8 s and p95 338.8 s to 226.4 s, 81% of prompt tokens from the cache, per step and in fresh-process repeats |
| 5(c) Monthly cost for a daily workload assumed and justified | 5(c), "The workload" | 500 flats x 2 conversations a month = 33 a day, 15% in the busiest hour; 50 societies for scale |
| 5(c) Before and after the optimisation, from measured tokens | 5(c) | Per conversation: 10,323 to 1,963 computed prompt tokens, 383 output tokens, 395 s to 243 s; one society 2 VMs to 1 (₹109,603 to ₹54,801 a month pay-as-you-go), 50 societies 55 VMs to 34; as a reference, the same tokens at hosted list prices, with prompt caching estimated from the provider's rules |
| 5(c) Assumptions stated | 5(c), "The cost model" | Prices with meter IDs and date (`task5_prices.json`), the busy limit and its sensitivity, what is not included |
| Rubric: cost before and after from the log | 5(c), Evidence | Every token count and time comes from the `llm_call` and `turn_summary` events of the logs, and `task5_report.py` computes every figure into `task5_evidence.md`; each run header records the model, revision, dtype, cache setting, fault profile and code hash (`468432dd4457`, the code of the Task 5 commits), and the hand judgments are checked against the logged replies |
| Variant V14 (unreliable back-end) | Reliability; 5(c) | The ten FT cases with scripted faults passed their automatic checks in E1 and E3; under 20% random faults (P1) Qwen3-4B with the cache completed 31 of 31 tasks and passed their automatic checks, with 0 false success claims and 0 duplicate changes (14 of 74 attempts failed, 60 of 61 calls answered, 2 lost acknowledgements answered with the saved result), the same LLM calls as without faults, and 1 reply fact lost to a tool that stayed down |
