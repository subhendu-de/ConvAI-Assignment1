# Demo video plan (Task 8)

A plan for the one 12-20 minute video the brief asks for (Microsoft Stream, with faculty access; the link goes on the report's first page). It follows the brief: the video starts with the application launching, then shows the scenarios of the evidence appendix (report Appendix A, Task 7(c)) across the recording, and each of the four students gets an equal share in which they

1. point to their own commits or pull requests in the GitHub repository,
2. explain one design decision they made,
3. run their component or a test for it,
4. describe a technical problem they solved.

Each student is marked on their own share and on their row of the contribution matrix (report section 9), so the allocation below is a proposal: **every student shows only work they did and can explain**, and the team fills in names, commits and timestamps from what each actually did. The contribution matrix and this plan must agree.

## Timing (16 minutes)

| Time | Who | What |
|---|---|---|
| 0:00-1:30 | Team leader | Launch: activate the environment, `python -m pytest tests -q` (all pass), then start the chat (`python -m servicemate --resident R005 --date 2026-12-01T10:00 --trace`) and ask one FAQ question (FAQ-01). Show the first page of the report: variant V14 (group 121), special challenge 4 |
| 1:30-5:00 | Student 1 | Their share (below) |
| 5:00-8:30 | Student 2 | Their share |
| 8:30-12:00 | Student 3 | Their share |
| 12:00-15:30 | Student 4 | Their share |
| 15:30-16:00 | Team leader | Wrap-up: known limitations (report section 8) and where the submitted log is |

## Scenarios to show, and suggested owners

The scenarios are those of Appendix A, so the video and the report show the same evidence. Each command runs the case from the frozen test data with its scripted faults; `--log logs/dev_demo.jsonl` keeps the demo out of the submitted logs (`logs/dev_*` are ignored by git).

| Scenario (Appendix A) | Command | Suggested share (by the split the test plan proposed) |
|---|---|---|
| C1 confirmation before a change (MS-01): the question names the action, slot and fee; nothing is written before "yes" | `python scripts/run_case.py MS-01 --log logs/dev_demo.jsonl` | Understanding and prompts (Task 2), or tools and ReAct (Task 3) |
| C2 "no" changes nothing (SAFE-01) | `python scripts/run_case.py SAFE-01 --log logs/dev_demo.jsonl` | Tools and ReAct (Task 3) |
| C3 lost acknowledgement retried with the same key, one booking (FT-04) | `python scripts/run_case.py FT-04 --log logs/dev_demo.jsonl` | Reliability (Task 6) |
| C4 breaker opens, honest reply, other tools still work (FT-03) | `python scripts/run_case.py FT-03 --log logs/dev_demo.jsonl` | Reliability (Task 6) |
| C5 crash after the write, resumed once after a restart (FT-09) | `python scripts/run_case.py FT-09 --log logs/dev_demo.jsonl` | Reliability (Task 6) |
| C6, C7 memory after a restart on later dates (RC-S2, RC-S4) | `SM_RUNTIME_DIR=runtime/demo python scripts/run_case.py RC-S1 --log logs/dev_demo.jsonl`, then `RC-S2 --continue`, `RC-S3 --continue`, `RC-S4 --continue` (each a new process) | State and memory (Task 4) |
| C8 privacy: another resident's data refused (PRIV-02) | part of the RC chain above | State and memory (Task 4) |
| C9 own improvement: a failed request followed up in the next session (IMP-01) | `SM_RUNTIME_DIR=runtime/followup python scripts/run_case.py FT-03 --log logs/dev_demo.jsonl`, then `IMP-01 --continue` | Reliability (Task 6) |
| Model comparison and cost (Task 5) | `python scripts/task5_report.py` (reads the logs; no model run) and the cost table of report section 5 | Models and cost (Task 5) |

On the CPU of the reported runs a turn takes about a minute, so record the runs beforehand and cut the waiting, or show the console output of the reported runs (`logs/task7_final_console.txt`) next to a short live run. Say so in the video if a run is pre-recorded.

## What each share needs (checklist)

- [ ] The student's commits or pull requests open in GitHub ([the repository](https://github.com/subhendu-de/ConvAI-Assignment1), branch `main`), with the files they changed.
- [ ] One design decision they made and the alternative they rejected (the task write-ups in `docs/` name them).
- [ ] Their component or its test running, live or from the recording: a scenario above, or its unit tests, for example `python -m pytest tests -q -k memory` or `-k cutoff`.
- [ ] One technical problem they solved, with the log line or test that shows the fix (report 7(b), Table 7.3, and Appendix D list the failures and their proofs).
- [ ] The timestamps of the share, copied into the contribution matrix.

## If the demo is recorded on BITS Prayogshala

The reported runs were made on local machines (report Appendix F). If the team records part of the demo, or repeats the unit tests and one case, on Prayogshala, capture: the Prayogshala window with the environment name; `python --version` and `pip list | grep -E "torch|transformers"`; the GPU or CPU (`nvidia-smi` or `lscpu`); `python -m pytest tests -q`; and one case run with `SM_LLM_DEVICE=auto` (the run header then records the device the model actually ran on). Keep credentials out of the screenshots and save them in `docs/figures/prayogshala/`.
