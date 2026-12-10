# Contribution matrix: inputs for the team

The brief asks for a table in the report with one row per student: BITS ID, the part they owned, files or functions, links to their commits or pull requests, and the timestamps of their part of the video; "contribution is judged by the substance of the work and the evidence behind it". The table is report section 9 (Table 9.1). This file gives the facts the team needs to fill it in: the split and the timestamps of the demo video script, and what the git history shows. **No commit may be attributed to anyone who did not make it.**

## The rows the demo video script proposes

The Task 8 demo video script (`ServiceMate_Task8_Demo_Video_Script.docx`, not in the repository) names the four members and gives each the part Table 9.1 proposed for members 1 to 4. Each member has 4:00 of the 16-minute video: 15 seconds of the opening (the application launching), a share of 3:30, and 15 seconds of the conclusion. The table is Table 9.1 with the script's names, parts and planned timestamps; ⟨…⟩ marks what is still missing. The files are those of each part (from Table 9.1), not files git shows the member changing.

| Member, BITS ID | Part owned: code; testing; review | Files or functions | Commits or PRs | Video |
|---|---|---|---|---|
| Biswarup Nandi, 2025AA05115 | Understanding, prompts and structured-output validation (Task 2); the NLU evaluation on the 146 labelled turns; reviews Tamojit Bose's part (Table 9.1; the script has no review line for him) | `servicemate/nlu.py`, `prompts/`, `scripts/task2_*.py` | ⟨his own commits or PRs⟩ (not `c6bc199` or `604b1b2`: see below); ⟨review link⟩ | 01:00-04:30; also 00:00-00:15 and 15:00-15:15 |
| Tamojit Bose, 2025AA05684 | Tools, confirmation and ReAct orchestration (Task 3(a)-(c)); the multi-step evaluation, ReAct against the plan-once baseline; reviews Debashish Ghosh's part | `servicemate/`: `tools.py`, `agent.py`, `baseline.py`, `claims.py` | ⟨his own commits or PRs⟩; ⟨review link⟩ | 04:30-08:00; also 00:15-00:30 and 15:15-15:30 |
| Debashish Ghosh, 2025AA05806 | Conversation state, short- and long-term memory, privacy and the context budget (Task 4); the returning-resident journey, forgetting, cross-resident isolation and the PII scan; reviews Subhendu De's part | `servicemate/`: `state.py`, `memory.py`, `short_term.py`, `context.py` | ⟨his own commits or PRs⟩; ⟨review link⟩ | 08:00-11:30; also 00:30-00:45 and 15:30-15:45 |
| Subhendu De, 2025AA05132 | Reliability and failure recovery, the own improvement (a failed request followed up in the next session) and the model and cost evaluation (Tasks 3(d), 5, 6); E6.1, E6.2; reviews Biswarup Nandi's part | `servicemate/`: `reliability.py`, `follow_up.py`, `llm.py`; `scripts/`: `task5_*.py`, `task6_*.py` | Task 5: [`b93d65f`](https://github.com/subhendu-de/WILP-AIML/commit/b93d65f), [`1798651`](https://github.com/subhendu-de/WILP-AIML/commit/1798651), [`b029117`](https://github.com/subhendu-de/WILP-AIML/commit/b029117); Task 6: [`72679ef`](https://github.com/subhendu-de/WILP-AIML/commit/72679ef); Task 3(d) is in [`44f54b2`](https://github.com/subhendu-de/WILP-AIML/commit/44f54b2); ⟨review link⟩ | 11:30-15:00; also 00:45-01:00 and 15:45-16:00 |

The timestamps replace the timing proposed in [`demo_plan.md`](demo_plan.md) (team leader 0:00-1:30 and 15:30-16:00, the four shares from 1:30). Replace them with those of the final recording.

Besides their commits, one design decision and one technical problem, each share runs the member's focused tests and shows scenarios of the evidence appendix (report Appendix A). The tests run from the assignment folder as `python -m pytest tests\test_servicemate.py -k "<selection>" -v` on scripted model replies, so no model is needed; all four selections passed on `8bac105`.

| Member | `-k` selection | Tests in [`test_servicemate.py`](../tests/test_servicemate.py) | Appendix A scenarios |
|---|---|---|---|
| Biswarup Nandi | `nlu_checks_repair_slips or yes_that_repeats` | `test_nlu_checks_repair_slips_seen_in_real_outputs`, `test_yes_that_repeats_the_pending_change_is_only_a_confirmation`: 2 passed | None; the Task 2 prompt comparison instead |
| Tamojit Bose | `multi_step_booking_needs_confirmation or a_move_interrupted_after` | `test_multi_step_booking_needs_confirmation_and_survives_restart`, `test_a_move_interrupted_after_the_new_booking_is_finished_after_the_restart`: 2 passed | C1 confirmation, then the booking after "yes" (MS-01); C2 "no" changes nothing (SAFE-01) |
| Debashish Ghosh | `forget_removes_the_value_from_every_store` | `test_forget_removes_the_value_from_every_store_and_it_stays_gone_after_a_restart`: 1 passed | C6 memory after a restart and C7 the forgotten email stays gone (RC-S2, RC-S4); C8 another resident's memory refused (PRIV-02) |
| Subhendu De | `lost_ack_retry or three_failures_open_breaker or unacknowledged_write_is_read_back` | `test_lost_ack_retry_books_once_and_replays`, `test_three_failures_open_breaker_and_stop_calls`, `test_an_unacknowledged_write_is_read_back_before_it_is_reported` (4 cases): 6 passed | C3 lost acknowledgement, one booking (FT-04); C4 breaker opens (FT-03); C5 crash after the write (FT-09); C9 own improvement (IMP-01) |

