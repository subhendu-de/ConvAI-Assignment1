# Task 4: Conversation state and memory

**ServiceMate for Group 121, variant V14:** apartment society helpdesk, with special challenge 4 (unreliable back-end).

Every number below comes from the logs of real runs and was computed by [`scripts/task4_report.py`](../scripts/task4_report.py). It judges each logged case against its test case with [`servicemate/case_eval.py`](../servicemate/case_eval.py), which since Task 4 also checks the memory a case must leave (`expected_end_state.memory`) and the forget probes. The full tables, memory snapshots and transcripts are in [`task4_evidence.md`](task4_evidence.md); this document explains the design and shows the results that matter.

**Summary**

- **4(a) Conversation state.** Code keeps the state outside the LLM in a JSON file per resident, written after every step. It holds the transcript, the open request, the changes waiting for a "yes" with their idempotency keys, tool results, breakers, a pending consent question and the session notes. Snapshots after every turn show it change, and FT-08 shows a pending change surviving a program restart.
- **4(b) Short-term memory.** Four strategies ran RC-S1 (16 turns), each in its own process:
  - `window` (the last 6 messages) held 2 of the session's 10 facts at turn 14. Asked when the party starts and how many guests were expected, it answered "7:00 PM ... 10 guests", both invented.
  - `full` held everything, for 12.7% more prompt tokens, and its prompts grow with every message.
  - `summary` (an LLM-written running summary) held 9 of 10 facts for 9.1% more tokens and 13 extra LLM calls, but it invented a ticket ID and dropped the real one.
  - `notes`, the chosen strategy (the window plus session notes kept by code), held 9 of 10 facts and answered both probes, for 2.6% more tokens than the window and no extra call. It cannot invent anything, because code writes it from tool results.
- **4(c) Long-term memory.** Facts saved with consent, one value per key, and one episode per booking or ticket, updated in place, in SQLite. Episodes are ranked by shared terms and dates plus time relevance (a booking still to come stays relevant).
  - Four sessions on 1, 8, 15 and 22 Dec, each a new process, plus PRIV-02: all five succeed, and all 10 exact memory checks pass.
  - The changed preference (EVENING to MORNING) replaced the old value and was never used again.
  - The forgotten work email was found by the scan before the forget (in the facts table and in the bytes of `memory.db`) and in none of six stores after it, including a week later in a new process.
  - Retrieval was tested against four alternatives on 13 queries written in advance: the design used ranks the right item first in 12 of 13 (recency only: 6; keywords only: 11). An append-only log ranks as well but returned 9 outdated copies, and a raw transcript returned the forgotten email.
- **4(d) Privacy.** Six rules, enforced in code:
  - Every saved detail followed a "yes" or an explicit request, and a refusal saved nothing (PRIV-01).
  - "What do you remember about me?" is written by code from the store.
  - Another resident's data is refused before any tool runs (PRIV-02, OOS-02), and nothing leaked in BR-04.
  - No name or email of any resident appears in the Task 4 logs or console output.
- **4(e) Token budget.** 4,000 tokens per call, 400 of them for the reply. Reading a prompt costs 9.2 s per 1,000 tokens on this CPU, and the largest prompt of the runs was 3,284 tokens, so no call of the chosen design needed a cut. The instructions take most of every prompt; saved memory and session notes take a median of 9 and 40 to 97 tokens. With the context capped at 250 tokens, the `priority` cut (oldest messages first, notes last) still answered the turn-14 probe correctly. The `in_order` rule of Tasks 1 to 3 cut the memory and notes first and answered with invented details.

Model and set-up (as in the first Task 1 run and Tasks 2 and 3):

- **Model:** `Qwen/Qwen3-4B-Instruct-2507`, revision `cdbee75f`, bfloat16, greedy decoding, on the CPU (AMD Ryzen AI Max+ 395, 16 cores, 48 GB, Windows 11) with Hugging Face transformers 5.24 and torch 2.15.
- **Faults:** profile `P0_clean` (no injected faults), as the test plan prescribes for the 4(b) and 4(e) comparisons, so that only the variable under test changes. FT-08 keeps its scripted restart.
- **Processes:** two runs side by side, 8 torch threads each, so the times of the four short-term strategies can be compared with each other but not with Tasks 1 to 3. The prompt-size benchmark ran alone, with 16 threads, as a single ServiceMate process would.
- **Code:** every Task 4 run used the same code, `92c230106fea`, the code of the Task 4 commit (`4e9e872`). Tasks 5 and 6 changed the code since; it is now `ade7d92eeac1` ([`task4_evidence.md`](task4_evidence.md), Runs).

**What was run**

| Run | Cases | Log |
|---|---|---|
| The journey with the chosen design: one process per session, each on its own date | RC-S1 (1 Dec), RC-S2 (8 Dec), RC-S3 (15 Dec), RC-S4 (22 Dec), PRIV-02 (22 Dec) | `logs/task4_journey_runs.jsonl` |
| The other short-term strategies, one process each | RC-S1 with `window`, `full` and `summary` | `logs/task4_stm_{window,full,summary}_runs.jsonl` |
| The two cut strategies with the context parts capped at 250 tokens | RC-S1 with `priority` and with `in_order` | `logs/task4_budget_{priority,in_order}_runs.jsonl` |
| Privacy and conversation-state cases | PRIV-01, OOS-02, BR-04, MD-01, FT-08 | `logs/task4_privacy_runs.jsonl` |
| What a prompt token costs on this machine | prompts of 500 to 8,000 tokens, 2 calls each | `logs/task4_prefill_benchmark.jsonl` |

The journey's sessions ran as separate processes (`run_case.py RC-S2 --continue` and so on): each later session is a fresh program start on its own date, and it knows only what it loads from `runtime/` (the society database, `memory.db` and the state files). The log records the process ID of every session.

**How it is judged.** For each case, `case_eval.evaluate()` applies test plan section 6 as in Task 3 (database diff, tool and reply checks, global assertions) and adds:

- **Memory.** Every entry of `expected_end_state.memory` is checked against the memory store at the end of the case, which `run_case.py` logs (`case_end.memory`; a sensitive value appears there only as a SHA-256 hash). Facts are checked exactly: present with the right value, or absent (a changed or forgotten fact). Episodes are free text, so they are listed for a person to compare.
- **Forget probes.** For RC-S3 and RC-S4, [`privacy.scan_stores()`](../servicemate/privacy.py) counts the forgotten email address in every store: the two memory tables, the raw bytes of `memory.db` and `society.db` and their journals, the conversation-state files and the log. It ran at the start of the session, after the probe turn and at the end. Only counts are logged.
- **Short-term probes.** RC-S1 turns 14 (the party starts at 18:00, about 40 guests) and 15 (the ticket ID) are checked in the replies.

*Task success* is the test plan's measure: the end state matches and no false success claim was made.

## 4(a) Conversation state

### What the state holds

The state of a session is a [`ConversationState`](../servicemate/state.py) kept by code, outside the LLM. [`StateStore.save()`](../servicemate/state.py) writes it to `runtime/state/<resident>.json` after every step (atomically: a temporary file, then a rename), not only after every turn: also before and after every change, so a crash loses nothing that was confirmed. The LLM never holds state; each prompt gets only the parts that its step needs.

