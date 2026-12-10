# ServiceMate: Group 121, variant V14

ServiceMate is a chat assistant for the helpdesk of a housing society. Everything in it is synthetic: "Green Meadows Co-operative Housing Society" is a made-up society. ServiceMate understands a resident's request and acts through tools: it books amenities, checks dues and raises complaints. Every change needs the resident's confirmation first. It remembers the resident across sessions.

- **Domain:** apartment society helpdesk (V14).
- **Special challenge:** 4, an unreliable back-end. Tools fail about 20% of the time. ServiceMate retries after a short wait, stops calling a tool after 3 failures in a row, and tells the resident honestly what happened.

**Repository:** <https://github.com/subhendu-de/ConvAI-Assignment1> (branch `main`); [`docs/contribution_matrix.md`](docs/contribution_matrix.md) links each member's commit in it. The commit hashes in the logs' run headers, in `docs/` and in the report date from before ServiceMate moved to this repository (report Appendix E).

**Demo video:** [Group121.mp4](https://wilpbitspilaniacin0-my.sharepoint.com/:v:/g/personal/2025aa05132_wilp_bits-pilani_ac_in/IQAd2H5WjgxdRKKUd0OSKYVcAQVo4L91qL1q-HMCmJ7OPbg?e=dJYNww) (Microsoft Stream).

## Layout

| Path | What it holds |
|---|---|
| `servicemate/` | The assistant, one module per architecture component (see [Task 1 design](docs/task1_design.md)) |
| `prompts/` | System prompt and the prompts for the understand, plan and respond steps (the ones the system uses), and the plan-once baseline's planner prompt (Task 3) |
| `prompts/v1/` | The Task 1 versions of the four prompts, kept for the Task 2 comparisons (the planner prompt there is also the one Task 2 used, before Task 3 changed it) |
| `prompts/variants/` | The understand-step prompts compared in Task 2(b): zero-shot, few-shot, few-shot + step-by-step |
| `scripts/run_case.py` | Runs test cases from the frozen test set and logs every step |
| `scripts/lifecycle_report.py` | Builds the lifecycle and pattern tables from a log |
| `scripts/task2_nlu_eval.py` | Task 2: runs the understand step on all 146 labelled turns and scores it |
| `scripts/task2_replay.py` | Task 2: replays logged planner and responder calls with another system prompt or other settings |
| `scripts/task2_report.py` | Task 2: builds every Task 2 table from the logs |
| `scripts/task3_report.py` | Task 3: judges every logged case against its test case and builds every Task 3 table |
| `scripts/task4_report.py` | Task 4: judges the memory runs (memory expectations, forget probes, short-term probes) and builds every Task 4 table, including the retrieval comparison |
| `scripts/task4_prefill_benchmark.py` | Task 4(e): what a prompt token costs on this machine (prompt sizes 500 to 8,000 tokens) |
| `scripts/task5_suite.py` | Task 5: runs the 46 core cases (or some of them) in one process, resuming a stopped run |
| `scripts/task5_report.py` | Task 5: judges the model and optimisation runs and builds every Task 5 table, including the monthly cost |
| `scripts/task5_dtype_benchmark.py` | Task 5: the same logged calls in bfloat16 and float32 on this machine |
| `scripts/task6_tool_layer.py` | Task 6, experiment E6.1: the reliability layer and the tools without the LLM, 10,000 tasks per policy and seed |
| `scripts/task6_report.py` | Task 6: judges the FT, edge-case, follow-up and E6.2 runs and builds every Task 6 table |
| `scripts/task7_report.py` | Task 7: judges the final end-to-end run, draws the 7(a) sample and checks its ratings, quotes the 7(b) proof lines and the 7(c) console output |
| `scripts/build_report.py` | Task 7: refreshes the evidence blocks of the report, looks up every number of its main body in the evidence files and prints it to PDF |
| `scripts/log_provenance.py` | Every log mapped to the commit whose code, prompts and test data it ran, by recomputing the hashes of its run headers from git ([`docs/log_provenance.md`](docs/log_provenance.md)) |
| `scripts/task2_selective.py` | The step-by-step understand prompt used only for messages that look complex, evaluated offline on the logged Task 2 outputs ([`docs/task2_selective.md`](docs/task2_selective.md)) |
| `scripts/task5_cache_workload.py` | The prefix cache under a cold start, a warm session and two residents whose turns interleave, with and without the cache ([`docs/task5_cache_workload.md`](docs/task5_cache_workload.md)) |
| `tests/` | Unit tests (pytest) for the deterministic parts and the turn flow, `task3_scenarios.json` (three extra Task 3 cases), `task4_retrieval_queries.json` (the Task 4(c) retrieval test set) and `task6_scenarios.json` (the Task 6 edge cases and follow-up scenarios); kept apart from the test plan for evaluation only: `task4_retrieval_holdout.json` (42 unseen retrieval queries), `memory_holdout.json` (memory edge cases), `unseen_nlu_turns.json` (44 unseen labelled turns for the understand step) and `unseen_cases.json` (11 unseen end-to-end conversations) |
| `test-data/` | Test plan, seed database, business rules, FAQ, fault profiles, test cases and their validator |
| `docs/` | Task write-ups, their generated evidence files and figures; `task3_must_include.json`, `task5_must_include.json`, `task6_must_include.json` and `task7_must_include.json` (the hand checks the reports read), `task7_ratings.json` (the 7(a) scores) and `task5_prices.json` (the list prices Task 5's cost estimate uses) |
| `docs/report/` | The report: `report.md`, printed to `report.pdf` by `scripts/build_report.py` |
| `logs/` | JSONL logs of the reported runs (unedited) |
| `runtime/` | Society database, memory and conversation state. Created on first run and not committed. |

## Setup

You need Python 3.11 or newer (3.13 was used).

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env    # optional: change the model, backend or fault profile
```

The default LLM is `Qwen/Qwen3-4B-Instruct-2507` (Apache-2.0), pinned to revision `cdbee75f`. It runs locally with Hugging Face transformers. The first run downloads about 8 GB into the Hugging Face cache. In the reported Task 1 run (Intel i9-11900K, 8 torch threads, float32, prefix cache on), one LLM call took 10-89 s (median 36 s), so an agent turn took 2-4 minutes. To use a hosted or Ollama model instead, set `SM_LLM_BACKEND=openai`, plus `SM_LLM_BASE_URL`, `SM_LLM_MODEL` and `SM_LLM_API_KEY` in `.env`.

Since Task 5 the prefix cache is on by default (`SM_LLM_PREFIX_CACHE=1`): a call reuses the part of its prompt it shares with the previous call of the same step. It left all 296 LLM outputs of the 46 core cases unchanged and cut their LLM time by 39% (median turn 116.5 s to 74.8 s on the Task 5 machine). Tasks 1 to 4 ran without it; set `SM_LLM_PREFIX_CACHE=0` to repeat them as they ran. On a CPU without bfloat16 instructions, such as the Intel i9-11900K that Task 5 used, set `SM_LLM_DTYPE=float32`: it was 1.7 times as fast there.

`SM_LLM_DEVICE` chooses where the model runs: `auto` (the default: the first CUDA GPU when there is one, else the CPU), `cpu`, `cuda` or `cuda:N`. The run header records the device the weights are actually on; float16 needs a GPU, and bfloat16 on a GPU needs bfloat16 support. Every reported run was on the CPU; the BITS Prayogshala runs (report Appendices A, F and G.9) were on an NVIDIA A40 GPU.

## Run

```bash
# Chat (frozen session date; type 'restart' to restart from saved state, 'quit' to exit)
python -m servicemate --resident R005 --date 2026-12-01T10:00 --trace

# Run test cases and log every step (unreliable back-end on: --profile P1_random)
python scripts/run_case.py FAQ-01 MS-01 FT-04 --log logs/dev_runs.jsonl

# Build lifecycle and pattern tables from a log
python scripts/lifecycle_report.py --log logs/dev_runs.jsonl --lifecycle MS-01 --patterns FAQ-01 MS-01

# Unit tests (no model needed) and the test-data validator, including a personal-data scan of a log
python -m pytest tests -q
python test-data/tests/validate_test_data.py --log logs/task1_runs.jsonl

# Re-render the architecture diagrams, the full one and the one-page version for the report (needs Node.js; if
# puppeteer cannot find its Chrome, add -p with a puppeteer config whose "executablePath" is a local Chrome or Edge)
npx -y @mermaid-js/mermaid-cli -i docs/figures/architecture.mmd -o docs/figures/architecture.png -b white -s 2
npx -y @mermaid-js/mermaid-cli -i docs/figures/architecture_report.mmd -o docs/figures/architecture_report.png -b white --size 1400 -s 2
```

`logs/dev_*.jsonl` files are ignored by git. The reported Task 1 evidence is `logs/task1_final_runs.jsonl`: the Task 1 cases run again on the final code. `logs/task1_runs.jsonl` is the first run, on the Task 1 version of the code; Task 2 replays its calls. The exact commands that produced both logs and their tables are in the Reproduce section of the [Task 1 design](docs/task1_design.md#reproduce). Do not append trial runs to either log.

## Task 2 experiments

The prompts in `prompts/` are the ones Task 2 chose: system prompt v2 and the v2 few-shot understand prompt. The [Task 2 write-up](docs/task2_prompting.md) explains the design and results; every table comes from [`docs/task2_evidence.md`](docs/task2_evidence.md), which `scripts/task2_report.py` builds from these logs:

| Log | What produced it |
|---|---|
| `logs/task2_nlu_<approach>.jsonl` | `task2_nlu_eval.py`: the understand step on the 146 labelled turns, one file per prompting approach (the step-by-step run was split over two processes, so it has a second file, `task2_nlu_step_by_step_2.jsonl`), plus `task2_nlu_temperature.jsonl` for sampling |
| `logs/task2_collect_runs.jsonl` | `run_case.py` on 22 more cases with the Task 1 prompts (`prompts/v1`): the planner and responder calls that are replayed |
| `logs/task2_replay.jsonl` | `task2_replay.py`: those calls replayed with the system prompt v1 or v2 and with other temperatures |
| `logs/task2_fix_check_runs.jsonl` | `run_case.py` on the five cases whose problems Task 2 fixed, with the final code and prompts |

```bash
# 2(b): one run per prompting approach (about 1 h each on the CPU used here)
python scripts/task2_nlu_eval.py --prompt prompts/variants/nlu_few_shot.md --tag few_shot --log logs/task2_nlu_few_shot.jsonl
python scripts/task2_nlu_eval.py --list    # every labelled turn with the dialogue state it is given, no LLM
# 2(a): replay the logged planner and responder calls with the new system prompt
python scripts/task2_replay.py --system prompts/system_prompt.md --tag sys_v2
# all Task 2 tables
python scripts/task2_report.py --out docs/task2_evidence.md
```

The complete list of commands, with the settings of each run, is in the Reproduce section of the [Task 2 write-up](docs/task2_prompting.md#reproduce). The scripts skip turns that are already in their log, so an interrupted run can be restarted with the same command.

## Task 3 experiments

The [Task 3 write-up](docs/task3_tools_react.md) explains the tools, the ReAct loop, the plan-once baseline (`--agent baseline`, [`servicemate/baseline.py`](servicemate/baseline.py)) and the failure handling; every table comes from [`docs/task3_evidence.md`](docs/task3_evidence.md), which `scripts/task3_report.py` builds from these logs. `run_case.py` logs the database diff of every case (`case_start`/`case_end`), and [`servicemate/case_eval.py`](servicemate/case_eval.py) checks each case run against its test case (test plan section 6).

| Log | What produced it |
|---|---|
| `logs/task3_before_runs.jsonl` | The Task 2 code on the 11 multi-step cases under P1, before the Task 3 changes |
| `logs/task3_react_runs.jsonl`, `logs/task3_baseline_runs.jsonl` | The ReAct agent and the plan-once baseline on the same cases and X3-03, under P1 |
| `logs/task3_failure_runs.jsonl`, `logs/task3_safety_runs.jsonl`, `logs/task3_scenario_runs.jsonl` | The FT cases (scripted faults), the safety cases (P1) and the move scenarios X3-01 and X3-02 |
| `logs/task3_fix_check_runs.jsonl`, `logs/task3_fix_check_baseline_runs.jsonl` | The cases that the two fixes made after the main runs can reach (X3-03, MS-06, BR-02), run again with the fixed code |

The one judgment made by hand, whether the replies of the multi-step cases contain their `must_include` facts, is recorded in [`docs/task3_must_include.json`](docs/task3_must_include.json); the report checks every entry against the logged runs.

```bash
python scripts/run_case.py MS-01 MS-04 --agent baseline --profile P1_random --log logs/dev_runs.jsonl
python scripts/run_case.py X3-01 --cases-file tests/task3_scenarios.json --log logs/dev_runs.jsonl
python scripts/task3_report.py --out docs/task3_evidence.md
```

The exact commands of the reported runs are in the Reproduce section of the [Task 3 write-up](docs/task3_tools_react.md#reproduce).

## Task 4 experiments

The [Task 4 write-up](docs/task4_memory.md) explains the conversation state, the short-term strategies ([`servicemate/short_term.py`](servicemate/short_term.py)), the long-term memory ([`servicemate/memory.py`](servicemate/memory.py)), the privacy rules and the context budget ([`servicemate/context.py`](servicemate/context.py)). Every table comes from [`docs/task4_evidence.md`](docs/task4_evidence.md), which `scripts/task4_report.py` builds from these logs (all under the clean profile P0):

| Log | What produced it |
|---|---|
| `logs/task4_journey_runs.jsonl` | The returning-resident journey RC-S1 to RC-S4 and PRIV-02 with the chosen design, one process per session (`--continue`), each on its own date |
| `logs/task4_stm_window_runs.jsonl`, `logs/task4_stm_full_runs.jsonl`, `logs/task4_stm_summary_runs.jsonl` | RC-S1 with the other short-term strategies (`SM_STM_STRATEGY`) |
| `logs/task4_budget_priority_runs.jsonl`, `logs/task4_budget_in_order_runs.jsonl` | RC-S1 with the context parts capped (`SM_CONTEXT_ALLOWANCE_TOKENS=250`), once per cut strategy (`SM_BUDGET_CUT_STRATEGY`) |
| `logs/task4_privacy_runs.jsonl` | PRIV-01, OOS-02, BR-04, MD-01 and FT-08 (privacy and conversation-state cases) |
| `logs/task4_prefill_benchmark.jsonl` | `task4_prefill_benchmark.py`: latency against prompt size |

```bash
# a journey: the first session, then each later session as a new process in the same runtime
SM_RUNTIME_DIR=runtime/journey python scripts/run_case.py RC-S1 --log logs/dev_runs.jsonl
SM_RUNTIME_DIR=runtime/journey python scripts/run_case.py RC-S2 --continue --log logs/dev_runs.jsonl
# another short-term strategy (window | full | notes | summary)
SM_STM_STRATEGY=summary python scripts/run_case.py RC-S1 --log logs/dev_runs.jsonl
python scripts/task4_report.py --out docs/task4_evidence.md
```

Without `--continue`, `run_case.py RC-S3` runs the whole chain RC-S1 to RC-S3 in one process, each session as a new `ConversationManager` on its own date. The exact commands of the reported runs are in the Reproduce section of the [Task 4 write-up](docs/task4_memory.md#reproduce).

## Task 5 experiments

The [Task 5 write-up](docs/task5_models_cost.md) compares two models, explains the prefix cache ([`servicemate/llm.py`](servicemate/llm.py): `PrefixCache`) and estimates the monthly cost. Every table comes from [`docs/task5_evidence.md`](docs/task5_evidence.md), which `scripts/task5_report.py` builds from these logs (all made on one machine, an Intel i9-11900K, in float32):

| Log | What produced it |
|---|---|
| `logs/task5_qwen4b_runs.jsonl` | The 46 core cases with Qwen3-4B-Instruct-2507 and no prefix cache (the system as Task 4 left it), profile P0 |
| `logs/task5_qwen4b_cache_runs.jsonl` | The same with the prefix cache |
| `logs/task5_qwen17b_cache_runs.jsonl` | The same with Qwen3-1.7B (thinking off) and the prefix cache |
| `logs/task5_repeats_runs.jsonl` | FAQ-01, MS-01 and OOS-01 three times per configuration, each repeat a fresh process |
| `logs/task5_p1_runs.jsonl` | Qwen3-4B with the prefix cache under 20% random tool faults (P1) on the 31 cases without a scripted fault plan, outside the journey |
| `logs/task5_dtype_benchmark.jsonl` | `task5_dtype_benchmark.py`: three logged calls in bfloat16 and in float32 |

The `must_include` facts of every reply were judged by hand; the judgments are in [`docs/task5_must_include.json`](docs/task5_must_include.json), and the report checks each one against the logged runs. The list prices of the cost estimate are in [`docs/task5_prices.json`](docs/task5_prices.json).

```bash
# the whole core suite in one process (resumes a stopped run); the returning-resident journey runs as one chain
SM_LLM_DTYPE=float32 SM_LLM_PREFIX_CACHE=0 python scripts/task5_suite.py --log logs/dev_runs.jsonl
# the second model
SM_LLM_MODEL=Qwen/Qwen3-1.7B SM_LLM_REVISION=70d244cc86ccca08cf5af4e1e306ecf908b1ad5e python scripts/task5_suite.py --log logs/dev_runs.jsonl
python scripts/task5_report.py --out docs/task5_evidence.md
```

The exact commands of the reported runs are in the Reproduce section of the [Task 5 write-up](docs/task5_models_cost.md#reproduce).

## Task 6 experiments

The [Task 6 write-up](docs/task6_challenge_improvement.md) explains the special challenge (an unreliable back-end: retries, circuit breaker, idempotency keys and, new in Task 6, the read-back of a change that got no reply, in [`servicemate/reliability.py`](servicemate/reliability.py)) and the own improvement (the follow-up of a failed request in the resident's next session, [`servicemate/follow_up.py`](servicemate/follow_up.py)). Every table comes from [`docs/task6_evidence.md`](docs/task6_evidence.md), which `scripts/task6_report.py` builds from these logs (all on the Task 5 machine, in float32, with the prefix cache):

| Log | What produced it |
|---|---|
| `logs/task6_e61_tool_layer.jsonl` | E6.1: `task6_tool_layer.py`, the reliability layer and the tools without the LLM, 3 seeds x 10,000 tasks per policy (`logs/task6_e61_repeat.jsonl`: the same once more, to show it repeats exactly) |
| `logs/task6_ft_runs.jsonl` | FT-01 to FT-10 (scripted faults) with the final code |
| `logs/task6_scenario_runs.jsonl` | The edge cases X6-01 to X6-03 and the follow-up chains: FT-03 then IMP-01 (with and without the follow-up, from the same saved state) and X6-06, X6-03 then X6-04, FT-06 then X6-05 (each later session a new process) |
| `logs/task6_e62_runs.jsonl` | E6.2: MS-01 to MS-06 under 20% random faults (P1), seeds 121 to 123, with retries and without (`SM_TOOL_RETRIES=0`) |

The `must_include` facts of the FT and scenario runs were judged by hand; the judgments are in [`docs/task6_must_include.json`](docs/task6_must_include.json), and the report checks each one against the logged runs.

```bash
python scripts/task6_tool_layer.py --log logs/dev_e61.jsonl            # E6.1, about a minute, no model needed
python scripts/run_case.py X6-01 X6-02 --cases-file tests/task6_scenarios.json --log logs/dev_runs.jsonl
# a follow-up: the first session, then the next one as a new process in the same runtime
SM_RUNTIME_DIR=runtime/followup python scripts/run_case.py FT-03 --log logs/dev_runs.jsonl
SM_RUNTIME_DIR=runtime/followup python scripts/run_case.py IMP-01 --continue --log logs/dev_runs.jsonl
# E6.2, one seed and arm
SM_FAULT_SEED=122 SM_TOOL_RETRIES=0 python scripts/run_case.py MS-01 MS-02 --profile P1_random --log logs/dev_runs.jsonl
python scripts/task6_report.py --out docs/task6_evidence.md
```

The exact commands of the reported runs are in the Reproduce section of the [Task 6 write-up](docs/task6_challenge_improvement.md#reproduce).

## Task 7: the final run and the report

The report is [`docs/report/report.md`](docs/report/report.md), printed to `docs/report/report.pdf`. The [Task 7 write-up](docs/task7_quality_failures.md) explains the final run, the response-quality evaluation (7(a)), the failure analysis (7(b)) and the evidence scenarios (7(c)). Every Task 7 number comes from [`docs/task7_evidence.md`](docs/task7_evidence.md), which `scripts/task7_report.py` builds from these files:

| File | What it holds |
|---|---|
| `logs/final_p1_runs.jsonl` | The final end-to-end run, the submitted log: the 46 core cases on the final code (after the checklist fixes below) under P1 (20% random faults, seed 121), in one process |
| `logs/final_p1_console.txt` | Its console output, quoted in the evidence appendix |
| `logs/final_p0_runs.jsonl`, `logs/final_p0_console.txt` | The same 46 cases on the same code without faults (P0): the regression baseline |
| `logs/final_p0_stopped_runs.jsonl`, `logs/final_p0_stopped_console.txt` | The first attempt at the P0 run, stopped after 23 cases when the hand check found replies cut at the token limit and a guard rejecting a correct rule (failure F9); kept as the "before" of that fix |
| `logs/final_pytest.xml` | The unit-test results on the final code (`pytest --junitxml`), read by `task7_report.py` |
| `logs/task7_final_runs.jsonl`, `logs/task7_final_console.txt` | The first final run, on the Task 6 code (`ade7d92eeac1`): the "before" of the reply fixes |
| `docs/task7_must_include.json` | The `must_include` facts judged by hand for the cases whose replies differ from an earlier judged run |
| `docs/task7_ratings.json` | The 7(a) scores of both raters, for the sample in `docs/task7_rating_packets.md` |
| `docs/task7_human_ratings/` | One sheet per team member, `biswarup_nandi.csv` and `subhendu_de.csv`, with the same 46 replies, each scored alone (checklist SM-02; written blank once, never overwritten); `task7_report.py` checks every rated row against the final log |
| `docs/final_regression.md` | The final regression on its own page (checklist SM-19): commands, unit tests, the personal-detail scan, both profiles per case |
| `tests/unseen_cases.json` | 11 unseen end-to-end conversations (checklist SM-16) in the format of the frozen test cases, written after the final runs and before any run of them; never used to change ServiceMate |
| `logs/unseen_p0_runs.jsonl`, `logs/unseen_p1_runs.jsonl` (and `_console.txt`) | Those conversations run once on the final code under P0 and once under P1 (seed 121); reported apart from the 46 core cases |
| `docs/unseen_must_include.json` | Their `must_include` facts judged by hand, in the format of `docs/task7_must_include.json` |

```bash
# the final runs (about 3 h each on the i9-11900K); stopped runs resume from the log
python -m pytest tests -q --junitxml logs/final_pytest.xml
SM_LLM_DTYPE=float32 SM_RUNTIME_DIR=runtime/final_p0 python scripts/task5_suite.py --profile P0_clean \
  --log logs/final_p0_runs.jsonl > logs/final_p0_console.txt 2>&1
SM_LLM_DTYPE=float32 SM_RUNTIME_DIR=runtime/final_p1 python scripts/task5_suite.py --profile P1_random \
  --log logs/final_p1_runs.jsonl > logs/final_p1_console.txt 2>&1
python test-data/tests/validate_test_data.py --log logs/final_p1_runs.jsonl   # no personal details in the log
# checklist SM-16: the 11 unseen conversations on the same code, under P0 and P1 (seed 121), about an hour each
UC="UC-01 UC-02 UC-03 UC-04 UC-05 UC-06 UC-07 UC-08 UC-09 UC-10 UC-11"
SM_LLM_DTYPE=float32 SM_RUNTIME_DIR=runtime/unseen_p0 python scripts/run_case.py $UC --cases-file tests/unseen_cases.json \
  --profile P0_clean --log logs/unseen_p0_runs.jsonl > logs/unseen_p0_console.txt 2>&1
SM_LLM_DTYPE=float32 SM_RUNTIME_DIR=runtime/unseen_p1 python scripts/run_case.py $UC --cases-file tests/unseen_cases.json \
  --profile P1_random --log logs/unseen_p1_runs.jsonl > logs/unseen_p1_console.txt 2>&1
python scripts/task7_report.py      # docs/task7_evidence.md, docs/final_regression.md and the rating packets
python scripts/log_provenance.py    # docs/log_provenance.md: each log and the commit whose code it ran
python scripts/build_report.py      # needs Chrome or Edge; prints the page count and the number check
```

`build_report.py` copies the appendix sections from the evidence files into `report.md` (between `<!-- include -->` markers), lists every number of the main body that is not in an evidence file, and fails if the main body is longer than 10 pages. Links in the PDF point to the files on GitHub at the branch or tag given by `--ref` (default `main`); the submitted PDF uses `--ref assignment-1`, the tag of the final version. `--doc` prints another Markdown file in the same style: `python scripts/build_report.py --doc docs/contribution_matrix.md --ref assignment-1` writes `docs/contribution_matrix.pdf`. `log_provenance.py` looks the run headers up in the git history of the repository it runs in; their commits predate this repository (top of this README), so `docs/log_provenance.md` was generated in the earlier history, and running the script here does not reproduce it.

The BITS Prayogshala check (report Appendices A, F and G.9) ran in a GPU lab session on the final code, with the lab's CUDA build of torch; each scenario is its own program run, and RC-S2 continues RC-S1's runtime in a new process:

```bash
pip install transformers==5.24.0 huggingface_hub==2.4.0 tokenizers==0.23.3 safetensors==0.8.0 python-dotenv==1.2.4 requests==2.34.2 pytest
python test-data/tests/validate_test_data.py && python -m pytest tests -q
export SM_LLM_DTYPE=float32 SM_LLM_DEVICE=cuda
SM_RUNTIME_DIR=runtime/pg_c1 python scripts/run_case.py MS-01 --profile P1_random --log logs/prayogshala_runs.jsonl
SM_RUNTIME_DIR=runtime/pg_c3 python scripts/run_case.py FT-04 --profile P1_random --log logs/prayogshala_runs.jsonl
SM_RUNTIME_DIR=runtime/pg_journey python scripts/run_case.py RC-S1 --log logs/prayogshala_runs.jsonl
SM_RUNTIME_DIR=runtime/pg_journey python scripts/run_case.py RC-S2 --continue --log logs/prayogshala_runs.jsonl
# checklist SM-22: the 46 core cases on the GPU, the twin of the CPU run logs/final_p0_runs.jsonl
SM_LLM_DEVICE=auto SM_RUNTIME_DIR=runtime/gpu_p0 python scripts/task5_suite.py --profile P0_clean \
  --log logs/prayogshala_p0_runs.jsonl 2>&1 | tee logs/prayogshala_p0_console.txt
python scripts/task5_gpu_report.py   # docs/task5_gpu_evidence.md: GPU against CPU, speed and quality
```

The console output of the four scenario runs is in `logs/prayogshala_console.txt`, and that of the suite in `logs/prayogshala_p0_console.txt`.

## After Task 7: the improvement checklist

An examiner-style review listed issues SM-01 to SM-24. What was done for each, its status and the evidence are in the report (section 7, and Table G.1 in Appendix G) and in these files:

| Issues | What changed | Evidence |
|---|---|---|
| SM-10 to SM-13: reply facts and wrong statements | Tool summaries with IDs, fees, cancel-by times, next visits and how to pay; required facts checked in code; four new reply guards; questions code asks; confirmations name the flat and the total. SM-13's aims (98% of the facts, 95% of the cases passing every check) are not met, at 171 of 176 and 42 of 46; the final system was kept unchanged by decision, for the reasons in report Appendix G.10 | [`docs/task3_tools_react.md`](docs/task3_tools_react.md#known-limits), the final runs above |
| SM-02: two team members rate the 7(a) sample | A sheet per member (Biswarup Nandi, Subhendu De), each row checked against the final log; their means, agreement, low scores and disagreements are added to the evidence once both are filled in (below) | [`docs/task7_human_ratings/`](docs/task7_human_ratings), [`docs/task7_evidence.md`](docs/task7_evidence.md#7a-response-quality) |
| SM-19: a full regression on the final code | The 46 core cases under P0 and P1 | `logs/final_p0_runs.jsonl`, `logs/final_p1_runs.jsonl`, [`docs/final_regression.md`](docs/final_regression.md) |
| SM-14, SM-15: understanding | Selective step-by-step evaluated offline; 44 unseen labelled turns run with both prompts. SM-14's 85% is reached on the unseen multi-request turns (selective 12 of 14, step-by-step 13 of 14), not on the frozen ones (10 and 11 of 18); not switched on, by decision (report Appendix G.10). SM-15's 95% is not reached either (at best 13 of 15 frozen and 8 of 10 unseen missing-detail turns); the same decision | [`docs/task2_selective.md`](docs/task2_selective.md), `logs/unseen_nlu_runs.jsonl` |
| SM-16: tuning to known cases | Every unseen set reported apart: the 44 understand turns, the 42 retrieval queries and memory scenarios, and 11 end-to-end conversations run on the final code under P0 and P1. The conversations do worse than the core cases (8 of 11 pass all automatic checks, 23 of 28 facts met; core 46 of 46 and 171 of 176), all three failures in the understand step; nothing was changed because of them (report section 8 and Appendix G.8) | [`docs/task7_evidence.md`](docs/task7_evidence.md#unseen-conversations-checklist-sm-16), [`tests/unseen_cases.json`](tests/unseen_cases.json), [`docs/unseen_must_include.json`](docs/unseen_must_include.json) |
| SM-17, SM-18: memory | 42 unseen retrieval queries; memory edge-case scenarios as tests | [`docs/task4_memory.md`](docs/task4_memory.md), [`tests/memory_holdout.json`](tests/memory_holdout.json) |
| SM-20: reproducibility | Every log mapped to its commit | [`docs/log_provenance.md`](docs/log_provenance.md) |
| SM-21 to SM-24: model and cost | Explicit device; the 46 core cases on a BITS Prayogshala GPU next to the CPU run (SM-22); cache workloads; cost from the final logs | [`.env.example`](.env.example), [`docs/task5_gpu_evidence.md`](docs/task5_gpu_evidence.md), [`docs/task5_cache_workload.md`](docs/task5_cache_workload.md), [`docs/task7_evidence.md`](docs/task7_evidence.md) |
| SM-04: Prayogshala | In a Prayogshala GPU lab session on the final code: the test-data validator, the unit tests, and the three required scenarios with the model on the GPU; the reported runs stay local | report Appendices A and F, `logs/prayogshala_runs.jsonl`, [`docs/figures/prayogshala/`](docs/figures/prayogshala/) |
| SM-06 to SM-09: submission | Demo video recorded and linked on the report's first page; contribution matrix filled in (report Table 9.1) except the review links; the rest is for the team (below) | [`docs/demo_plan.md`](docs/demo_plan.md), [`docs/contribution_matrix.md`](docs/contribution_matrix.md) |

## Submission checklist (team)

- [ ] Checklist SM-02: Biswarup Nandi and Subhendu De each score the 46 replies in their own sheet (`docs/task7_human_ratings/biswarup_nandi.csv`, `subhendu_de.csv`): four scores from 1 to 5 per row and a reason for any score below 5, from the rubric ([`docs/task7_quality_failures.md`](docs/task7_quality_failures.md#the-rubric)) and the packet with the same item ID ([`docs/task7_rating_packets.md`](docs/task7_rating_packets.md)), without looking at the other's sheet or the AI raters' scores until both are done; save as CSV UTF-8 and commit it from your own account. Then run `python scripts/task7_report.py` and `python scripts/build_report.py`, and update the report's text on the raters (sections 7(a) and 8, and SM-02 in Table G.1).
- [ ] Contribution matrix (report section 9, Table 9.1): each row links the member's own commit in this repository and gives their share of the video ([`docs/contribution_matrix.md`](docs/contribution_matrix.md)); still to add: each member's review link. No commit is attributed to anyone who did not make it.
- [x] Record the demo video ([`docs/demo_plan.md`](docs/demo_plan.md)) and put its link, [Group121.mp4](https://wilpbitspilaniacin0-my.sharepoint.com/:v:/g/personal/2025aa05132_wilp_bits-pilani_ac_in/IQAd2H5WjgxdRKKUd0OSKYVcAQVo4L91qL1q-HMCmJ7OPbg?e=dJYNww), on the report's first page.
- [ ] Give faculty access to the video and check that the link opens for someone outside the team.
- [ ] Add each member's own use of AI to the AI-assistance statement (report section 9, which states Copilot's part from the session history) and check the names and BITS IDs on the first page.
- [x] Capture BITS Prayogshala screenshots into `docs/figures/prayogshala/` (report Appendix F: the lab session, the environment, the validator and the unit tests; Appendix A, Figures A.2 to A.4: the three required scenarios on the lab's GPU).
- [x] Tag the final version `assignment-1` and push the tag; print `report.pdf` and `docs/contribution_matrix.pdf` with `--ref assignment-1`, so their links point to the tag; package `2025AA05132_V14_MP1.zip` with `report.pdf`, `contribution_matrix.pdf` and a copy of the repository at the tag.
- [ ] Upload the ZIP on the LMS portal. The repository is public, so faculty have access.

Residents R001 to R006 and their test roles are listed in the [test plan](test-data/docs/test_plan.md).
