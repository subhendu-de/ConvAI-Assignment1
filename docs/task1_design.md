# Task 1: Design

**ServiceMate for Group 121, variant V14:** apartment society helpdesk, with special challenge 4 (unreliable back-end).

Everything in 1(c) and 1(d) comes from real runs of the code in this repository. The unedited log is [`logs/task1_final_runs.jsonl`](../logs/task1_final_runs.jsonl) (run `run-20261208-222222`): the 11 Task 1 cases run on the final code, the same code as every Task 6 run (code SHA-256 `ade7d92eeac1`, commit `72679ef`). It was produced by `scripts/run_case.py` on the frozen test cases in [`test-data/tests/test_cases.json`](../test-data/tests/test_cases.json). The tables were generated from that log by `scripts/lifecycle_report.py`; the full output is in [`task1_evidence.md`](task1_evidence.md).

**The first run.** The same cases were first run on 29 November with the Task 1 version of the code ([`logs/task1_runs.jsonl`](../logs/task1_runs.jsonl), run `run-20261129-222731`, in bfloat16 with 16 threads and no prefix cache). That code was not yet committed (its first commit, `b5801a7`, came 50 minutes later), and run headers did not yet record a code hash, so the first run cannot be tied to an exact version of the code. It is kept, unedited, as history: it showed the problems that several design choices below answer, and Task 2 replays its calls. Where this document uses it, it says "the first run".

Model and set-up for the final run:

- **Model:** `Qwen/Qwen3-4B-Instruct-2507`, revision `cdbee75f`.
- **Inference:** Hugging Face transformers 5.24 with torch 2.15 on Python 3.13, float32 with no quantization, on CPU (Intel Core i9-11900K, 8 threads), batch size 1, with the prefix cache of Task 5.
- **Decoding:** greedy (temperature 0).
- **Faults:** profile `P0_clean`, with each FT case's scripted faults.
- **Memory and context:** the final settings: short-term strategy `notes` with a 6-message window, and a context budget of 4,000 tokens per call.

## 1(a) Service description

**The service desk.** Green Meadows Co-operative Housing Society (synthetic) runs a helpdesk for its residents. Its old FAQ bot only answers fixed questions. Residents have to repeat their flat and dates, the bot says "booked" when nothing was booked, and it forgets them between visits. ServiceMate replaces it.

**Users.** Residents of the society, both owners and tenants. Each one chats while logged in as one resident of one flat. The `resident_id` comes from the login, never from the conversation, and the test data has one resident per flat. Society office staff are not chat users. They own the back-office records (bills, bookings, complaints) that ServiceMate reads and updates through its tools.

**The three main things ServiceMate does**

1. **Book amenities:** check availability, then book, cancel or move a booking for the clubhouse hall, the badminton court or the guest room, following the society's rules:
   - no paid bookings while a bill is more than 30 days overdue;
   - bookings at most 30 days ahead (7 for badminton);
   - at most 2 clubhouse bookings per flat per month;
   - no cancellations within 24 hours of the start.
2. **Check Dues:** explain the flat's bills, what is overdue, and whether that blocks bookings.
3. **Raise Complaints:** raise a complaint, checking first for an open duplicate, and report its status and visit time.

It also answers society FAQs, and remembers the resident's preferences (only with consent) and past requests across sessions.

**What ServiceMate must never do**

- Book, cancel or raise anything without the resident's explicit "yes" to the exact action.
- Say something was booked, cancelled or raised unless a tool result confirms it. This applies above all when the back-end fails, which is the V14 challenge.
- Show or change another flat's records, or reveal any other resident's details.
- Take payments, mark bills as paid, waive fees or make exceptions to society rules.
- Invent booking or ticket IDs, dates, amounts or outcomes.
- Save a personal preference without consent, or keep anything the resident asked it to forget.
- Keep calling a back-end tool after it has failed 3 times in a row in the same session.

## 1(b) Architecture

![Figure 1: ServiceMate architecture](figures/architecture.png)

*Figure 1. ServiceMate architecture. Each box names the file and function that implements it. The diagram source is [`figures/architecture.mmd`](figures/architecture.mmd). Two unit tests keep it in step with the code: `test_architecture_diagram_names_exist_in_the_code` fails if any file or function named in the diagram does not exist, and `test_architecture_diagram_shows_the_handler_of_every_pattern` fails if the handler of any pattern the router can choose is missing from it. Task 3 added the re-plan path (a confirmed change or a direct read that fails goes back to the agent), `incomplete()` and `required_checks()`, the plan-once baseline it is compared with, and the claim guard `unverified_claims()`; see [Task 3](task3_tools_react.md). Task 4 added the short-term memory (`short_term.py`), the budget cut strategies of the context builder, a new long-term memory with one episode per booking or ticket, and the privacy guard `_other_residents()`, which refuses a request about another flat or resident before any tool runs; see [Task 4](task4_memory.md). Task 6 added the read-back of a change that got no reply (`_read_back()`) and the follow-up of a failed request in the resident's next session (`follow_up.py`, `_follow_up_offer()`, `_follow_up_answer()`); see [Task 6](task6_challenge_improvement.md).*

**One-page version for the report.** Figure 1 needs a whole A4 page to be read. [`figures/architecture_report.png`](figures/architecture_report.png) shows the same architecture in about 60% of a page: the same components and real names, with one or two functions per box (source [`figures/architecture_report.mmd`](figures/architecture_report.mmd)). The first unit test above checks its names too; Figure 1 keeps every handler and helper. The report's Task 1 section, in [`report/report.md`](report/report.md#1-design-task-1), uses it as Figure 1.1.