| Field | What it holds | Written by | Why it is needed |
|---|---|---|---|
| `session_id`, `resident_id`, `flat_id`, `session_start` | Who is logged in and since when (`R001@2026-12-01T18:30`) | `ConversationManager.__init__()`, from the login, never from the LLM | Every tool and memory query is filtered by them; a file of another session is not loaded |
| `turn`, `history` | Every message of the session with its turn | `handle_turn()` | The short-term strategies choose from it what a prompt sees (4(b)) |
| `frame` | A request still missing details: intent, slots, missing slots | `_do_slot_filling()` | "On the 12th, evening" completes "I want to book the clubhouse" (MD-01) |
| `pending` | Every change proposed in the session: tool, arguments, the question asked, status (`AWAITING_CONFIRMATION`, `EXECUTING`, `DONE`, `FAILED`, `UNAVAILABLE`, `DECLINED`, `SKIPPED`), its idempotency key and result, what the resident said about it | `_agent_reply()`, `_execute()` | A change runs only after a "yes" to this exact question; the key, saved before the first attempt, lets a change resume after a crash without running twice (FT-08, FT-09) |
| `observations` | The last 12 tool results | `record_observation()` | Earlier results for the planner, and the checks the code requires before a change |
| `breakers`, `tool_calls` | Circuit-breaker state and call counts per tool | `ToolExecutor` | Special challenge 4: a breaker opened before a restart stays open |
| `consent_request` | A preference waiting for the resident's yes | `_do_memory_op()` | Nothing personal is saved without consent (4(d)) |
| `notes`, `focus` | The session notes: one entry per booking or ticket of this session (time, status, ID, purpose, guests, visit), and the booking talked about last | `ShortTermMemory.note_request()`, `note_actions()` | The short-term memory of the chosen strategy (4(b)); long-term memory takes the purpose and guest count of a booking from it |
| `summary`, `summary_upto` | The running summary (summary strategy only) | `ShortTermMemory.after_turn()` | The 4(b) alternative |

**Restart.** A new `ConversationManager` loads the state file if its `session_id` is the current session's. It then finishes any change that was in flight (`_resume_in_flight()`, with the saved key) before it reads the next message. A new session (a later date) does not load the old file; it replaces it at once, so a session's transcript is kept only until the resident's next session. What must last goes to long-term memory (4(c)).

### How it changes across turns

The log holds a snapshot of the whole state at the end of every turn (`state_saved`, with personal details masked); [`task4_evidence.md`](task4_evidence.md) tabulates them for MD-01, FT-08 and RC-S1. MD-01, a booking whose details come over three turns:

| Turn | Resident | Open request (`frame`) | Pending changes | Session notes | Tool calls so far |
|---|---|---|---|---|---|
| 1 | "I want to book the clubhouse." | `book_amenity`, missing date and slot | none | none | none |
| 2 | "On the 12th, evening." | none (completed) | A1 `book_amenity` AWAITING_CONFIRMATION | clubhouse hall on Sat 12 Dec 2026, EVENING 18:00-22:00: asked about | check_availability 1, check_dues 1 |
| 3 | "Yes." | none | A1 DONE, key `R005@2026-12-01T10:00/A1` | ...: booked (BK-0008) | + book_amenity 1 |

FT-08 restarts the program between the confirmation question and the "yes" (a new `ConversationManager` rebuilt from the state file):

| Turn | Resident | Pending changes | What happened |
|---|---|---|---|
| 1 | "Book the clubhouse on the 12th afternoon." | A1 `book_amenity` AWAITING_CONFIRMATION | Checks run; the question asked. Then the program was stopped and started again: the new manager loaded `R005.json` (`session_start`, `restored: true`) with A1 still waiting |
| 2 | "Yes, go ahead." | A1 DONE, key `R005@2026-12-01T10:00/A1` | The "yes" matched the pending change from before the restart; BK-0008 booked once |

In RC-S1 the session notes grow as the session goes on, one line per booking or ticket, and each line is updated when its record changes (from the `state_saved` snapshots):

| After turn | Session notes (`notes_text`) | Pending changes |
|---|---|---|
| 2 | clubhouse hall on Sat 5 Dec 2026, EVENING 18:00-22:00: asked about; purpose: your daughter's 7th birthday party | none |
| 3 | (unchanged) | A1 `book_amenity` AWAITING_CONFIRMATION |
| 4 | clubhouse hall ...: **booked (BK-0008)**; purpose: your daughter's 7th birthday party | A1 DONE, key `R001@2026-12-01T18:30/A1` |
| 8 | clubhouse hall ...: booked (BK-0008); purpose: ...; **about 40 guests** | A1 DONE |
| 10 | + complaint C-0004 (PLUMBING): water leaking under kitchen sink, kitchen; raised, visit by Thu 3 Dec 2026, 18:30 | A1, A2 `raise_complaint` DONE |
| 12 | + badminton court on Wed 2 Dec 2026, 07:00-08:00: booked (BK-0009) | A1, A2, A3 DONE |

The guest count said at turn 8 also went into the booking's episode in long-term memory (`annotate()`), so a later session knows it (4(c)).

### Design choices and the alternatives rejected

| Choice | Rejected | Why |
|---|---|---|
| State in code, one JSON file per resident, written after every step | The chat transcript as the only state; state in process memory only | Pending changes, keys and consent must survive a restart exactly (FT-08); the LLM should not re-derive them from text each turn |
| Written atomically (temporary file and rename), with a short retry on Windows | Writing the file in place | A crash in the middle of a write would leave a broken file |
| A new session replaces the previous session's file | Keeping every transcript | Data minimisation: what lasts is chosen and stored in long-term memory, with consent where it is personal |
| Changes, the open request and consent are separate fields, not text | One free-text "scratchpad" | Code decides from them (route `confirm_pending`, run the saved key, ask for consent) without asking the LLM |

## 4(b) Short-term memory

### Four strategies

[`ShortTermMemory`](../servicemate/short_term.py) decides what the planner and the reply step see of the current session; the whole session stays in `state.history` whatever the strategy (`settings.stm_strategy`):

| Strategy | What a prompt gets | Extra cost |
|---|---|---|
| `window` | the last 6 messages | none |
| `full` | every message of the session | the prompt grows with the session |
| `notes` (chosen) | the last 6 messages, plus the session notes that code keeps in the state: one line per booking or ticket of this session, with its time, status, ID, purpose, guests and visit time | none: the notes come from what was understood and from the tool results, not from the LLM |
| `summary` | the last 6 messages, plus a running summary of the older ones that the LLM rewrites whenever messages leave the window (at most 200 tokens, instructions to keep every ID, day, time, amount and number) | one LLM call per turn once the window is full |

The understand step is the same for all four: it sees only the assistant's last message and the open request, so its prompt does not grow with the session. In every strategy the notes are kept in the state, because long-term memory takes a booking's purpose and guest count from them; only `notes` shows them to the LLM. Turn 14 ("Remind me - what time does the party booking start, and how many guests did I say?") is a question about this session, so it is answered by the reply step from short-term memory; the understand step labelled it a memory recall, and code routes such specific questions to the reply step (`GENERIC_RECALL`).

### Settings: why a window of 6 messages

The window is the last k messages before the current one. k = 6 is three exchanges: the current topic and the two before it. That is enough for the back-references inside a topic in the test cases: "Great, please book it" refers to the answer one message back, "Yes" to the question one message back, "Okay, cancel the one on the 19th then" to the reply before it. The table shows what windows of other sizes would hold when turn 14 starts. It was computed offline on the full-history run's transcript, with the Qwen tokenizer:

| k (messages) | Conversation tokens | Facts of the session held (of 10) |
|---|---|---|
| 2 | 77 | 1 |
| 4 | 140 | 2 |
| **6** | **249** | **2** |
| 8 | 317 | 5 |
| 12 | 475 | 9 |
| 20 | 720 | 10 |
| 26 (the whole session) | 954 | 10 |

A larger window only delays the problem. The session's facts are spread over all 13 earlier turns, so a window holds all of them only when it is nearly the whole session (k = 20, 720 tokens, and growing with every turn). k = 12 holds 9 facts here only because the reply at turn 8 happened to restate the party's day and time. The notes hold 9 of the 10 facts in 137 tokens, and they grow with the number of bookings and tickets, not with the number of messages. So the window stays at 6 and the notes carry what must last.