## The commit history of this folder

`git log --format="%h | %an | %ad | %s" --date=short -- .` from this folder at `8bac105` (2026-12-10):

| Commit | Author | Date | Message |
|---|---|---|---|
| `8bac105` | Subhendu De | 2026-12-10 | address SM-01 |
| `66f1280` | Subhendu De | 2026-12-10 | review the code comments |
| `facafa1` | Subhendu De | 2026-12-09 | add report |
| `8203ac8` | Subhendu De | 2026-12-08 | Docs: tie Task 3-5 code claims to their commits; add report-ready Task 1 section |
| `465e182` | Subhendu De | 2026-12-08 | Task 1: why the requests are representative; fix cross-references to Task 1 in Tasks 2 to 5 |
| `930357a` | Subhendu De | 2026-12-08 | review task 1 |
| `f13839c` | Subhendu De | 2026-12-08 | review task 1 |
| `72679ef` | Subhendu De | 2026-12-08 | Task 6 — Special challenge and own improvement |
| `b029117` | Subhendu De | 2026-12-08 | Task 5 — Model, cost and reliability |
| `1798651` | Subhendu De | 2026-12-07 | Task 5 — Model, cost and reliability |
| `b93d65f` | Subhendu De | 2026-12-07 | Task 5 — Model, cost and reliability |
| `4e9e872` | Subhendu De | 2026-12-07 | add Task 4 |
| `44f54b2` | Subhendu De | 2026-12-06 | add Task 3 — Tools and ReActy |
| `604b1b2` | Subhendu De | 2026-12-06 | add Task 2 — Prompting and structured output |
| `c6bc199` | Subhendu De | 2026-12-05 | add the nlp assignments and conv ai data |
| `b5801a7` | Subhendu De | 2026-11-29 | add the task 1 - design |

The team committed directly to `main`, without branches or pull requests, and Subhendu De made every commit. All 16 commits are by one member, Subhendu De, including those that add the parts the script gives the other three: Task 2 (`c6bc199`, `604b1b2`), Task 3 (`44f54b2`) and Task 4 (`4e9e872`). No commit or pull request by another member touches this folder, on any branch: Biswarup Nandi's commits in this repository are in Semester 02 and `Semester 03/NLP`, Tamojit Bose's are in `Semester 02/ACI`, none is by Debashish Ghosh, and none of the repository's nine pull requests changes this folder. The repository therefore shows evidence for one row only. Work the other members did outside git (reviews, test runs, analysis, the video) is not visible in it, and each member is marked on their own evidence. Before the submission each member should make their own work visible: their own commits or pull requests for what they built or changed, and review comments on pull requests for what they reviewed. Then the matrix rows can link to them.

## To settle before recording

The script has each member open their own commits and show their row on camera, so these come first:

1. **`c6bc199` and `604b1b2` are not Biswarup Nandi's commits.** The script names them as his, and they are the Task 2 commits: in this folder `c6bc199` ("add the nlp assignments and conv ai data") adds the prompt variants and the Task 2 scripts and changes `nlu.py` and the unit tests, and `604b1b2` updates the Task 2 write-up, its evidence and logs, and `task2_report.py`. But git records Subhendu De as their author and committer, with no co-author, so they cannot go in Biswarup Nandi's row as his commits.
2. **Placeholders.** The script's commit or PR links for Tamojit Bose and Debashish Ghosh, every review link and the bracketed descriptions of each change are still to fill in; none of them exists in the repository yet (previous section).
3. **Biswarup Nandi's review.** His last part is headed "Explain a technical problem and review" but has no review line. Table 9.1 has him review member 2, Tamojit Bose, which closes the cycle: Biswarup Nandi reviews Tamojit Bose, who reviews Debashish Ghosh, who reviews Subhendu De, who reviews Biswarup Nandi.
4. **The demo plan.** [`demo_plan.md`](demo_plan.md) says it and the matrix must agree, but its timing table still has the earlier proposal: update it to the script's timing, or say there that the script replaces it.

## What each row needs

| Column | What to put in it | Where to find it |
|---|---|---|
| Member, BITS ID | Name and BITS ID (check them on the report's first page) | - |
| Part owned: code; testing; review | The task(s) and component the member owned, what they tested, whose work they reviewed | The "What Task N changed in ServiceMate" table of each task write-up lists every file per task |
| Files or functions | The files or functions they wrote or changed | Their own commits (`git log --author="<name>" --stat -- .`) |
| Commits or PRs | Links to their own commits or pull requests on GitHub | `https://github.com/subhendu-de/WILP-AIML/commit/<hash>` |
| Video | The start and end of their share (mm:ss-mm:ss) | The final recording; the script's plan is in the first table |

Table 9.1 in the report still shows the split the test plan proposed (section 12), with placeholders; the first table above fills it in from the script. Replace it with what each member actually did. Every member must be able to explain and reproduce the work in their row.