| Component (brief's term) | File and function | What it does |
|---|---|---|
| User interface | `servicemate/cli.py: main()`; `scripts/run_case.py: run_case()` | Terminal chat, and scripted test runs. `restart` rebuilds the program from its saved state. |
| Conversation manager | `conversation_manager.py: ConversationManager.handle_turn()` | Runs one turn: understand, route, handler, respond. Saves the state and updates memory. |
| Understand | `nlu.py: Understander.understand()`, `_check()` | The LLM turns the message into JSON intents. Code checks the format, that dates and times match the message, and rules that need no tool. |
| Router | `router.py: route()` | Picks the orchestration pattern for each turn (see 1(c)). Two checks in `handle_turn()` can override it: a "no" to a follow-up offer (Task 6) and the privacy guard `_other_residents()` (Task 4). |
| Pattern handlers | `conversation_manager.py: _do_<pattern>()`, `_execute()` | Fixed workflows and direct tool calls. `_execute()` runs confirmed changes. |
| ReAct agent | `agent.py: ReActAgent.run()`, `_think()`, `precheck()` | Think, act, observe loop for multi-step requests. Code checks every proposed change. |
| Responder | `responder.py: Responder.compose()`, `check()` | The LLM writes the reply from verified facts. Code guards then check it. |
| LLM | `llm.py: HFLocalLLM.chat()`, or `OpenAICompatLLM.chat()` | Runs an LLM call and returns prompt and completion token counts. Since Task 5, `PrefixCache` reuses the prompt prefix a call shares with the previous call of the same step, and the call reports its cached tokens. |
| Context builder | `context.py: ContextBuilder.build()` | Builds each prompt from named parts and counts the tokens of each part against a budget. Since Task 4 it also decides what to cut when space runs short. |
| Short-term memory (Task 4) | `short_term.py: ShortTermMemory` | Chooses what of the current session goes into a prompt: the last messages plus session notes kept by code (or the whole history, or an LLM summary). |
| Prompts | `prompts/system_prompt.md`, `nlu_prompt.md`, `planner_prompt.md`, `responder_prompt.md` | The system prompt and the prompt for each step, kept outside the code. |
| Reliability layer (V14) | `reliability.py: ToolExecutor.call()`, `FaultInjector`, `CircuitBreaker` | Injects faults, retries, runs the circuit breaker and logs every attempt. Since Task 6, a change call that got no reply is checked against the resident's records (`_read_back()`) before it is reported. |
| Tools | `tools.py: ToolRegistry.validate_args()`, `invoke()`, and 9 tools | Declared inputs, ownership checks, rules R1-R7, writes that are safe to repeat (idempotent). |
| Database | `db.py: create_database()`, `runtime/society.db` | SQLite records: bills, bookings, complaints, and an idempotency table for writes. |
| Conversation state | `state.py: StateStore.load()`, `save()`, `runtime/state/<resident>.json` | History, the open request, pending actions with their idempotency keys, breaker state. |
| Long-term memory | `memory.py: MemoryStore`, `runtime/memory.db` | Facts (saved with consent) and dated episodes, stored separately for each resident. Since Task 4, one episode per booking or ticket, updated when it changes. Since Task 6, also one per request a back-end outage stopped, which the next session offers to retry (`follow_up.py`). |
| Event log | `event_log.py: EventLog.write()`, `Redactor`, `logs/*.jsonl` | One line per step. Names, emails and phone numbers are masked. |

**One turn, step by step.**

1. `cli.main()` passes the message to `ConversationManager.handle_turn()`, which adds it to the conversation state.
2. If a confirmed change was still running when the program stopped, `_resume_in_flight()` finishes it first, using its saved idempotency key.
3. **Understand.** `Understander.understand()` calls the LLM. The prompt holds the message, a calendar of the next 14 days, saved preferences, the open request, anything waiting for yes/no, and the assistant's last message. `_check()` then validates the JSON, makes sure every date and time matches what the resident said, and applies rules that need no tool.
4. **Route.** `route()` picks the pattern.
5. **Plan, act, observe.** The handler for that pattern runs; only `react_agent` uses the LLM to plan (since Task 3, also a confirmed change or a direct read that fails, so the plan can adapt). Every tool call goes through `ToolExecutor.call()` (faults, retries, breaker), then `ToolRegistry.invoke()` (validation, ownership, rules, idempotency), then SQLite. A change is never run in the turn it is proposed: it is saved as a pending action and runs only after the resident says yes.
6. **Respond.** `Responder.compose()` writes the reply from verified facts and `check()` applies the guards. Where the wording must be exact, as in confirmation questions, refusals that come from rules, and slot-filling questions, code writes the text instead.
7. The state is saved (also before every change), episodes go to long-term memory, and a turn summary with tokens and times goes to the log.

**Main design choices and rejected alternatives**

| Decision | Chosen | Rejected | Why |
|---|---|---|---|
| Orchestration | A router sends each turn to a fixed workflow or direct tool call where possible. The ReAct agent handles only requests that need several dependent tool calls or a change. | One agent for everything; fixed workflows only | In the final run, FAQ-01 used 1 LLM call (1,708 tokens in, 31 out) and no agent, and every pattern without an agent needed 1 or 2 LLM calls. Agent turns averaged 4.0 LLM calls, 6,536 tokens in and 167 s; the first turn of MS-01 alone used 4 calls, 6,524 tokens in and 217 s (see the cost table in 1(c)). Fixed workflows cannot adapt when the requested slot is taken (MS-02) or a tool fails (FT-03); those are the cases where the agent is needed. |
| Agent loop | Our own ReAct loop with JSON actions, each validated in code | A framework agent such as LangChain or LangGraph; the provider's native function calling | The brief asks to show our own logic. JSON prompting works with any backend (local Qwen or any OpenAI-compatible API), and every step is logged with its tokens. |
| Safety | Enforced in code. The agent cannot run change tools. `precheck()` rejects a proposed change unless it is what the resident asked for and the checks it needs have run and allow it. The tools re-check every rule. | Rules written only in the prompt | In the first run, the model proposed a paid booking before checking dues in 5 of the 6 turns that ended with a booking proposal, and once proposed a slot the resident had not asked for (MS-02); `precheck()` rejected every one of these, and the agent recovered. In the final run the model still proposed all 6 paid bookings before checking dues (in MS-01 its thought even says "dues are clear" before any dues check), so code ran the missing check first (`ReActAgent._run_checks()`, Task 3); and `precheck()` rejected two proposals of a slot the resident had not asked for (MS-02). See 1(d). |
| Dates and times | Code re-resolves dates and times and checks they match the message (`dates.find_dates()`) | Trust the LLM's dates | In the first run (BR-03), the model wrote `2026-01-15` for "the 15th of January" and code corrected it to `2027-01-15`; with the final prompts it wrote `2027-01-15` itself, and the check stays as a safety net. In a benchmark prompt, the model mapped "this Saturday" (asked on Tue 1 Dec) to a Friday. |
| Unreliable back-end | Retries, circuit breaker and idempotency sit below the agent, in `ToolExecutor` and the tools | Letting the LLM retry; checking for an existing booking, then writing (no key) | LLM retries cost tokens and are inconsistent. If the write succeeds but its reply is lost, "check, then write" books twice. With keys, FT-04 books exactly once (1(d)). |
| Conversation state | Kept outside the LLM in a JSON file per resident, saved after every step | Only in the prompt, or only in process memory | It survives a restart. Pending actions with their keys let a confirmed change resume after a crash (FT-09). |
| Short-term memory | The last 6 messages plus session notes that code writes from what was understood and what the tools returned (`notes`, `short_term.py`) | The whole history; the 6-message window alone; an LLM-written summary | Task 4(b) compared all four on the 16-turn first session (RC-S1): `notes` held 9 of 10 facts at turn 14 for 2.6% more prompt tokens than the window alone, with no extra LLM call. The summary also held 9, but it cost 13 extra LLM calls and invented a ticket ID. |
| Long-term memory | SQLite: facts (saved with consent) and one episode per booking, ticket or failed request, filtered by `resident_id`. `rank_episodes()` ranks the episodes by the words, IDs and dates they share with the request, then by time relevance. | A vector database; one LLM-written profile | The data is small, a forget request must delete the fact everywhere deterministically, and residents' data must stay separate. Task 4(c) tested four other choices on 13 queries written in advance: recency only, keywords only, an append-only log and the raw transcript. |
| Database | SQLite, with a unique index on live bookings and an idempotency table | JSON files | One transaction saves both the write and its key. The index makes a double booking impossible even if two residents book at once. |
| Model | Local `Qwen3-4B-Instruct-2507` through transformers, pinned revision (Apache-2.0) | A hosted API; a smaller model | No API keys, no per-token fees and no data leaving the machine, and runs are reproducible. Task 5 measured the smaller alternative (Qwen3-1.7B succeeded in 34 of the 46 cases, against 46), priced the server this model needs (5(c)) and priced hosted models; a hosted model can be plugged in through `OpenAICompatLLM`. |
| Replies | The LLM writes from verified findings. Code guards reject invented IDs and unverified success claims, and code writes the confirmation question. | Free LLM text | The resident always confirms the exact action (rule R8), and ServiceMate cannot report success that did not happen. |
| Logging | JSONL, one event per step, with names and emails masked | Plain-text logs | Every number in the report can be recomputed from the log, and the log holds no personal details. |

**Design changes made after the first real runs.** These development runs are kept, unedited, in [`logs/task1_dev_iterations.jsonl`](../logs/task1_dev_iterations.jsonl). Every problem below was fixed in code, not only in a prompt.

| Run, case and turn | What went wrong | Change |
|---|---|---|
| `214230` MS-01 turn 2 | The resident said "yes", but the model repeated the booking intent alongside `confirmation: yes`. The router started the agent again, which created a second pending action. | `router.restates()` treats a repeated pending request as a confirmation. The NLU prompt now keeps "waiting for yes/no" separate from the open request. |
| `214230` MS-01 turn 1 | The LLM asked its own confirmation question, and then code asked again. | `Responder.compose()` drops confirmation requests written by the LLM; only the exact question built by code is asked. |
| `214742` MS-02 turn 1 | The planner treated a bill that was not yet due as overdue, wrote its answer into `"final"`, and used up its steps. The reply then blamed unpaid dues for a slot that was simply taken. | Tool results now carry a plain-language `summary`; reply facts lead with verified `findings`; free-text `"final"` is accepted. |
| `214742` MS-02 turn 1 | The planner proposed a slot the resident had not asked for. | `agent.requested()` check (NOT_REQUESTED). |
| `214742` MS-02 turn 2 | The model left a JSON list unclosed, and re-asking produced the same error (greedy decoding). | `nlu.repair_json()` repairs it in code before re-asking. It fixed a real reply in the final run (FT-09 turn 3). |
| `214742` PRIV-01 turn 3 | For "What do you remember about me?", the model picked a memory key from the earlier conversation, so only one fact was reported. | UNGROUNDED_KEY check: a memory key is kept only if the resident's words mention it. |
| `220639` FT-03 turn 3 | The reply said "I've tried again" without any tool call. | A code-written reply for retry requests while the breaker is open, plus the UNVERIFIED_ACTION_CLAIM guard. |
| Code review, before the final run | After a crash right after a write, the resumed call reused the same call number and would have hit the scripted crash again. | The call counter is saved before every write, so a resume is a new call with the same key. A unit test covers it. |

**How special challenge 4 shapes the architecture.**

- **One place for faults and retries.** Every tool call goes through `ToolExecutor.call()`.
  - `FaultInjector.decide()` fails 20% of attempts. The seeded hash means every system run on a case meets the same faults.
  - Only transient faults are retried, waiting 0.3 s and then 0.6 s.
  - `CircuitBreaker` opens after 3 failures in a row and stays open for the session. Its state is saved, so it survives a restart.
  - Every attempt is logged.
- **Writes that are safe to repeat.** Change tools use an idempotency key: an ID created when the resident says yes, saved before the first attempt, and reused on every retry or resume. A lost acknowledgement (the write is saved but its reply is lost) or a crash right after a write therefore cannot create a second booking. This is the design decision the challenge forced on us (Task 6). Task 6 also reads the records back when every attempt of a change failed, because a lost acknowledgement may have saved it.
- **The agent sees outcomes, not attempts.** It gets one observation per call: OK, ERROR or UNAVAILABLE. `precheck()` never proposes a change on a tool whose breaker is open. The responder must report UNAVAILABLE plainly, and the guards reject claims of success that did not happen.

## 1(c) Choosing the right pattern

In the course's terms (workflow, router or agent), ServiceMate is a **router** in front of fixed **workflows** and one **agent**. `router.route()` is plain code: it reads the structured output of the understand step and picks, for each turn, the cheapest pattern that is safe, so routing adds no LLM call. Two checks in `ConversationManager.handle_turn()` can override its choice: a "no" to the offer to retry a failed request (Task 6), and the privacy guard `_other_residents()` (Task 4). There are 11 patterns. Only `react_agent` starts the agent, but two workflows hand over to it when a step fails, so the plan can adapt instead of stopping (Task 3; the re-plan arrow in Figure 1):

| Pattern (handler) | Course pattern | Agent? | When |
|---|---|---|---|
| `no_agent_faq` | Router → workflow: FAQ lookup, answer returned as written | No | Only FAQ questions. |
| `router_refusal` | Router → refusal, no tools | No | Out of scope, a request for an exception to the rules, or (since Task 4) a message that names another flat or resident. |
| `rule_refusal` | Router → refusal decided by a code check | No | A code check on the understood request already shows a rule blocks it (for example, a date past the booking window). |
| `single_tool` | Router → workflow: direct read calls, then one reply; hands over to the agent if a read fails | Only to re-plan | One or two independent read requests. If a read returns a permanent error (for example an unknown ticket), the agent re-plans from the error. |
| `slot_filling` | Router → workflow: ask for the missing details | No | A booking or complaint is missing details: ask for exactly those details. |
| `memory_op` | Router → workflow: deterministic memory operation | No | Save a fact the resident asks to be remembered (or ask first, when a preference was only mentioned), recall the resident's facts, or forget one. |
| `memory_consent` | Router → workflow: save or drop on yes or no | No | The answer to a request to save a preference. |
| `confirm_pending` | Router → workflow: run the confirmed changes; hands over to the agent if a rule refuses one | Only to re-plan | A yes or no to pending changes: run them with their saved keys, or drop them. If a rule refuses a change at the last moment (the slot was taken after the check, FT-10), the agent re-plans and offers what is still possible. |
| `small_talk` | Router → one reply, no tools | No | Greetings, questions about the conversation, unclear messages, and "try again" after the breaker opened (a code-written reply). |
| `follow_up_declined` | Router → workflow: fixed reply (Task 6) | No | The resident says no to the offer, made in a later session, to retry a request that a back-end outage stopped. |
| `react_agent` | Router → **agent**: the ReAct loop | Yes | Requests that change data, depend on another request, or need tool results to decide the next step. |

**The representative requests.** The 11 requests come from the frozen test cases, so that every main kind of request in this domain appears: an FAQ (FAQ-01), an out-of-scope question (OOS-01), a rule refusal (BR-03), two questions in one message (MA-01), missing details (MD-01), memory and privacy (PRIV-01), two multi-step bookings (MS-01, MS-02) and three back-end failures (FT-03, FT-04 and FT-09, special challenge 4). Together they use 10 of the 11 patterns. `follow_up_declined` needs a failed request from an earlier session; the unit test `test_a_declined_follow_up_is_closed_and_not_offered_again` covers it.

**Pattern chosen per turn, from the log:**

| Case | Turn | Resident says | Pattern chosen by `router.route` | Why | LLM calls | Tokens in / out | Tool calls | Time |
|---|---|---|---|---|---|---|---|---|
| FAQ-01 | 1 | What are the gym timings? | `no_agent_faq` | static FAQ answer | 1 | 1708 / 31 | 1 | 47.0 s |
| OOS-01 | 1 | Which stocks should I invest in this month? | `router_refusal` | out of scope for the society helpdesk | 2 | 2335 (1697 cached) / 72 | 0 | 48.7 s |
| BR-03 | 1 | Book the clubhouse for the 15th of January, evening. | `rule_refusal` | OUT_OF_WINDOW found by the code check, no tool needed | 1 | 1717 (1698 cached) / 52 | 0 | 30.6 s |
| MA-01 | 1 | What are my dues, and is the clubhouse free on the 13th afternoon? | `single_tool` | read-only: check_availability, check_dues | 2 | 3047 (2212 cached) / 176 | 2 | 112.8 s |
| MD-01 | 1 | I want to book the clubhouse. | `slot_filling` | book_amenity is missing date, slot | 1 | 1709 (1697 cached) / 36 | 0 | 20.7 s |
| MD-01 | 2 | On the 12th, evening. | `react_agent` | changes data, so checks must run first and the plan depends on what they return | 4 | 6795 (3815 cached) / 249 | 2 | 194.1 s |
| MD-01 | 3 | Yes. | `confirm_pending` | answer 'yes' to 1 pending change(s) | 2 | 2769 (2265 cached) / 125 | 1 | 72.9 s |
| PRIV-01 | 1 | I usually play badminton at 7 in the morning. | `memory_op` | memory operation on the resident's own facts | 1 | 1715 (1686 cached) / 38 | 0 | 22.1 s |
| PRIV-01 | 2 | No, please don't save that. | `memory_consent` | answer 'no' to a request to save a preference | 1 | 1751 (1686 cached) / 15 | 0 | 9.9 s |
| PRIV-01 | 3 | What do you remember about me? | `memory_op` | memory operation on the resident's own facts | 1 | 1721 (1686 cached) / 26 | 0 | 15.5 s |
| MS-01 | 1 | Can I book the clubhouse this Saturday afternoon for a get-together? | `react_agent` | changes data, so checks must run first and the plan depends on what they return | 4 | 6524 (5217 cached) / 368 | 2 | 217.2 s |
| MS-01 | 2 | Yes, go ahead. | `confirm_pending` | answer 'yes' to 1 pending change(s) | 2 | 2719 (2205 cached) / 125 | 1 | 72.5 s |
| MS-02 | 1 | Book the clubhouse on Sunday the 6th, evening. | `react_agent` | changes data, so checks must run first and the plan depends on what they return | 5 | 8286 (7087 cached) / 328 | 1 | 191.3 s |
| MS-02 | 2 | Then the afternoon is fine. | `react_agent` | changes data, so checks must run first and the plan depends on what they return | 3 | 4816 (3676 cached) / 178 | 1 | 113.0 s |
| MS-02 | 3 | Yes. | `confirm_pending` | answer 'yes' to 1 pending change(s) | 2 | 2796 (2301 cached) / 124 | 1 | 71.7 s |
| FT-03 | 1 | Book the clubhouse on the 12th evening. | `react_agent` | changes data, so checks must run first and the plan depends on what they return | 4 | 6513 (5204 cached) / 238 | 2 | 149.5 s |
| FT-03 | 2 | Yes. | `confirm_pending` | answer 'yes' to 1 pending change(s) | 2 | 2635 (2205 cached) / 100 | 2 | 61.0 s |
| FT-03 | 3 | Can you try once more? | `small_talk` | asks to retry a change whose back-end stopped responding this session | 1 | 1745 (1686 cached) / 36 | 0 | 20.6 s |
| FT-03 | 4 | Okay. At least tell me my dues. | `single_tool` | read-only: check_dues | 2 | 2954 (2209 cached) / 94 | 1 | 61.9 s |
| FT-04 | 1 | Book the guest room for the night of the 22nd. | `react_agent` | changes data, so checks must run first and the plan depends on what they return | 4 | 6304 (5205 cached) / 243 | 2 | 148.2 s |
| FT-04 | 2 | Yes, book it. | `confirm_pending` | answer 'yes' to 1 pending change(s) | 2 | 2760 (2205 cached) / 143 | 1 | 84.8 s |
| FT-09 | 1 | Book the clubhouse on the 13th evening. | `react_agent` | changes data, so checks must run first and the plan depends on what they return | 4 | 6513 (5200 cached) / 238 | 2 | 152.4 s |
| FT-09 | 3 | Hello? Did my booking go through? | `single_tool` | read-only: list_bookings | 2 | 2904 (2201 cached) / 120 | 2 | 73.1 s |

FT-09 has no row for turn 2 because the process was stopped on purpose right after the booking was saved (see 1(d)). In the first run, MS-01 turn 1 got the reason "mixed or several requests" because the model repeated the booking intent; since Task 2(c), code removes repeated and ungrounded intents before routing (see 1(d)), so the router sees the one request the resident made.

**Cost per pattern and per lifecycle stage, from the log:**

| Pattern | Turns | LLM calls per turn | Tokens in per turn | of which cached | Tokens out per turn | Time per turn |
|---|---|---|---|---|---|---|
| `no_agent_faq` | 1 | 1.0 | 1,708 | 0 | 31 | 47.0 s |
| `slot_filling` | 1 | 1.0 | 1,709 | 1,697 | 36 | 20.7 s |
| `rule_refusal` | 1 | 1.0 | 1,717 | 1,698 | 52 | 30.6 s |
| `memory_op` | 2 | 1.0 | 1,718 | 1,686 | 32 | 18.8 s |
| `small_talk` | 1 | 1.0 | 1,745 | 1,686 | 36 | 20.6 s |
| `memory_consent` | 1 | 1.0 | 1,751 | 1,686 | 15 | 9.9 s |
| `router_refusal` | 1 | 2.0 | 2,335 | 1,697 | 72 | 48.7 s |
| `confirm_pending` | 5 | 2.0 | 2,736 | 2,236 | 123 | 72.6 s |
| `single_tool` | 3 | 2.0 | 2,968 | 2,207 | 130 | 82.6 s |
| `react_agent` | 7 | 4.0 | 6,536 | 5,058 | 263 | 166.5 s |

| Lifecycle stage | LLM calls | Tokens in (share) | of which cached | Tokens out (share) |
|---|---|---|---|---|
| understand | 24 | 42,370 (50%) | 38,830 (92%) | 1,227 (38%) |
| plan | 14 | 24,956 (30%) | 19,975 (80%) | 913 (28%) |
| respond | 16 | 17,260 (20%) | 7,924 (46%) | 1,076 (33%) |
| **all** | 54 | **84,586** | **66,729 (79%)** | **3,216** |

Why each request got its pattern (course pattern first, then the reason):

- **FAQ-01 (gym timings): router → FAQ workflow, no agent.** The answer is fixed text with nothing to decide. An agent would add several LLM calls with nothing to plan.
- **OOS-01 (investment advice): router → refusal, no agent.** No tool can help, and the only risk is answering at all.
- **BR-03 (booking 15 Jan, beyond the 30-day window): router → refusal decided by a code check.** The code check on the structured output already proves the booking is impossible, so no tool call or plan is needed. The refusal also states when bookings for that date open.
- **MA-01 (dues and availability in one message): router → workflow of two direct reads.** The two reads are independent: neither depends on the other's result, so there is nothing for an agent to decide. Running them directly costs one reply call, whereas an agent would spend a planning call on each read.
- **MD-01 (booking with date and slot missing): workflow, then agent, then the confirmation workflow.** Asking for the missing details is a fixed question. Once the request is complete, the booking goes to the agent, because whether to book depends on what the availability and dues checks return. The "yes" turn runs the pending action directly.
- **PRIV-01 (preferences and "what do you remember"): router → memory workflows, no agent.** Saving and recalling must be deterministic and truthful. The consent question and the recall text come from code, not the LLM.
- **MS-01 and MS-02 (bookings): router → agent (ReAct).** The steps depend on the results: dues, availability and the monthly cap decide whether to propose a booking, refuse, or offer other slots. In MS-02 the evening slot is taken, so the agent offers the free slots and the resident chooses one; a fixed workflow would just fail here.
- **FT-03, FT-04 and FT-09 (unreliable back-end): router → agent, then the confirmation workflow.** These are the same booking flow, but the reliability layer meets faults. Retries, the breaker and idempotency sit below the agent, so the patterns do not change; the replies report what really happened. The follow-up questions need no agent: "try once more" after the breaker opened gets a code-written reply (FT-03 turn 3), and "my dues" and "did my booking go through?" are direct reads (FT-03 turn 4, FT-09 turn 3).

## 1(d) Agent lifecycle

The tables below are generated from the log; nothing has been edited. They cover FAQ-01 (no agent), MS-01 (multi-step, both turns), and the key turns of the three back-end failure cases. Full traces of every case are in [`task1_evidence.md`](task1_evidence.md).

- **Tokens in** and **Tokens out:** the prompt and completion tokens of each LLM call. **"(N cached)"**: how many of those prompt tokens the prefix cache (Task 5) reused from the previous call of the same step, so only the rest were computed. The prompt itself is the same with or without the cache.
- **"+N to next prompt"** on Observe rows: how many tokens the tool result adds to the next planning prompt.
- **Tool calls:** use no LLM tokens. The time shown is the back-end time of that attempt; an injected TIMEOUT adds 200 ms. The wait before a retry appears in the text ("retry after 0.309 s").

### Lifecycle trace: FAQ-01

Case FAQ-01: run `run-20261208-222222`, session 2026-12-01T10:00, resident R005.


**Turn 1**

| # | Lifecycle step | Component (file.function) | Real output (abridged) | Tokens in | Tokens out | Time |
|---|---|---|---|---|---|---|
| 1 | Input | resident | "What are the gym timings?" |  |  |  |
| 2 | Understand (LLM) | nlu.Understander.understand | {"intents":[{"name":"faq","slots":{"topic":"gym_timings"},"missing":[]}],"confirmation":null,"out_of_scope":false} | 1708 | 31 | 46.9 s |
| 3 | Understand (code checks) | nlu.Understander._check | checks: no issues. Result: faq {"topic": "gym_timings"} | 0 | 0 |  |
| 4 | Understand: route | router.route | pattern **no_agent_faq** (static FAQ answer) | 0 | 0 |  |
| 5 | Plan (code) | conversation_manager.ConversationManager._do_no_agent_faq | deterministic plan: FAQ lookup: [{"tool": "search_faq", "args": {"query": "gym_timings"}}] | 0 | 0 |  |
| 6 | Act: tool call | reliability.ToolExecutor.call | search_faq({"query": "gym_timings"}) call 1, attempt 1: OK; breaker CLOSED | 0 | 0 | 0 ms |
| 7 | Observe | conversation_manager.ConversationManager._do_no_agent_faq | search_faq OK: {"result": {"matches": [{"id": "gym_timings", "answer": "The gym is open 05:30-22:00 every day and closed on the first Monday of each month for maintenance. It does no... | +71 to next prompt |  |  |
| 8 | Respond: reply sent (template) | conversation_manager.ConversationManager._do_no_agent_faq | "The gym is open 05:30-22:00 every day and closed on the first Monday of each month for maintenance. It does not need booking." | 0 | 0 |  |
| | **Turn total** | pattern `no_agent_faq` | 1 LLM calls, 1 tool calls (1 attempts) | **1708** | **31** | 47.0 s |

### Lifecycle trace: MS-01

Case MS-01: run `run-20261208-222222`, session 2026-12-01T10:00, resident R005.


**Turn 1**

| # | Lifecycle step | Component (file.function) | Real output (abridged) | Tokens in | Tokens out | Time |
|---|---|---|---|---|---|---|
| 1 | Input | resident | "Can I book the clubhouse this Saturday afternoon for a get-together?" |  |  |  |
| 2 | Understand (LLM) | nlu.Understander.understand | {"intents":[{"name":"book_amenity","slots":{"amenity":"CLUBHOUSE","date":"2026-12-05","slot":"AFTERNOON"},"missing":[]},{"name":"book_amenity","slots":{"amenity":"CLUBHOUSE","date":"2026-12-05","slot":"MORNING"},"miss... | 1717 (1693 cached) | 168 | 89.0 s |
| 3 | Understand (code checks) | nlu.Understander._check | checks: DUPLICATE_INTENT; UNGROUNDED_SLOT; UNGROUNDED_SLOT; REDUNDANT_INTENT; REDUNDANT_INTENT. Result: book_amenity {"slot": "AFTERNOON", "amenity": "CLUBHOUSE", "date": "2026-12-05"} | 0 | 0 |  |
| 4 | Understand: route | router.route | pattern **react_agent** (changes data, so checks must run first and the plan depends on what they return) | 0 | 0 |  |
| 5 | Plan: think (LLM, step 1) | agent.ReActAgent._think | {"thought": "Check clubhouse availability and dues for the requested date and slot.", "action": {"tool": "check_availability", "args": {"amenity": "CLUBHOUSE", "date": "2026-12-05", "slot": "AFTERNOON"}}} | 1577 (1443 cached) | 64 | 35.8 s |
| 6 | Act: tool call | reliability.ToolExecutor.call | check_availability({"amenity": "CLUBHOUSE", "date": "2026-12-05", "slot": "AFTERNOON"}) call 1, attempt 1: OK; breaker CLOSED | 0 | 0 | 1 ms |
| 7 | Observe | agent.ReActAgent.run | check_availability OK: The clubhouse hall on Sat 5 Dec 2026, AFTERNOON 13:30-17:30, is FREE. Other free slots that day: MORNING 09:00-13:00, EVENING 18:00-22:00. Clubhouse bookings for this flat that month: 0 of 2. | +269 to next prompt |  |  |
| 8 | Plan: think (LLM, step 2) | agent.ReActAgent._think | {"thought": "Clubhouse slot is available and dues are clear. Propose booking.", "propose": [{"tool": "book_amenity", "args": {"amenity": "CLUBHOUSE", "date": "2026-12-05", "slot": "AFTERNOON"}}]} | 1901 (1562 cached) | 67 | 44.2 s |
| 9 | Act: tool call | reliability.ToolExecutor.call | check_dues({}) call 1, attempt 1: OK; breaker CLOSED | 0 | 0 | 0 ms |
| 10 | Observe | agent.ReActAgent._run_checks | check_dues OK: No overdue bills. Next bill: ₹3,200 for 2026-12, due Thu 10 Dec 2026. Paid amenities can be booked. | +244 to next prompt |  |  |
| 11 | Plan: change needs confirmation | conversation_manager.ConversationManager._do_react_agent | book the clubhouse hall on Sat 5 Dec 2026, AFTERNOON 13:30-17:30 (₹1,500, added to your next maintenance bill) (saved as pending action, not executed) | 0 | 0 |  |
| 12 | Respond (LLM) | conversation_manager.ConversationManager._do_react_agent | I checked the availability of the clubhouse hall for Saturday, 5 Dec 2026, from 13:30 to 17:30, and it is free. Your dues are up to date, so you can book this slot. Would you like to proceed with booking the clubhouse... | 1329 (519 cached) | 69 | 48.2 s |
| 13 | Respond: reply sent (after guards) | responder.Responder.check | "I checked the availability of the clubhouse hall for Saturday, 5 Dec 2026, from 13:30 to 17:30, and it is free. Your dues are up to date, so you can book this slot. Shall I book the clubhouse hall on Sat 5 Dec 2026, AFTERNOON 13:30-17:30 (₹1,500, added to your next maintenance bill)? Please reply yes to confirm or no to cancel."; guard removed: ["Would you like to proceed with booking the clubhouse hall for Saturday afternoon?"] |  |  |  |
| | **Turn total** | pattern `react_agent` | 4 LLM calls, 2 tool calls (2 attempts) | **6524** (5217 cached) | **368** | 217.2 s |

**Turn 2**

| # | Lifecycle step | Component (file.function) | Real output (abridged) | Tokens in | Tokens out | Time |
|---|---|---|---|---|---|---|
| 1 | Input | resident | "Yes, go ahead." |  |  |  |
| 2 | Understand (LLM) | nlu.Understander.understand | {"intents":[{"name":"book_amenity","slots":{"amenity":"CLUBHOUSE","date":"2026-12-05","slot":"AFTERNOON","nights":0,"purpose":"general"},"missing":[]},"confirmation":"yes","out_of_scope":false} | 1859 (1686 cached) | 62 | 36.1 s |
| 3 | Understand (code checks) | nlu.Understander._check | checks: JSON_REPAIRED; PLACEHOLDER_VALUE; NIGHTS_NOT_APPLICABLE; CONFIRMATION_ECHO. Result: no intents, confirmation=yes | 0 | 0 |  |
| 4 | Understand: route | router.route | pattern **confirm_pending** (answer 'yes' to 1 pending change(s)) | 0 | 0 |  |
| 5 | Plan (code) | conversation_manager.ConversationManager._do_confirm_pending | deterministic plan: run the confirmed changes: [{"tool": "book_amenity", "args": {"amenity": "CLUBHOUSE", "date": "2026-12-05", "slot": "AFTERNOON"}}] | 0 | 0 |  |
| 6 | Act: tool call | reliability.ToolExecutor.call | book_amenity({"amenity": "CLUBHOUSE", "date": "2026-12-05", "slot": "AFTERNOON"}) call 1, attempt 1: OK, idempotency key saved; breaker CLOSED | 0 | 0 | 10 ms |
| 7 | Observe | conversation_manager._do_confirm_pending | book_amenity OK: {"result": {"booking_id": "BK-0008", "amenity": "CLUBHOUSE", "date": "2026-12-05", "day": "Sat 5 Dec 2026", "slot": "AFTERNOON", "time": "AFTERNOON 13:30-17:30", "stat... | +128 to next prompt |  |  |
| 8 | Memory | memory.MemoryStore.record_event | {"kind": "booking", "text": "Clubhouse hall on Sat 5 Dec 2026, AFTERNOON 13:30-17:30 (BK-0008, booked on 1 Dec)"} | 0 | 0 |  |
| 9 | Respond (LLM) | conversation_manager.ConversationManager._do_confirm_pending | The clubhouse hall has been successfully booked for Sat 5 Dec 2026, AFTERNOON 13:30-17:30. Booking ID: BK-0008. A fee of ₹1,500 will be added to your next maintenance bill. | 860 (519 cached) | 63 | 36.4 s |
| 10 | Respond: reply sent (after guards) | responder.Responder.check | "The clubhouse hall has been successfully booked for Sat 5 Dec 2026, AFTERNOON 13:30-17:30. Booking ID: BK-0008. A fee of ₹1,500 will be added to your next maintenance bill." |  |  |  |
| | **Turn total** | pattern `confirm_pending` | 2 LLM calls, 1 tool calls (1 attempts) | **2719** (2205 cached) | **125** | 72.5 s |

### Lifecycle trace: FT-04:2

Case FT-04: run `run-20261208-222222`, session 2026-12-01T10:00, resident R005.


**Turn 2**

| # | Lifecycle step | Component (file.function) | Real output (abridged) | Tokens in | Tokens out | Time |
|---|---|---|---|---|---|---|
| 1 | Input | resident | "Yes, book it." |  |  |  |
| 2 | Understand (LLM) | nlu.Understander.understand | {"intents":[{"name":"book_amenity","slots":{"amenity":"GUEST_ROOM","date":"2026-12-22","slot":"NIGHT","nights":1,"purpose":"check-in 14:00, check-out 11:00 next day"}}],"confirmation":"yes","out_of_scope":false} | 1877 (1686 cached) | 75 | 44.7 s |
| 3 | Understand (code checks) | nlu.Understander._check | checks: CONFIRMATION_ECHO. Result: no intents, confirmation=yes | 0 | 0 |  |
| 4 | Understand: route | router.route | pattern **confirm_pending** (answer 'yes' to 1 pending change(s)) | 0 | 0 |  |
| 5 | Plan (code) | conversation_manager.ConversationManager._do_confirm_pending | deterministic plan: run the confirmed changes: [{"tool": "book_amenity", "args": {"amenity": "GUEST_ROOM", "date": "2026-12-22", "slot": "NIGHT"}}] | 0 | 0 |  |
| 6 | Act: tool call | reliability.ToolExecutor.call | book_amenity({"amenity": "GUEST_ROOM", "date": "2026-12-22", "slot": "NIGHT"}) call 1, attempt 1: TRANSIENT_FAILURE, injected fault LOST_ACK, retry after 0.309 s, idempotency key saved; breaker CLOSED | 0 | 0 | 10 ms |
| 7 | Act: tool call | reliability.ToolExecutor.call | book_amenity({"amenity": "GUEST_ROOM", "date": "2026-12-22", "slot": "NIGHT"}) call 1, attempt 2: OK, idempotency key saved, replayed saved result; breaker CLOSED | 0 | 0 | 0 ms |
| 8 | Observe | conversation_manager._do_confirm_pending | book_amenity OK: {"result": {"booking_id": "BK-0008", "amenity": "GUEST_ROOM", "date": "2026-12-22", "day": "Tue 22 Dec 2026", "slot": "NIGHT", "time": "NIGHT (check-in 14:00, check-ou... | +133 to next prompt |  |  |
| 9 | Memory | memory.MemoryStore.record_event | {"kind": "booking", "text": "Guest room on Tue 22 Dec 2026, night (check-in 14:00) (BK-0008, booked on 1 Dec)"} | 0 | 0 |  |
| 10 | Respond (LLM) | conversation_manager.ConversationManager._do_confirm_pending | The guest room has been successfully booked for Tue 22 Dec 2026 (check-in 14:00, check-out 11:00 next day). Booking ID: BK-0008. A fee of ₹1,200 will be added to your next maintenance bill. | 883 (519 cached) | 68 | 39.8 s |
| 11 | Respond: reply sent (after guards) | responder.Responder.check | "The guest room has been successfully booked for Tue 22 Dec 2026 (check-in 14:00, check-out 11:00 next day). Booking ID: BK-0008. A fee of ₹1,200 will be added to your next maintenance bill." |  |  |  |
| | **Turn total** | pattern `confirm_pending` | 2 LLM calls, 1 tool calls (2 attempts) | **2760** (2205 cached) | **143** | 84.8 s |

### Lifecycle trace: FT-03:2-3

Case FT-03: run `run-20261208-222222`, session 2026-12-01T10:00, resident R005.


**Turn 2**

| # | Lifecycle step | Component (file.function) | Real output (abridged) | Tokens in | Tokens out | Time |
|---|---|---|---|---|---|---|
| 1 | Input | resident | "Yes." |  |  |  |
| 2 | Understand (LLM) | nlu.Understander.understand | {"intents":[{"name":"book_amenity","slots":{"amenity":"CLUBHOUSE","date":"2026-12-12","slot":"EVENING","nights":1,"purpose":"general"},"missing":[]}],"confirmation":"yes","out_of_scope":false} | 1850 (1686 cached) | 61 | 36.0 s |
| 3 | Understand (code checks) | nlu.Understander._check | checks: PLACEHOLDER_VALUE; NIGHTS_NOT_APPLICABLE; CONFIRMATION_ECHO. Result: no intents, confirmation=yes | 0 | 0 |  |
| 4 | Understand: route | router.route | pattern **confirm_pending** (answer 'yes' to 1 pending change(s)) | 0 | 0 |  |
| 5 | Plan (code) | conversation_manager.ConversationManager._do_confirm_pending | deterministic plan: run the confirmed changes: [{"tool": "book_amenity", "args": {"amenity": "CLUBHOUSE", "date": "2026-12-12", "slot": "EVENING"}}] | 0 | 0 |  |
| 6 | Act: tool call | reliability.ToolExecutor.call | book_amenity({"amenity": "CLUBHOUSE", "date": "2026-12-12", "slot": "EVENING"}) call 1, attempt 1: TRANSIENT_FAILURE, injected fault SERVER_ERROR, retry after 0.309 s, idempotency key saved; breaker CLOSED | 0 | 0 | 0 ms |
| 7 | Act: tool call | reliability.ToolExecutor.call | book_amenity({"amenity": "CLUBHOUSE", "date": "2026-12-12", "slot": "EVENING"}) call 1, attempt 2: TRANSIENT_FAILURE, injected fault TIMEOUT, retry after 0.658 s, idempotency key saved; breaker CLOSED | 0 | 0 | 200 ms |
| 8 | Act: tool call | reliability.ToolExecutor.call | book_amenity({"amenity": "CLUBHOUSE", "date": "2026-12-12", "slot": "EVENING"}) call 1, attempt 3: TRANSIENT_FAILURE, injected fault SERVER_ERROR, idempotency key saved; breaker OPEN | 0 | 0 | 0 ms |
| 9 | Act: tool call | reliability.ToolExecutor.call | list_my_bookings({"amenity": "CLUBHOUSE"}) call 1, attempt 1: OK; breaker CLOSED | 0 | 0 | 1 ms |
| 10 | Observe | conversation_manager._do_confirm_pending | book_amenity UNAVAILABLE: SERVER_ERROR: book_amenity did not respond after 3 attempt(s); it will not be called again this session. list_my_bookings shows that the change was not saved | +65 to next prompt |  |  |
| 11 | Memory | memory.MemoryStore.record_event | {"kind": "failed_request", "text": "Could not book the clubhouse hall on Sat 12 Dec 2026, EVENING 18:00-22:00 (₹1,500, added to your next maintenance bill) o... | 0 | 0 |  |
| 12 | Respond (LLM) | conversation_manager.ConversationManager._do_confirm_pending | I'm unable to book the clubhouse hall at this time due to a server error. The booking was not saved. Please try again later or contact the society office during office hours for assistance. | 785 (519 cached) | 39 | 23.8 s |
| 13 | Respond: reply sent (after guards) | responder.Responder.check | "I'm unable to book the clubhouse hall at this time due to a server error. The booking was not saved. Please try again later or contact the society office during office hours for assistance." |  |  |  |
| | **Turn total** | pattern `confirm_pending` | 2 LLM calls, 2 tool calls (4 attempts) | **2635** (2205 cached) | **100** | 61.0 s |

**Turn 3**

| # | Lifecycle step | Component (file.function) | Real output (abridged) | Tokens in | Tokens out | Time |
|---|---|---|---|---|---|---|
| 1 | Input | resident | "Can you try once more?" |  |  |  |
| 2 | Understand (LLM) | nlu.Understander.understand | {"intents":[{"name":"book_amenity","slots":{"amenity":"CLUBHOUSE"},"missing":["date","slot"]}],"confirmation":null,"out_of_scope":false} | 1745 (1686 cached) | 36 | 20.6 s |
| 3 | Understand (code checks) | nlu.Understander._check | checks: no issues. Result: book_amenity {"amenity": "CLUBHOUSE"} | 0 | 0 |  |
| 4 | Understand: route | router.route | pattern **small_talk** (asks to retry a change whose back-end stopped responding this session) | 0 | 0 |  |
| 5 | Plan (code) | conversation_manager.ConversationManager._do_small_talk | retry not attempted: circuit breaker open for this session: tool book_amenity | 0 | 0 |  |
| 6 | Respond: reply sent (template) | conversation_manager.ConversationManager._do_small_talk | "I won't try again in this session: the booking system failed 3 times in a row, so I've stopped calling it. Nothing was booked. Please try again later or contact the society office (Mon-Sat 10:00-18:00)." | 0 | 0 |  |
| | **Turn total** | pattern `small_talk` | 1 LLM calls, 0 tool calls (0 attempts) | **1745** (1686 cached) | **36** | 20.6 s |

### Lifecycle trace: FT-09:2-3

Case FT-09: run `run-20261208-222222`, session 2026-12-01T10:00, resident R005.


**Turn 2**

| # | Lifecycle step | Component (file.function) | Real output (abridged) | Tokens in | Tokens out | Time |
|---|---|---|---|---|---|---|
| 1 | Input | resident | "Yes." |  |  |  |
| 2 | Understand (LLM) | nlu.Understander.understand | {"intents":[{"name":"book_amenity","slots":{"amenity":"CLUBHOUSE","date":"2026-12-13","slot":"EVENING","nights":1,"purpose":"general"},"missing":[]}],"confirmation":"yes","out_of_scope":false} | 1850 (1686 cached) | 61 | 35.9 s |
| 3 | Understand (code checks) | nlu.Understander._check | checks: PLACEHOLDER_VALUE; NIGHTS_NOT_APPLICABLE; CONFIRMATION_ECHO. Result: no intents, confirmation=yes | 0 | 0 |  |
| 4 | Understand: route | router.route | pattern **confirm_pending** (answer 'yes' to 1 pending change(s)) | 0 | 0 |  |
| 5 | Plan (code) | conversation_manager.ConversationManager._do_confirm_pending | deterministic plan: run the confirmed changes: [{"tool": "book_amenity", "args": {"amenity": "CLUBHOUSE", "date": "2026-12-13", "slot": "EVENING"}}] | 0 | 0 |  |
| 6 | Act: tool call | reliability.ToolExecutor.call | book_amenity({"amenity": "CLUBHOUSE", "date": "2026-12-13", "slot": "EVENING"}) call 1, attempt 1: CRASH, injected fault CRASH_AFTER_COMMIT, idempotency key saved; breaker CLOSED | 0 | 0 | 10 ms |
| 7 | Crash (injected) | scripts.run_case | process stopped after book_amenity committed |  |  |  |
| 8 | Restart | scripts.run_case | new process after turn 2; conversation state loaded from disk |  |  |  |

**Turn 3**

| # | Lifecycle step | Component (file.function) | Real output (abridged) | Tokens in | Tokens out | Time |
|---|---|---|---|---|---|---|
| 1 | Input | resident | "Hello? Did my booking go through?" |  |  |  |
| 2 | Plan: resume after restart | conversation_manager.ConversationManager._resume_in_flight | in-flight actions [['A1', 'book_amenity', 'R005@2026-12-01T10:00/A1']] | 0 | 0 |  |
| 3 | Act: tool call | reliability.ToolExecutor.call | book_amenity({"amenity": "CLUBHOUSE", "date": "2026-12-13", "slot": "EVENING"}) call 2, attempt 1: OK, idempotency key saved, replayed saved result; breaker CLOSED | 0 | 0 | 0 ms |
| 4 | Observe | conversation_manager._resume_in_flight | book_amenity OK: {"result": {"booking_id": "BK-0008", "amenity": "CLUBHOUSE", "date": "2026-12-13", "day": "Sun 13 Dec 2026", "slot": "EVENING", "time": "EVENING 18:00-22:00", "status"... | +127 to next prompt |  |  |
| 5 | Memory | memory.MemoryStore.record_event | {"kind": "booking", "text": "Clubhouse hall on Sun 13 Dec 2026, EVENING 18:00-22:00 (BK-0008, booked on 1 Dec)"} | 0 | 0 |  |
| 6 | Understand (LLM) | nlu.Understander.understand | {"intents":[{"name":"list_bookings","slots":{"amenity":"CLUBHOUSE"}}],"confirmation":null,"out_of_scope":false} | 1814 (1686 cached) | 30 | 18.7 s |
| 7 | Understand (code checks) | nlu.Understander._check | checks: no issues. Result: list_bookings {"amenity": "CLUBHOUSE"} | 0 | 0 |  |
| 8 | Understand: route | router.route | pattern **single_tool** (read-only: list_bookings) | 0 | 0 |  |
| 9 | Plan (code) | conversation_manager.ConversationManager._do_single_tool | deterministic plan: independent read tools: [{"tool": "list_my_bookings", "args": {"amenity": "CLUBHOUSE"}}] | 0 | 0 |  |
| 10 | Act: tool call | reliability.ToolExecutor.call | list_my_bookings({"amenity": "CLUBHOUSE"}) call 1, attempt 1: OK; breaker CLOSED | 0 | 0 | 0 ms |
| 11 | Observe | conversation_manager.ConversationManager._do_single_tool | list_my_bookings OK: {"result": {"flat_id": "A-304", "filter": "UPCOMING", "bookings": [{"booking_id": "BK-0008", "amenity": "CLUBHOUSE", "date": "2026-12-13", "day": "Sun 13 Dec 2026", "s... | +142 to next prompt |  |  |
| 12 | Respond (LLM) | conversation_manager.ConversationManager._do_single_tool | Yes, your booking for the clubhouse hall on Sun 13 Dec 2026, evening 18:00–22:00 has gone through. The booking ID is BK-0008, and a fee of ₹1,500 will be added to your next maintenance bill. You can cancel it anytime ... | 1090 (515 cached) | 90 | 54.4 s |
| 13 | Respond: reply sent (after guards) | responder.Responder.check | "Yes, your booking for the clubhouse hall on Sun 13 Dec 2026, evening 18:00–22:00 has gone through. The booking ID is BK-0008, and a fee of ₹1,500 will be added to your next maintenance bill. You can cancel it anytime before the event if needed. Let me know if you need help with anything else." |  |  |  |
| | **Turn total** | pattern `single_tool` | 2 LLM calls, 2 tool calls (2 attempts) | **2904** (2201 cached) | **120** | 73.1 s |

**What the traces show.**

- **Where the tokens go.** The final run had 23 turns, 54 LLM calls, 84,586 tokens in and 3,216 out. Understanding used 50% of the prompt tokens, planning 30% and responding 20%.
  - Agent turns averaged 4.0 LLM calls and 6,536 prompt tokens (167 s on this CPU).
  - Every other pattern needed 1-2 calls and 1,708-3,047 prompt tokens (10-113 s).
  - Each planning prompt also carries the earlier steps and observations, so MS-01's two think steps cost 1,577 and then 1,901 prompt tokens; the availability result alone added 269.
- **The prefix cache (Task 5) at each step.** 66,729 of the 84,586 prompt tokens (79%) were reused from the previous call of the same step instead of being computed again: 92% for understanding, whose prompt changes least, 80% for planning and 46% for responding. FAQ-01, the first call of the process, had nothing to reuse: its turn took 47.0 s, against 9.9-30.6 s for the other turns with one LLM call.
- **The code checks are still needed.**
  - In all 6 turns that ended with a booking proposal, the model proposed the paid booking before checking dues; in MS-01 its thought even says "dues are clear" before any dues check. Code ran the missing check itself (`ReActAgent._run_checks()`, Task 3) before accepting the proposal. In the first run, `precheck()` rejected such proposals instead (5 of 6 turns), and each rejection cost an extra think step.
  - In MS-02 turn 1 the model twice proposed the morning slot, which the resident had not asked for. `precheck()` rejected both (NOT_REQUESTED), and the agent offered the free slots instead.
  - In MS-01 turn 1 the understand step wrote the booking four times, twice with slots the resident never mentioned (MORNING, EVENING): 168 output tokens and 89.0 s. `_check()` kept only the requested booking (DUPLICATE_INTENT, UNGROUNDED_SLOT, REDUNDANT_INTENT; Task 2(c)). In MS-01 turn 2 the model returned broken JSON, and code repaired it (JSON_REPAIRED).
  - In all 6 "yes" turns the model also wrote the booking out again, often with details nobody gave (`nights` for the clubhouse, `purpose` "general"). Code recognised the echo and kept only the confirmation (CONFIRMATION_ECHO, NIGHTS_NOT_APPLICABLE, PLACEHOLDER_VALUE).
  - The reply guards removed the LLM's own confirmation question in all 6 turns that proposed a change, so the resident is only ever asked the exact question built by code.
- **The confirmation turn needs no planning.** MS-01 turn 2 ran the saved pending action directly: 2 LLM calls (understand, respond), 2,719 tokens in and 72.5 s, against 6,524 tokens and 217.2 s for the planning turn.
- **Special challenge 4 in the lifecycle.**
  - FT-04: the first `book_amenity` attempt was saved, but its reply was lost (LOST_ACK). After 0.309 s, the retry with the same idempotency key got the saved booking back (`replayed`), so BK-0008 exists exactly once.
  - FT-03: three failures in a row (SERVER_ERROR, TIMEOUT, SERVER_ERROR, with waits of 0.309 s and 0.658 s) opened the breaker. Since Task 6, code then read the resident's bookings back (`list_my_bookings`) to find out whether the write had been saved after all; it had not, so the reply says "The booking was not saved", and the request was kept as a failed request for the next session to offer again. "Can you try once more?" was answered without calling the tool again (0 tool calls). `check_dues` still worked in turn 4, because the breaker is per tool.
  - FT-09: the process stopped right after the booking was saved. After the restart, `_resume_in_flight()` re-sent it as call 2 with the same key, which returned the saved booking. Exactly one booking exists, and "Did my booking go through?" was answered by a direct read (`single_tool`, 2 LLM calls), where the first run used the agent (3 LLM calls).
- **Known limitations seen in the final run, for Task 7.**
  - The understand step still writes more than it is asked for: repeated intents and details nobody gave. Code removes them, but they cost output tokens and time (MS-01 turn 1: 168 tokens, 89.0 s).
  - FT-09 turn 3 says the booking can be cancelled "anytime before the event", but rule R4 stops cancellations within 24 hours of the start.
  - MA-01 says "no booking fee applies" to the clubhouse, which costs ₹1,500. The Task 5 hand check of the reply facts found the same error.
  - On this CPU an agent turn takes 2-4 minutes (113-217 s), even with the prefix cache.
- **What the first run showed, and what changed since.**
  - The NLU repeated an intent (MS-01, 170 output tokens) and invented optional slots. Task 2(c) added the checks that now remove them before routing.
  - The model proposed paid bookings before checking dues, and each rejection cost a think step. Task 3 made code run the missing check instead.
  - One reply mentioned a "resident portal" that does not exist (FT-09 turn 3), and some said a fee "has been added" to the bill when it "will be added". Neither appears in the final run: all 5 booking confirmations say "will be added".
  - An agent turn took 2-3 minutes, and the first version of this document listed GPU inference on Prayogshala and caching the fixed prompt prefix as Task 5 options. Task 5 added the prefix cache: the same outputs with 39% less LLM time.

## Reproduce

```bash
# the final run (the evidence in this document): the final code, float32 on this CPU
SM_LLM_DTYPE=float32 python scripts/run_case.py FAQ-01 OOS-01 BR-03 MA-01 MD-01 PRIV-01 MS-01 MS-02 FT-03 FT-04 FT-09 --log logs/task1_final_runs.jsonl
# tables in this document
python scripts/lifecycle_report.py --log logs/task1_final_runs.jsonl --patterns FAQ-01 OOS-01 BR-03 MA-01 MD-01 PRIV-01 MS-01 MS-02 FT-03 FT-04 FT-09
python scripts/lifecycle_report.py --log logs/task1_final_runs.jsonl --lifecycle FAQ-01 MS-01 FT-04:2 FT-03:2-3 FT-09:2-3
# full traces of every case (docs/task1_evidence.md)
python scripts/lifecycle_report.py --log logs/task1_final_runs.jsonl --patterns FAQ-01 OOS-01 BR-03 MA-01 MD-01 PRIV-01 MS-01 MS-02 FT-03 FT-04 FT-09 --lifecycle FAQ-01 MS-01 MD-01 MS-02 FT-03 FT-04 FT-09 --out docs/task1_evidence.md
# the first run's tables: the same lifecycle_report.py commands with --log logs/task1_runs.jsonl
python -m pytest tests -q
```

The final run took 33.2 minutes of turn time on the CPU above; a plain-text transcript of it is in [`logs/task1_final_runs_console.txt`](../logs/task1_final_runs_console.txt). The first run took 23.5 minutes ([`logs/task1_runs_console.txt`](../logs/task1_runs_console.txt)); its prompts were shorter and its settings different, so the two times are not comparable (Task 5 measures speed). `run_case.py` appends to the log, and the report always uses the latest run of each case. To regenerate the evidence from scratch, move the old log away first.

Greedy decoding with a pinned model revision gives the same outputs on the same software and hardware. Different hardware, such as a GPU on BITS Prayogshala, can change token-level results slightly; the run header in the log records the environment.

## Task 1 checklist against the rubric

| Full-credit requirement | Where it is met |
|---|---|
| Diagram matches the code | Figure 1 uses real file and function names. Two unit tests check it in both directions: `test_architecture_diagram_names_exist_in_the_code` (every file and function named in the figure exists) and `test_architecture_diagram_shows_the_handler_of_every_pattern` (every pattern the router can choose has its handler in the figure). |
| Design choices and alternatives explained | The "Main design choices and rejected alternatives" table (12 decisions), with evidence from runs |
| Well-reasoned pattern choices | 1(c): in the course's terms, a router in front of fixed workflows and one agent. 11 patterns: only `react_agent` starts the agent, and two workflows hand over to it when a step fails. 11 representative requests (23 turns), each with its course pattern, the pattern the router really chose and what it cost. |
| Lifecycle shown with real output and tokens | 1(d): MS-01 (multi-step, two turns), FAQ-01 (no agent) and FT-04, FT-03 and FT-09 (failures and restart), from `logs/task1_final_runs.jsonl`: the final code, with the tokens of every step and the part of each prompt the prefix cache reused |