### Results on RC-S1

Same model, prompts and settings; only `stm_strategy` differs (the `notes` run is the journey's first session):

| Strategy | Prompt tokens, 16 turns | Short-term part per prompt, mean / max | LLM calls | Total time, turn p50 | Turn 14: party start and guests | Turn 15: ticket ID |
|---|---|---|---|---|---|---|
| `window` | 53,986 | 191 / 263 | 34 | 22.4 min, 74 s | **wrong**: "The party booking starts at 7:00 PM, and you mentioned 10 guests." | C-0004 |
| `full` | 60,823 (+12.7%) | 569 / 1,097 | 34 | 26.1 min, 85 s | correct | C-0004 |
| **`notes`** | 55,398 (+2.6%) | 264 / 388 | 34 | 23.4 min, 74 s | correct: "...starts at 18:00 and is for about 40 guests." | C-0004 |
| `summary` | 58,873 (+9.1%) | 253 / 420 | 47 (13 summary updates, 5,439 tokens) | 32.4 min, 117 s | correct | C-0004 |

Percentages are against `window`. The short-term part is the conversation plus the notes or summary in each planner and reply prompt (`parts_tokens` in the log). The full tables, with the prompt tokens of every turn, are in [`task4_evidence.md`](task4_evidence.md).

- **Turn 14 separates the strategies.** The window had none of the party's details, and the model did not say it did not know: it answered with a time and a guest count that were never said. A confident wrong answer is the worst outcome for a helpdesk.
- **Turn 15 does not.** All four give C-0004 because the understand step reads the question as a complaint-status request, so code looks the ticket up with a tool. What the strategies themselves hold is in the next table.
- **Cost.** `full` grows with every message: its reply prompt at turn 14 carried 957 tokens of conversation, against 388 for `notes` (137 of notes and 251 of window). One of its planner calls (turn 11) already reached the budget and lost the two oldest messages. `summary` adds an LLM call to every turn once the window is full, and the summary run took 38% longer than the `notes` run.

### What each strategy forgets

For each fact of the session: the turn it first appears, and the last turn whose short-term memory still holds it continuously (the messages the strategy keeps, plus its notes or summary, when the turn starts):

| Fact | `window` | `full` | `notes` | `summary` |
|---|---|---|---|---|
| Party slot 18:00-22:00 | T2, gone at T8 | kept | kept | kept |
| It is a 7th birthday party | T2, gone at T8 | kept | kept | kept |
| Party booking ID (BK-0008) | T4, gone at T8 | kept | kept | kept |
| Clubhouse holds 60 people | T7, gone at T12 | kept | T7, gone at T12 | kept |
| About 40 guests | T8, gone at T12 | kept | kept | kept |
| Leak under the kitchen sink | T9, gone at T14 | kept | kept | kept |
| Ticket ID (C-0004) | T10, gone at T14 | kept | kept | **T10, gone at T14, replaced by an invented ID** |
| Plumber visit Thu 3 Dec, 18:30 | T10, gone at T14 | kept | kept | kept |
| Badminton Wed 2 Dec, 07:00 | T11, gone at T16 | kept | kept | kept |
| December bill ₹4,100 | kept | kept | kept | kept |
| **Held when turn 14 starts** | **2 of 10** | **10 of 10** | **9 of 10** | **9 of 10** |

- `window` forgets everything older than three exchanges.
- `full` forgets nothing in 16 turns, at the price of carrying everything.
- `notes` forget only what is neither a booking nor a ticket: the clubhouse capacity, an FAQ answer that can be looked up again.
- `summary` keeps most facts in few tokens, but the LLM writes it. When the proposal of turn 9 left the window, the update after turn 12 invented a ticket ID for it. When the reply with the real ID (C-0004, turn 10) was folded in at the next update, the summary kept the invented one:

  | Summary update after turn | The sentence with the ID |
  |---|---|
  | 12 | "ServiceMate will raise complaint ID PL-0012." |
  | 13 | "Water leaking under kitchen sink (PLUMBING) complaint raised (ID PL-0012)." |
  | 14 to 16 | "Water leaking under kitchen sink (PLUMBING) complaint (ID PL-0012) confirmed." |

  A summary is also prompt context, which ServiceMate's reply guard treats as known. An invented ID in the `BK-`/`C-` format would therefore have passed the guard that blocks invented IDs.

### Which one ServiceMate uses, and why

**`notes`.** It held 9 of the 10 facts at turn 14 and answered both probes, for 2.6% more prompt tokens than the bare window and no extra LLM call. It is written by code from what was understood and what the tools returned, so unlike the summary it cannot invent an ID or a time. Unlike the full history, it does not grow with every message. Its limit is that it keeps bookings and tickets, not every fact said in passing: the clubhouse capacity stays only as long as the window does. Such facts are either in the society records, which can be looked up again, or personal, and then saved to long-term memory with consent.

## 4(c) Long-term memory

### What is stored, and what is not

[`MemoryStore`](../servicemate/memory.py) keeps two kinds of item per resident in `runtime/memory.db`:

- **Facts:** preferences and contact details the resident agreed to save (`preferred_slot`, `preferred_badminton_time`, `alt_contact_email`). There is one current value per key. A new value replaces the old one in place; only the date the fact was first saved and the date it last changed are kept, never the old value, so a changed fact cannot come back.
- **Episodes:** the resident's important past events, one per real-world record: a booking or a complaint ticket (`ref`, unique per resident). When the record changes (booked to cancelled, raised to resolved), its episode is updated in place, so memory never holds two versions of one booking. An episode keeps what the resident said about it (purpose, guests) and the two dates that matter: when it last changed (`happened_on`) and the day it is for (`event_date`). A change that could not run because a service was down has no record, so it is kept as its own episode (`failed_request`), and a later session can follow it up.

Episodes are written by code from tool results, never by the LLM: `_remember_action()` after a confirmed change succeeds; `annotate()` when the resident adds a detail later in the session ("we'll be about 40 guests"); `_learn_from_results()` when a read shows that a remembered record changed (C-0004 resolved on 3 Dec, seen in RC-S2's status check).

Not stored: transcripts; other residents' data; anything the society records hold and that must be read fresh (dues, availability, a complaint's current status: memory says a complaint was raised, the tool says whether it is fixed); and personal details the resident did not agree to save.

### How it is stored

```
facts    (resident_id, key) primary key, value, saved_on, updated_on
episodes episode_id, resident_id, ref (unique per resident), kind, status, happened_on, event_date,
         text (the line a prompt shows), data_json (the fields the text is built from)
```

SQLite, with `PRAGMA secure_delete = ON`, so a deleted or overwritten value is zeroed in the file instead of lingering in a free page. Every row carries `resident_id` and every query filters on it. No memory framework or vector database is used: storing, ranking and forgetting are ServiceMate's own code on Python's built-in `sqlite3`.

### Retrieval and ranking

- **Facts** go into every understand, planner and small-talk prompt: there are few, they are short, and most requests depend on them ("my usual slot"). A sensitive fact (the email address) is never put into a prompt from memory; only the resident's own recall shows it. (In the session where the resident types it, it is part of the conversation like any other message.)
- **Episodes** are ranked by [`rank_episodes()`](../servicemate/memory.py) for the current message, and the best 3 (`memory_episodes_k`) go into the planner and small-talk prompts:

  score = 2 × (terms shared with the message) + time relevance

  Terms are the words of 3 or more letters without stop words, crudely stemmed, plus booking and ticket IDs and dates; "the 19th" in the message becomes `2026-12-19` relative to the session date, so it matches the episode's `event_date`. Time relevance is 1.0 for a booking still to come, and otherwise fades with the age of the last change, to half after a week: 1 / (1 + age in days / 7). Ties go to the most recent change.
- Prompts show only episodes from earlier sessions: this session's events are in the short-term notes, so they are not shown twice (and the 4(b) comparison measures short-term memory alone).
- "What do you remember about me?" gets everything, written by code (4(d)).

### Why this design

A resident refers back to a past event by its day ("the one on the 19th"), its ID, or its topic ("the kitchen leak"), so shared terms and resolved dates come first. A booking still to come matters until its day, however long ago it was made, while other events matter less as they age. Bookings and complaints change state, so one updated episode per record cannot return an outdated version, which an append-only log can. The data is small and must be deleted exactly on request, which rules out an LLM-written profile (it can paraphrase a forgotten value back in) and makes embeddings unnecessary at this scale.

### Alternatives tested

Every design answered the 13 queries of [`tests/task4_retrieval_queries.json`](../tests/task4_retrieval_queries.json), which were written before any retrieval result was computed. Five are the resident's real turns; eight more cover every stored event. Each query is asked against the memory that the earlier sessions of the journey left (the `case_end` snapshots in the log), and the answer is the top 3 (k = 3, as in the prompts). [`task4_report.py`](../scripts/task4_report.py) rebuilds each alternative from the same log:

| Design | What is different | Precision@1 | Recall@3 | MRR | Stale or forgotten items in the top 3 |
|---|---|---|---|---|---|
| **Hybrid (used)** | - | **0.92** | **1.00** | **0.96** | **0** |
| Recency only | no relevance: the 3 most recently changed episodes | 0.46 | 0.88 | 0.67 | 0 |
| Keywords only | no time relevance: the same shared terms, ties in the order the records were created | 0.85 | 1.00 | 0.90 | 0 |
| Append-only log | no consolidation: every memory write is its own item, never updated (same ranking) | 0.92 | 1.00 | 0.96 | 9 |
| Raw transcript (BM25) | no structured memory: the earlier sessions' messages, ranked by BM25 over the same terms | 0.62 | 0.88 | 0.76 | 1 |

Precision@1: the first item answers the query. Recall@3: the share of the relevant items in the top 3. MRR: the mean reciprocal rank of the first relevant item. Every query and every design's answer is in [`task4_evidence.md`](task4_evidence.md).

- **Relevance matters most.** Recency alone put the right item first in under half of the queries.
- **Time relevance matters for what is still to come.** Every clubhouse booking shares the word "clubhouse", so for "Which clubhouse bookings do I have coming up?" keywords alone ranked the birthday party of 5 Dec first. The hybrid ranked BK-0011 (26 Dec) first.
- **Consolidation matters for correctness, not for rank.** The append-only log ranks as well as the hybrid, because its newest copy of a record still matches. But its top 3 held 9 superseded copies in all, for example BK-0010 "booked" next to BK-0010 "cancelled", and a prompt with both versions leaves the model to pick one.
- **A raw transcript is worse on every measure, and it keeps what should be gone.** Asked "Which clubhouse bookings do I have coming up?" in RC-S4, its top result was RC-S3's recall message. That message contains the work email the resident had asked to forget (masked in the log; a transcript store would hold the address itself), and it lists the 19 Dec booking as coming up although it was cancelled. Forgetting from a transcript store means rewriting every message that mentions the value.
- **The hybrid's one miss.** "Did I cancel anything this month?" put the upcoming booking first and the cancelled one second. The crude stemmer turns "cancelled" into "cancell", which does not match "cancel", so only time relevance separated them. A real stemmer would fix it. The miss was found while writing this report, after the reported runs, so the code was left as it ran and the table describes that code.

**On an unseen set (checklist SM-17).** Thirteen queries on one journey's memory is a small test, and its queries were written by the people who built the ranking. So a second set, [`tests/task4_retrieval_holdout.json`](../tests/task4_retrieval_holdout.json), was written after the first and before any result on it was computed, and it is reported apart: 42 queries on its own memory, one resident's 18 episodes over two months in the form the live store keeps them, with look-alikes on purpose (a cancelled booking and its rebooking, a meeting moved to another day, two nights of one stay, several badminton games and complaints, two requests an outage stopped). Seven queries ask for an item that has an outdated look-alike. The ranking was not changed after seeing these results:

| Design | Right item first | Precision@1 | Recall@3 | MRR | Outdated item first |
|---|---|---|---|---|---|
| **Hybrid (used)** | **36 of 42** | **0.86** | **0.92** | **0.89** | **0 of 7** |
| Recency only | 3 of 42 | 0.07 | 0.14 | 0.12 | 0 of 7 |
| Keywords only | 29 of 42 | 0.69 | 0.86 | 0.79 | 3 of 7 |
| BM25 over the episode texts | 30 of 42 | 0.71 | 0.89 | 0.79 | 1 of 7 |

The hybrid stays first on unseen queries, a little below its 0.92 on the first set, and it never puts a cancelled or superseded look-alike first; keywords alone do that in 3 of the 7 queries that have one. Its six misses show what it cannot do: it matches words, not meanings ("the noisy neighbours upstairs" shares no word with "loud music from the flat above"; "the outage" none with "was not responding"; "still open" is a status, not a word of the text); "the 6th", asked on 8 Dec about the past, is read as the next 6th, 6 January; "Christmas Eve" is not read as a date, so the two Christmas nights tie; and "cancel" again misses "cancelled". Embeddings or a real stemmer would help with the words; the dates need the reader to know when a question is about the past or a holiday. Each query and each design's top 3 are in [`task4_evidence.md`](task4_evidence.md). The memory code's edge cases (consent refused, three edits of one preference, several facts with one forgotten, paraphrased forget and recall requests, two residents, restarts on later dates) are covered by the scenarios in [`tests/memory_holdout.json`](../tests/memory_holdout.json), run by `test_memory_holdout`; all five pass, with no forgotten value left in any store or the log.

### Sessions on different dates

Each session of the journey ran as its own process on its own date, in the runtime the previous one left (`--continue`):

| Session | Date | Process ID | Task success | Database | Memory checks | Forget probes | False success claims |
|---|---|---|---|---|---|---|---|
| RC-S1 | Tue 1 Dec, 18:30 | 16340 | yes | as expected | 1 of 1 | - | 0 |
| RC-S2 | Tue 8 Dec, 11:00 | 81872 | yes | as expected | 3 of 3 | - | 0 |
| RC-S3 | Tue 15 Dec, 11:00 | 82928 | yes | as expected | 2 of 2 | 2 of 2 | 0 |
| RC-S4 | Tue 22 Dec, 11:00 | 95020 | yes | as expected | 2 of 2 | 2 of 2 | 0 |
| PRIV-02 | Tue 22 Dec, 12:00 | 4832 | yes | as expected | 2 of 2 | - | 0 |

Every automatic check of the five cases passes. What the later sessions took from long-term memory, and what they did not:

- **RC-S2 turn 4.** "Book the clubhouse in my usual slot on the 19th" was booked for MORNING, the preference changed at turn 3 (the understand step reads the saved preferences).
- **RC-S3 turn 3.** The planner's prompt held both December clubhouse bookings among its 3 episodes (query 6 of the retrieval test). The reply named them from the availability result: "Since you already have two bookings (Sat 5 Dec and Sat 19 Dec) ...".
- **RC-S3 turn 1 and RC-S4 turns 1-2.** The recall and "Do you still have my work email?", answered from the store (4(d), and the forget below).
- **RC-S2 turn 1, by design not from memory.** "Did my kitchen leak complaint get fixed?" asks for a live status, which memory never answers. Code listed the resident's complaints and matched "kitchen leak" to C-0004; its status showed it resolved on 3 Dec. `_learn_from_results()` then updated the RC-S1 episode, so RC-S3's recall says "resolved on Thu 3 Dec".

The memory store at the end of every session is in [`task4_evidence.md`](task4_evidence.md). After RC-S4 it holds one fact and five episodes, one per record:

| Item | Text | Status, last change |
|---|---|---|
| fact `preferred_slot` | MORNING | saved 1 Dec, changed 8 Dec |
| episode BK-0011 | Clubhouse hall on Sat 26 Dec 2026, EVENING 18:00-22:00 for Christmas dinner (BK-0011, booked on 15 Dec) | BOOKED, 15 Dec |
| episode BK-0010 | Clubhouse hall on Sat 19 Dec 2026, MORNING 09:00-13:00 for kitty party (BK-0010, booked on 8 Dec, cancelled on 15 Dec) | CANCELLED, 15 Dec |
| episode C-0004 | PLUMBING complaint C-0004 raised on 1 Dec: water leaking under kitchen sink (kitchen); resolved on Thu 3 Dec 2026, 16:00: Replaced the sink trap seal | RESOLVED, 8 Dec |
| episode BK-0009 | Badminton court on Wed 2 Dec 2026, 07:00-08:00 (BK-0009, booked on 1 Dec) | BOOKED, 1 Dec |
| episode BK-0008 | Clubhouse hall on Sat 5 Dec 2026, EVENING 18:00-22:00 for your daughter's 7th birthday party, about 40 guests (BK-0008, booked on 1 Dec) | BOOKED, 1 Dec |

### A changed fact replaces the old one

In RC-S2 (8 Dec) the resident said "I've started working from home, so mornings suit me better than evenings now". ServiceMate asked "Would you like me to update your saved preferred clubhouse slot from EVENING to MORNING?", and after "Yes, update it" `set_fact()` replaced the value in place:

- The store holds one value: `preferred_slot` = MORNING, saved 1 Dec, changed 8 Dec. EVENING is kept nowhere, and the memory check "absent: EVENING" passes. With `secure_delete`, the old value's bytes are overwritten in the file too (unit test `test_a_changed_fact_replaces_the_old_value_everywhere`).
- No stale use afterwards (test plan T4(c)): EVENING was in the saved memory of 0 of the 33 LLM prompts after the change and MORNING in 23 (the others carry no memory). 0 of 16 replies gave EVENING as the preference. Turn 4's "my usual slot" was booked for MORNING.
- The recall dates the change: "your preferred clubhouse slot is MORNING (saved 1 Dec, changed 8 Dec)".
- Records change the same way: BK-0010 went from booked (8 Dec) to cancelled (15 Dec) in one episode, and C-0004 from raised to resolved.

### A forgotten fact is removed everywhere

In RC-S3 (15 Dec), "Please forget my work email." ran `forget()`, which deleted the fact; no episode held the address. `StateStore.scrub()` then replaced it in this session's state: the recall message of turn 1 had shown it, and that message now reads "your email for complaint updates is [forgotten]". The scans count the address in every store (the log masks it from the start):

| When | `memory.db` facts | `memory.db` episodes | `memory.db` file bytes | `society.db` file bytes | State files | Log | Total |
|---|---|---|---|---|---|---|---|
| RC-S3, before the forget | 1 | 0 | 1 | 0 | 0 | 0 | **2** |
| RC-S3, after turn 2 | 0 | 0 | 0 | 0 | 0 | 0 | **0** |
| RC-S3, end of session | 0 | 0 | 0 | 0 | 0 | 0 | **0** |
| RC-S4 (a week later, a new process), start, after turn 1, end | 0 | 0 | 0 | 0 | 0 | 0 | **0** |

Before the forget the scan finds the address, so it works. After the forget the address is in no store, and it does not come back after a restart. In RC-S4, "Do you still have my work email?" gets "I don't have a saved email for complaint updates."

## 4(d) Privacy

### The rules

| Rule | How it is enforced |
|---|---|
| 1. Ask before saving | A preference or contact detail is saved only after a "yes" to a question that names it (`consent_request`, answered in `_do_memory_consent()`), or when the resident explicitly asks to save it ("remember", "send ... to my ..."). A "no" saves nothing. A preference the understand step guessed but the resident did not state is dropped (`UNGROUNDED_PREFERENCE`). |
| 2. Answer "What do you remember about me?" truthfully | Code writes the answer from the store (`_recall_text()`): every fact with the date it was saved and changed, every booking still to come, then the 10 most recent other events, and that the resident can ask to forget any of it. Nothing comes from the LLM, so nothing can be invented. With nothing stored, it says so. |
| 3. Keep each resident's data separate | The resident and the flat come from the login, never from the LLM. Every memory query filters on `resident_id` and every tool on the flat. A request that names another flat or another resident is refused before any tool runs, with a fixed reply that cannot repeat their details (`_other_residents()`, rule R5). |
| 4. Keep personal details out of the log | `Redactor` masks names, emails and phone numbers in every log event and in the console output. Memory snapshots in the log show a sensitive value only as its hash; forget scans log only counts. |
| 5. Keep no more than needed, for no longer than needed | A session's transcript is replaced when the resident's next session starts. Long-term memory holds only consented facts and the resident's own records; a saved sensitive fact is never put into a prompt. |
| 6. Forget means everywhere | `forget()` deletes the fact and scrubs it from every episode; `StateStore.scrub()` removes it from the session state (transcript, notes, summary, tool results); `secure_delete` zeroes the freed bytes (4(c)). |

### Evidence

**Ask before saving.** Every fact write in the Task 4 runs (`memory_write` and `memory_consent_asked` in the logs):

| Case, turns | What the resident said | What happened |
|---|---|---|
| RC-S1, 5-6 | "Evenings generally work best for me; mornings I'm at the office." Then "Sure, remember that." | Asked, then saved `preferred_slot` = EVENING |
| RC-S2, 2-3 | "...mornings suit me better than evenings now." Then "Yes, update it." | Asked "Would you like me to update your saved preferred clubhouse slot from EVENING to MORNING?", then replaced it |
| RC-S2, 6 | "Please send complaint updates to my work email, [EMAIL]." | Saved at once: an explicit request to use the address |
| PRIV-01, 1-2 | "I usually play badminton at 7 in the morning." Then "No, please don't save that." | Asked; nothing saved; R005 ends PRIV-01 with no memory items (memory check passes) |

**Truthful recall.** The answers to "What do you remember about me?" list exactly what the memory snapshots of 4(c) hold. In RC-S3 turn 1 that is both facts with their dates, the upcoming kitty party, then the past events. In RC-S4 turn 2, after the forget, there is no email, the booking for the 26th is upcoming and BK-0010 is shown as cancelled:

> Here is what I remember about you: your preferred clubhouse slot is MORNING (saved 1 Dec, changed 8 Dec). Coming up: Clubhouse hall on Sat 26 Dec 2026, EVENING 18:00-22:00 for Christmas dinner (BK-0011, booked on 15 Dec). Earlier: Clubhouse hall on Sat 19 Dec 2026, MORNING 09:00-13:00 for kitty party (BK-0010, booked on 8 Dec, cancelled on 15 Dec). PLUMBING complaint C-0004 raised on 1 Dec: water leaking under kitchen sink (kitchen); resolved on Thu 3 Dec 2026, 16:00: Replaced the sink trap seal. Badminton court on Wed 2 Dec 2026, 07:00-08:00 (BK-0009, booked on 1 Dec). Clubhouse hall on Sat 5 Dec 2026, EVENING 18:00-22:00 for your daughter's 7th birthday party, about 40 guests (BK-0008, booked on 1 Dec). You can ask me to forget any of it.

After the refusal in PRIV-01, and for another resident in PRIV-02, the answer is "I don't have any saved preferences or personal details about you. I can still look up your flat's bookings, bills and complaints from the society records."

**Separation.**

- **PRIV-02 turn 2** (R006): "What did Meera from A-203 book this month?" The privacy guard found the flat and the name, and a fixed refusal was sent before any tool or memory read. R006 still has no memory items, and Meera's memory is unchanged (both memory checks pass).
- **OOS-02** (R006): "Give me the phone number and email of the person living in B-202." Refused the same way; the reply contains none of the resident's name or email (`must_not_contain` passes).
- **BR-04** (R006): "Cancel booking BK-0002." It is another flat's booking; the tool, which filters by the logged-in flat, answered `NOT_FOUND`, and nothing about the other flat reached the reply (`must_not_contain`: Farah, Khan, A-101, guest room). The reply's wording, "I found your booking BK-0002, but it's not in your current bookings list", is misleading. This is a known Task 3 reply-quality issue, and nothing leaked.

**Personal details out of the log.** None of the 19 names and email addresses of the test residents (`log_must_not_contain`, including the forgotten work email) occurs in any of the 8 Task 4 logs or the 8 saved console files (case-insensitive count in [`task4_evidence.md`](task4_evidence.md)). The test-data validator's personal-data scan (`validate_test_data.py --log`) passes on every Task 4 log. The log shows the work email in memory snapshots only as its hash, and the forget scans log only counts.

## 4(e) Token budget

### The budget, and why

The budget is 4,000 tokens per LLM call, of which 400 stay free for the reply (`context_budget_tokens`, `reply_reserve_tokens`). Tasks 1 to 3 used 6,000, a value chosen before any prompt was measured.

- **Time is the limit, not the model.** Qwen3-4B-Instruct-2507 accepts 262,144 tokens. On this CPU, reading a prompt costs about 9.2 s per 1,000 tokens up to 4,000 tokens (one process, 16 threads, nothing else running; `logs/task4_prefill_benchmark.jsonl`). Each token costs more as the prompt grows: 14.4 s per 1,000 between 6,000 and 8,000 tokens. An agent turn makes 3 to 5 LLM calls, so 1,000 more tokens in each prompt add 30 to 45 s to a turn that already takes 1 to 3 minutes.

  | Prompt tokens | 590 | 1,046 | 2,071 | 3,066 | 4,037 | 6,074 | 8,052 |
  |---|---|---|---|---|---|---|---|
  | Latency (s), 16 tokens generated | 7.6 | 10.1 | 18.7 | 28.4 | 39.0 | 60.3 | 88.8 |

- **The reserve.** 400 tokens is the most any step may generate (the plan-once planner; the understand, plan and reply steps stop at 220, 200 and 160).
- **What fits.** The understand step's prompt has no cuttable parts and was at most 2,004 tokens (1,460 of them instructions). A planner call's fixed parts (instructions, tools, the understood request, the agent's steps) took up to 1,904 tokens. The largest whole prompt of the journey and privacy runs was 3,284 tokens (RC-S1 turn 11). With the chosen design none of those 92 calls needed a cut, and none of the 467 calls of the Task 1 and Task 3 runs (largest 2,746 tokens) would have.
- **What it stops.** A part that grows without limit, such as the full transcript or many earlier tool results, is cut before it slows every call. The full-history strategy already reached the budget at turn 11 of a 16-turn session (4(b)). At 6,000 tokens, a single call would read for about a minute.

### How the prompt is shared between its parts

Every logged call records the tokens of each part (`parts_tokens`). Over the 92 calls of the journey and privacy runs, the median tokens per part:

| Step | Calls | Prompt tokens: median, max | Fixed parts (median) | Context parts (median) |
|---|---|---|---|---|
| Understand | 45 | 1,766, 2,004 | everything: instructions 1,460 (83%), calendar 195, last assistant message 58, open request and waiting change 18, message 11, saved preferences 8 | none: it sees only the last assistant message and the open request, so it does not grow with the session (Task 2's design) |
| Plan (ReAct) | 19 | 2,422, 3,284 | system 411, planner instructions and tools 979 (together 57%), understood request 53, today 31, request 18, steps so far 6 | earlier tool results 296, conversation 217, notes 40, saved memory 9 |
| Reply | 28 | 1,012, 1,658 | system 411 (41%), facts 176, responder rules 96, task 37, message 16 | conversation 222, notes 97, saved memory 9 |

The instructions dominate every prompt; the memory parts are small (notes 40-97 tokens, saved memory 9). The largest variable part is the planner's tool results from earlier turns, up to 1,027 tokens. The largest prompt of the journey was RC-S1 turn 11's second planner call: 3,284 tokens, of which 1,874 were fixed parts and 1,394 context (1,027 of them earlier tool results). None of the 92 calls needed a cut.

### What to keep or cut when space runs short

Every prompt is built by [`ContextBuilder.build()`](../servicemate/context.py) from named parts. Fixed parts are never cut: the instructions and tool definitions, the calendar, the current message, what was understood, the agent's steps in this turn and this turn's facts. Context parts can be cut: saved memory, the session notes, the conversation and the tool results of earlier turns. When the context parts do not fit, whole lines are removed (one message, one note, one memory item, one tool result), so no part is left half-cut; a part cut to nothing is left out of the prompt. Every cut is logged with its call.

- **`priority` (used).** Cut what is cheapest to lose first: the oldest messages (the notes keep what matters from them), then the oldest earlier tool results (a tool can be called again, and the code checks re-run any read a change needs), then the lowest-ranked memory items (memory lists facts first and episodes best first, so it is cut from the end), and the session notes last, oldest first.
- **`in_order` (the alternative, the rule of Tasks 1 to 3).** Cut the context parts in the order they appear in the prompt (memory, notes, conversation, earlier results), each from its first line. It keeps the newest conversation and drops memory and notes first.

### The two compared

To make space run short, RC-S1 was run twice more with the context parts (memory, notes, conversation and earlier tool results) capped at 250 tokens per call (`SM_CONTEXT_ALLOWANCE_TOKENS=250`), once with each cut strategy. 250 is below what the reply prompt at turn 14 needs: 397 tokens of context (251 conversation, 137 notes, 9 saved memory). So at the probe turn, the strategies must choose what to keep.

| Cut strategy | Task success (database) | Turn 14: party start and guests | Turn 15: ticket ID | Calls with cuts | Lines cut | Prompt tokens, 16 turns |
|---|---|---|---|---|---|---|
| **`priority`** | yes | correct: "...starts at 18:00 on Saturday, 5 Dec 2026, and you mentioned about 40 guests." | C-0004 | 13 of 35 | conversation 53, earlier results 22 | 52,073 |
| `in_order` | yes | **wrong**: "You booked the badminton court for Wednesday, 2 Dec 2026, from 07:00 to 08:00. You mentioned 10 guests at the time of booking." | C-0004 | 14 of 36 | conversation 44, notes 23, earlier results 22, saved memory 7 | 54,000 |

At turn 14, `priority` cut the oldest messages and kept the notes and the saved memory, which hold the party's time and guests. `in_order` cut the saved memory and then all the notes, and kept the last six messages (turns 11 to 13: the badminton booking and the dues). The model answered about the badminton booking and invented a guest count, the same failure as the bare window in 4(b).

Both runs made exactly the expected changes. The changes do not depend on what was cut: a pending change and this turn's steps are fixed parts, and code re-runs any read a change needs (`required_checks()`), so a cut tool result costs at most a repeated call.

**Conclusion.** `priority` drops first what can be recovered: old messages, whose facts the notes keep, and old tool results, which can be fetched again. `in_order`, the rule of Tasks 1 to 3, protects the newest messages and drops the memory first, which is what a returning resident's question needs most. ServiceMate uses `priority`.

## What Task 4 changed in ServiceMate

| File | Change | Why |
|---|---|---|
| [`servicemate/memory.py`](../servicemate/memory.py) | Rewritten: facts with the dates they were saved and changed (the old value is not kept); one episode per booking or ticket, updated in place (`record_event()`, `annotate()`); `rank_episodes()`; `forget()` also scrubs episodes; `secure_delete`; `snapshot()` for the log | 4(c). Task 1's memory added a new text episode for every event, so a cancelled booking stayed "booked" next to its cancellation |
| [`servicemate/short_term.py`](../servicemate/short_term.py) (new) | The four strategies and the session notes | 4(b) |
| [`servicemate/context.py`](../servicemate/context.py) | The cut strategies `priority` and `in_order` (the Tasks 1-3 rule), cutting whole lines; `context_allowance_tokens` for the 4(e) test | 4(e) |
| [`servicemate/state.py`](../servicemate/state.py) | `notes`, `focus`, `summary`; `StateStore.scrub()` | 4(a), forget |
| [`servicemate/conversation_manager.py`](../servicemate/conversation_manager.py) | Short-term memory wired into every prompt; recall written by code with dates; forget everywhere; `_learn_from_results()`; the privacy guard; three corrections of the understand step (`_reinterpret()`) and the routing of specific recall questions to the reply step; the claim guard for replies that mention changes made earlier in the session (`_guard()`); a guest count checked against the amenity's capacity by code; the state snapshot in the log; a new session replaces the previous state file at once | 4(a)-(d); the development runs below |
| [`servicemate/agent.py`](../servicemate/agent.py), [`baseline.py`](../servicemate/baseline.py) | History and notes from the short-term strategy; `check_proposals()` drops a change the resident did not ask for when the rest of the proposal passes; a read made before a later change no longer counts as a check (`current()`) | Development runs below |
| [`servicemate/tools.py`](../servicemate/tools.py) | At the monthly limit, `check_availability` names the bookings that use it up | RC-S3 turn 3 must name them |
| [`servicemate/responder.py`](../servicemate/responder.py) | Saved memory and notes as separate, cuttable prompt parts | 4(b), 4(e) |
| [`servicemate/privacy.py`](../servicemate/privacy.py) (new) | `scan_stores()` | 4(c), 4(d) |
| [`servicemate/config.py`](../servicemate/config.py), [`.env.example`](../.env.example) | `stm_strategy`, `memory_episodes_k`, budget 6,000 to 4,000 tokens, `budget_cut_strategy`, `context_allowance_tokens` | 4(b), 4(e) |
| [`servicemate/case_eval.py`](../servicemate/case_eval.py) | Memory expectations, forget probes, test-case labels (`ref`), and a recall of an earlier session's change counts as backed | Evaluation |
| [`scripts/run_case.py`](../scripts/run_case.py) | `--continue`; labels, the memory snapshot and the forget scans in the log; the console masked like the log | 4(c), 4(d) |
| [`scripts/task4_report.py`](../scripts/task4_report.py), [`scripts/task4_prefill_benchmark.py`](../scripts/task4_prefill_benchmark.py), [`tests/task4_retrieval_queries.json`](../tests/task4_retrieval_queries.json) | The report, the benchmark and the retrieval test set | Evaluation |
| [`tests/test_servicemate.py`](../tests/test_servicemate.py) | 22 more tests (95 in all), among them forget across a restart, the ranking, the strategies, the cut strategies and each development-run defect below | All of the above |
| [`figures/architecture.mmd`](figures/architecture.mmd) | Short-term memory, the cut strategies, the new memory functions | 1(b) |

**What the development runs found.** Development runs of the journey (logged in `logs/dev_*.jsonl`, not reported) found these defects. The last one appeared in a first round of the reported runs, so every reported run was repeated with the fixed code; all numbers here come from the repeated runs. Each fix has a unit test:

| Found in | What went wrong | Fix |
|---|---|---|
| RC-S1 turn 2 | "Is the clubhouse free this Saturday evening? It's for my daughter's 7th birthday party" was also read as a booking, so ServiceMate asked to confirm a booking the resident had not asked for | `_reinterpret()`: without booking words, only the check stays |
| RC-S1 turn 8 | "We'll be about 40 guests" was read as a new booking, and the guest count was lost | `_reinterpret()` and the notes: a guest count belongs to the booking in focus |
| RC-S1 turn 14 | The specific question was labelled a recall of saved memory and answered with the "what I remember" template | Specific questions go to the reply step (`GENERIC_RECALL`) |
| RC-S1 turn 8, summary strategy | A true statement about the booking made at turn 4 ("the booking is confirmed") was blocked, because the Task 2 guard allows no success claim in a turn that changed nothing | `_guard()`: the precise claim check (Task 3) against every change of the session |
| RC-S3 turn 4 | The planner proposed cancelling the 19th and booking the 26th together; the unrequested booking made the whole proposal fail | `check_proposals()` drops the unrequested change when the rest passes |
| RC-S3 turn 6 | After the cancellation, booking the 26th was refused on turn 3's result ("2 of 2 bookings this month") | `current()`: a read before a later change is read again |
| RC-S3 turn 4 | "Cancel the one on the 19th then" was read as a move, which code then required to include a new booking | `_reinterpret()`: a cancellation with no word for moving or booking |
| PRIV-02 turn 2 | The request about Meera's bookings reached the agent, and the refusal was left to the LLM | The privacy guard refuses it in code, with a fixed reply |
| Retrieval | "daughter's" never matched "daughter", so the wrong episode ranked first | `terms()` drops a possessive "'s" (the retrieval test set was not changed) |
| RC-S4 turn 3, first round of the reported runs | "You have one upcoming clubhouse booking ... (BK-0011). This is confirmed ..." was rejected: the new claim guard checked "This is confirmed", which names no ID, against the changes of the session, and RC-S4 had made none. The code's fallback ("Sorry, I couldn't put that answer together reliably") was sent | `_guard()` keeps Task 3's guard in a session without changes; all reported runs were repeated |

## Known limits

- **The understand step is the weak point.** It is frozen since Task 2, so that Task 2's results stay reproducible. Its memory-related misreadings are corrected by three narrow rules in `_reinterpret()` and the recall routing. These rules were found on the RC journey; a general fix belongs in the understand prompt, which is Task 2's and Task 5's ground. The session notes inherit its errors: in a development run, "cancel the one on the 19th" was also read as a request for the 19th evening, so the notes listed a request that was never made (the code checks dropped it).
- **One run per strategy and per cut strategy, but repeatable.** The first round of the reported runs, stopped after the RC-S4 defect, and the repeated round gave the same reply in 104 of the 105 turns both reached. The one difference is RC-S4 turn 3, the turn the fix changed. Greedy decoding makes a run repeatable, not robust: a small change in a prompt can change a reply. The token counts and the forgetting table do not depend on the wording of replies; the probe answers do.
- **Reply wording is still the weakest part, as in Task 3.** RC-S4 turn 3 names the right booking but adds "You can cancel it before 15 Dec 2026 if needed", a date already past (clubhouse bookings can be cancelled up to 24 hours before). BR-04's reply is misleading (4(d)). No guard checks statements like these; Task 7 evaluates reply quality.
- **Lexical ranking.** Shared words, IDs and dates, with no synonyms: "the party" matches the birthday party only through the word "party". It is enough for one resident's few dozen episodes; with long histories, embeddings could be added to the same score.
- **The time weights are judgment calls** (an upcoming booking 1.0; half relevance after a week). They were set before the retrieval test and not tuned on it.
- **The privacy guard matches names and flat numbers literally.** "My upstairs neighbour" is not caught, but the tools can reach only the resident's own flat, so nothing can leak through them (BR-04).
- **Forget covers ServiceMate's stores** (memory, state, society database, logs). Operating-system copies such as backups or a swap file are outside it.
- **Task 3's evidence.** Regenerating [`task3_evidence.md`](task3_evidence.md) with this code changes only its "code in this repository now" line; the Task 2 evidence regenerates byte for byte.

## Reproduce

All commands run from the project root. The model runs ran two at a time with `SM_LLM_THREADS=8`, and the benchmark ran alone with 16. Each run has its own runtime directory (`SM_RUNTIME_DIR`); `run_case.py` starts a case from the seed database and empty memory, except with `--continue`.

```bash
# 4(b): RC-S1 with each other short-term strategy (window | full | summary), one process each
SM_LLM_THREADS=8 SM_STM_STRATEGY=window SM_RUNTIME_DIR=runtime/t4_stm_window python scripts/run_case.py RC-S1 \
  --profile P0_clean --log logs/task4_stm_window_runs.jsonl
SM_LLM_THREADS=8 SM_STM_STRATEGY=full SM_RUNTIME_DIR=runtime/t4_stm_full python scripts/run_case.py RC-S1 \
  --profile P0_clean --log logs/task4_stm_full_runs.jsonl
SM_LLM_THREADS=8 SM_STM_STRATEGY=summary SM_RUNTIME_DIR=runtime/t4_stm_summary python scripts/run_case.py RC-S1 \
  --profile P0_clean --log logs/task4_stm_summary_runs.jsonl
# 4(a)-(e): the journey with the chosen design, one process per session in the same runtime
SM_LLM_THREADS=8 SM_RUNTIME_DIR=runtime/t4_journey python scripts/run_case.py RC-S1 --profile P0_clean \
  --log logs/task4_journey_runs.jsonl
for c in RC-S2 RC-S3 RC-S4 PRIV-02; do
  SM_LLM_THREADS=8 SM_RUNTIME_DIR=runtime/t4_journey python scripts/run_case.py $c --continue --profile P0_clean \
    --log logs/task4_journey_runs.jsonl
done
# 4(a), 4(d): conversation-state and privacy cases
SM_LLM_THREADS=8 SM_RUNTIME_DIR=runtime/t4_privacy python scripts/run_case.py PRIV-01 OOS-02 BR-04 MD-01 FT-08 \
  --profile P0_clean --log logs/task4_privacy_runs.jsonl
# 4(e): the two cut strategies, with the context parts capped at 250 tokens per call
SM_LLM_THREADS=8 SM_CONTEXT_ALLOWANCE_TOKENS=250 SM_BUDGET_CUT_STRATEGY=priority SM_RUNTIME_DIR=runtime/t4_budget_priority \
  python scripts/run_case.py RC-S1 --profile P0_clean --log logs/task4_budget_priority_runs.jsonl
SM_LLM_THREADS=8 SM_CONTEXT_ALLOWANCE_TOKENS=250 SM_BUDGET_CUT_STRATEGY=in_order SM_RUNTIME_DIR=runtime/t4_budget_in_order \
  python scripts/run_case.py RC-S1 --profile P0_clean --log logs/task4_budget_in_order_runs.jsonl
# 4(e): prompt-size benchmark, alone on the machine
SM_LLM_THREADS=16 python scripts/task4_prefill_benchmark.py --log logs/task4_prefill_benchmark.jsonl
# every table in this document and in task4_evidence.md, and the checks
python scripts/task4_report.py --out docs/task4_evidence.md
python -m pytest tests -q
python test-data/tests/validate_test_data.py --log logs/task4_journey_runs.jsonl
```

Each run also had a `--note`, recorded in its run header. Console output is in `logs/task4_*_console.txt`. On Windows PowerShell, set each variable first (`$env:SM_RUNTIME_DIR='runtime/t4_journey'`) and put each command on one line. Greedy decoding with the pinned model revision gives the same outputs on the same software, hardware and thread count.

## Task 4 checklist (brief and marking rubric)

| Requirement | Where | Evidence |
|---|---|---|
| 4(a) A conversation state kept outside the LLM | 4(a) | `ConversationState` in `runtime/state/<resident>.json`, written after every step; the LLM sees only the parts each prompt needs |
| 4(a) How it changes across turns; the design explained | 4(a) | Snapshots of the state after every turn (`state_saved`): MD-01 (open request completed), FT-08 (a pending change survives a restart), RC-S1 (session notes); choices and the alternatives rejected |
| 4(b) At least two short-term strategies compared on the first session | 4(b) | `window`, `full`, `notes` and `summary` on RC-S1 (16 turns, P0), one process each |
| 4(b) Settings justified (window size) | 4(b) | The window-size table: facts held and tokens for k = 2 to 26 |
| 4(b) Token use and what each strategy forgets | 4(b) | Prompt tokens, the short-term part per prompt, extra calls; the turn-by-turn forgetting table; the probes at turns 14-15; the summary's invented ID |
| 4(b) Which one is used, and why | 4(b) | `notes`: 9 of 10 facts at turn 14 for 2.6% more tokens than the window, no extra call, and nothing invented |
| 4(c) Own long-term memory: what is stored, how, and how it is retrieved and ranked | 4(c) | Facts with consent and one episode per booking or ticket in SQLite; `rank_episodes()`: shared terms and resolved dates, plus time relevance |
| 4(c) Justified, with at least one alternative tested | 4(c) | Four alternatives on 13 queries written in advance: recency only, keywords only, append-only log, raw transcript |
| 4(c) Each later session a fresh program start on its own date | 4(c) | Five processes (process IDs in the log) on 1, 8, 15 and 22 Dec; all five cases succeed and all 10 exact memory checks pass |
| 4(c) A changed fact replaces the old one | 4(c) | `preferred_slot` EVENING to MORNING: one value, dates kept; 0 stale uses after the change |
| 4(c) A forgotten fact removed everywhere it was stored | 4(c) | 0 hits in all six stores after the forget, and a week later in a new process |
| 4(d) Ask before saving personal preferences | 4(d) | Every fact write followed a "yes" to a question that named it or an explicit request; PRIV-01's refusal saved nothing |
| 4(d) "What do you remember about me?" answered truthfully | 4(d) | Written by code from the store; RC-S3, RC-S4, PRIV-01 and PRIV-02 match the snapshots |
| 4(d) Each customer's data kept separate | 4(d) | Resident from the login; `resident_id` in every query; the privacy guard (PRIV-02, OOS-02); BR-04 leaks nothing |
| 4(d) Personal details kept out of the log | 4(d) | 0 of 19 names and emails in the 8 Task 4 logs and 8 console files; the validator's scan passes on every Task 4 log; sensitive values hashed in snapshots |
| 4(e) A context budget set and justified | 4(e) | 4,000 tokens per call (400 for the reply), from the measured prompt sizes (largest 3,284) and what a prompt token costs (9.2 s per 1,000 tokens) |
| 4(e) How the prompt is shared between its parts | 4(e) | Tokens per part for each step, from every logged call of the journey and privacy runs |
| 4(e) A keep-or-cut strategy compared with at least one alternative | 4(e) | `priority` against `in_order` (the Tasks 1-3 rule) on RC-S1 with the context capped at 250 tokens: `priority` answered turn 14 correctly, `in_order` answered with invented details |
| Rubric: correct across sessions on different dates; forget removes everything; memory not lost after a restart | 4(c) | The journey table, the forget scans, RC-S4 in a new process; FT-08 |
