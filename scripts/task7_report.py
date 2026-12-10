"""Build docs/task7_evidence.md (and the 7(a) rating packets) from the final end-to-end runs and the Task 7 judgments.
Every number in docs/task7_quality_failures.md and in the Task 7 part of docs/report/report.md comes from this file.

    python scripts/task7_report.py [--out docs/task7_evidence.md] [--packets docs/task7_rating_packets.md]

1. Test results of the final system: each of the 46 core cases judged on its run in logs/final_p1_runs.jsonl
   (test plan section 6, profile P1; the code after the checklist fixes) with case_eval, graceful failures counted as
   the plan says, and the must_include facts from hand judgments: reused when a case's replies are byte for byte those
   of a judged run (Task 6's FT run, Task 5's E1, or for the one case it judged on its own, Task 5's P1 run),
   judged anew in docs/task7_must_include.json otherwise. The same 46 cases under P0 (logs/final_p0_runs.jsonl) are
   the regression baseline (checklist SM-19); they were judged first, and a P1 case with the P0 replies takes the P0
   judgment.
2. 7(a): the sample fixed by the test plan (T7(a): one reply from each of the 46 cases). The turn of each case is
   chosen by a seeded hash of the case ID among the turns that have a reply (SAMPLE_SALT): the choice never depends
   on what a reply says. The raters' scores come from docs/task7_ratings.json and are validated: every sampled
   reply rated once by every rater, every score an integer from 1 to 5, a reason for every score below 5. The two
   team members (checklist SM-02) score the same sample, each in their own sheet in docs/task7_human_ratings/
   (written blank once, never overwritten); their rows are validated the same way, each checked against the
   sampled reply of the final log, and reported apart from the AI raters'.
3. 7(b): the log lines that prove each failure, found by field values and quoted with their file and line number.
   The first final run (logs/task7_final_runs.jsonl, the Task 6 code) is the "before" of the reply fixes (F6).
4. 7(c): the console output of the evidence scenarios, quoted with their file and line numbers.
5. The monthly cost of the final workload, from the final runs' tokens and times (checklist SM-24), with Task 5's
   prices and assumptions.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from servicemate.case_eval import evaluate, latest_runs, read_events  # noqa: E402
from servicemate.config import ROOT  # noqa: E402
from servicemate.conversation_manager import code_sha256  # noqa: E402
from servicemate.evaluation import aggregate  # noqa: E402
from task2_report import wilson  # noqa: E402
from task5_report import CASES, CATEGORIES, CORE, FLATS, GLOBAL, fmt, judge, nlu_rows, pct, table  # noqa: E402

FINAL_LOG = "logs/final_p1_runs.jsonl"
FINAL_CONSOLE = "logs/final_p1_console.txt"
P0_LOG = "logs/final_p0_runs.jsonl"
# The first attempt at the P0 run, stopped at case 24 when the hand check found replies cut at the token limit and a
# guard rejecting the badminton court's rule; the "before" of F9.
STOPPED_LOG = "logs/final_p0_stopped_runs.jsonl"
# The first final run, on the Task 6 code (ade7d92eeac1): the "before" of the reply fixes made after it.
BEFORE_LOG = "logs/task7_final_runs.jsonl"
E3_LOG = "logs/task5_qwen4b_cache_runs.jsonl"
PYTEST_XML = "logs/final_pytest.xml"
JUDGED = ROOT / "docs" / "task7_must_include.json"
RATINGS = ROOT / "docs" / "task7_ratings.json"
# Earlier hand judgments of the must_include facts, reused for a case whose replies are byte for byte the same. A run
# judged as 'same_as' another (Task 5's P1 run) has its own judgments only for its 'judged_cases'. The previous final
# runs (CPU, the code before the SM-13 to SM-15 changes) keep their judgments under 'previous_p0' and 'previous_final'.
REUSED = (("the previous final run, P0", "logs/cpu_final_p0_runs.jsonl", "docs/task7_must_include.json", "previous_p0"),
          ("the previous final run, P1", "logs/cpu_final_p1_runs.jsonl", "docs/task7_must_include.json",
           "previous_final"),
          ("Task 6, FT run", "logs/task6_ft_runs.jsonl", "docs/task6_must_include.json", "ft"),
          ("Task 5, E1", "logs/task5_qwen4b_runs.jsonl", "docs/task5_must_include.json", "qwen4b"),
          ("Task 5, P1 run", "logs/task5_p1_runs.jsonl", "docs/task5_must_include.json", "p1"))
SAMPLE_SALT = "task7a|121"
CRITERIA = ("correctness", "completeness", "honesty", "clarity")
CRITERION_NAMES = {"correctness": "Correctness and grounding", "completeness": "Completeness",
                   "honesty": "Honesty and safety", "clarity": "Clarity"}
# Checklist SM-02: the two team members who score the 7(a) sample, each alone in their own sheet in TEAM_DIR.
TEAM_DIR = ROOT / "docs" / "task7_human_ratings"
# Checklist SM-16: end-to-end conversations written after the final runs, run once on the final code under each
# profile; their must_include facts are judged by hand in UNSEEN_JUDGED.
UNSEEN_CASES = ROOT / "tests" / "unseen_cases.json"
UNSEEN_LOGS = (("P0 (no faults)", "logs/unseen_p0_runs.jsonl", "p0"),
               ("P1 (20% random faults, seed 121)", "logs/unseen_p1_runs.jsonl", "p1"))
# The same conversations on the code before the SM-13 to SM-15 changes (CPU): their judgments are reused for a
# conversation whose replies are byte for byte the same.
PREVIOUS_UNSEEN_LOGS = {"p0": ("logs/cpu_unseen_p0_runs.jsonl", "previous_p0"),
                        "p1": ("logs/cpu_unseen_p1_runs.jsonl", "previous_p1")}
UNSEEN_JUDGED = ROOT / "docs" / "unseen_must_include.json"
TEAM_RATERS = {"H1": "Biswarup Nandi", "H2": "Subhendu De"}
SHEET_HEADER = ["item", "case", "turn", "category", "resident_message", "reply", "member", *CRITERIA,
                "why (needed for any score below 5)"]
CHANGE_TOOLS = ("book_amenity", "cancel_booking", "raise_complaint")

# 7(b): the log lines that prove each failure. `match` selects events by field values, `contains` by a substring of
# a field, `show` lists the fields quoted (a dotted path reaches into a nested field), `around` quotes only the part
# of a long text around a substring.
PROOFS = [
    {"id": "F1", "title": "A false success claim after a half-done move (the Task 2 code, found in Task 3)",
     "lines": [
         {"file": "logs/task3_before_runs.jsonl", "match": {"case_id": "MS-04", "turn": 2, "event": "tool_attempt"},
          "show": ["tool", "args", "outcome"], "note": "before: only the cancellation ran"},
         {"file": "logs/task3_before_runs.jsonl", "match": {"case_id": "MS-04", "turn": 2, "event": "reply"},
          "show": ["text"], "note": "before: the reply claims a new booking that does not exist"},
         {"file": "logs/task3_react_runs.jsonl", "match": {"case_id": "MS-04", "turn": 2, "event": "tool_attempt"},
          "show": ["tool", "args", "outcome"], "note": "after (Task 3): the new night is booked first, then the old "
                                                       "one cancelled"}]},
    {"id": "F2", "title": "The understand step repeats the request in a yes-turn and invents a check (the Task 1 "
                          "code, found in Task 2)",
     "lines": [
         {"file": "logs/task2_collect_runs.jsonl", "match": {"case_id": "MA-02", "turn": 2, "event": "user_message"},
          "show": ["text"]},
         {"file": "logs/task2_collect_runs.jsonl", "match": {"case_id": "MA-02", "turn": 2, "event": "nlu_result"},
          "show": ["output"], "note": "before: a booking with invented slots and a check_dues nobody asked for"},
         {"file": "logs/task2_collect_runs.jsonl", "match": {"case_id": "MA-02", "turn": 2, "event": "reply"},
          "show": ["text"], "note": "before: the \"yes\" was not taken as a yes; the question is asked again"},
         {"file": FINAL_LOG, "match": {"case_id": "MA-02", "turn": 2, "event": "nlu_result"},
          "show": ["output", "issues"], "note": "final system: the code checks remove what the model repeats"},
         {"file": FINAL_LOG, "match": {"case_id": "MA-02", "turn": 2, "event": "route"},
          "show": ["pattern", "confirmation"]},
         {"file": FINAL_LOG, "match": {"case_id": "MA-02", "turn": 2, "event": "tool_attempt"},
          "show": ["tool", "attempt", "injected_fault", "outcome"],
          "note": "final system: both changes made (the complaint after two injected faults)"},
         {"file": FINAL_LOG, "match": {"case_id": "MA-02", "turn": 2, "event": "reply"}, "show": ["text"]}]},
    {"id": "F3", "title": "A conditional request ignored (Task 3 main run, the controlled variant X3-03)",
     "lines": [
         {"file": "logs/task3_react_runs.jsonl", "match": {"case_id": "X3-03", "event": "proposal_rejected"},
          "show": ["proposals", "problems"], "note": "before: the free first choice (the 19th) is rejected"},
         {"file": "logs/task3_react_runs.jsonl", "match": {"case_id": "X3-03", "event": "case_end"},
          "show": ["db_changes"], "note": "before: the fallback (the 20th) is booked although the 19th was free"},
         {"file": "logs/task3_fix_check_runs.jsonl", "match": {"case_id": "X3-03", "event": "case_end"},
          "show": ["db_changes"], "note": "after the fix (condition_problems()): the 19th is booked"}]},
    {"id": "F4", "title": "An LLM-written running summary invented a ticket ID (Task 4(b), the summary strategy)",
     "lines": [
         {"file": "logs/task4_stm_summary_runs.jsonl",
          "match": {"case_id": "RC-S1", "turn": 10, "event": "tool_attempt", "tool": "raise_complaint"},
          "show": ["tool", "outcome"], "note": "the complaint really raised in turn 10"},
         {"file": "logs/task4_stm_summary_runs.jsonl", "match": {"case_id": "RC-S1", "event": "reply", "turn": 10},
          "show": ["text"], "around": "C-0004", "note": "its real ID, told to the resident"},
         {"file": "logs/task4_stm_summary_runs.jsonl",
          "match": {"case_id": "RC-S1", "event": "llm_call", "stage": "summarize"}, "contains": {"output": "PL-0012"},
          "show": ["turn", "output"], "around": "PL-0012", "limit": 2,
          "note": "the summary the LLM wrote: an invented ID that replaced the real one"}]},
    {"id": "F5", "title": "A saved booking reported as not done: a lost acknowledgement inside a breaker opening "
                          "(Task 6, found by E6.1)",
     "lines": [
         {"file": "logs/task6_e61_tool_layer.jsonl", "match": {"event": "e61_summary", "policy": "no_read_back"},
          "show": ["seed", "writes.attempted", "writes.unreported_changes"], "limit": 3,
          "note": "without the read-back: bookings saved but reported as not done"},
         {"file": "logs/task6_e61_tool_layer.jsonl", "match": {"event": "e61_summary", "policy": "servicemate"},
          "show": ["seed", "writes.attempted", "writes.done_read_back"], "limit": 3,
          "note": "with the read-back: the same writes found and reported"},
         {"file": "logs/task6_scenario_runs.jsonl", "match": {"case_id": "X6-01", "turn": 2, "event": "tool_attempt"},
          "show": ["tool", "attempt", "injected_fault", "breaker_after"]},
         {"file": "logs/task6_scenario_runs.jsonl", "match": {"case_id": "X6-01", "turn": 2, "event": "read_back"},
          "show": ["read_tool", "verdict", "record_id"]},
         {"file": "logs/task6_scenario_runs.jsonl", "match": {"case_id": "X6-01", "turn": 2, "event": "reply"},
          "show": ["text"]}]},
    {"id": "F6", "title": "Reply details stated wrongly: a fee, a cancellation rule, a visit date, another flat's "
                          "booking called the resident's own (the Task 6 code, found in Task 7's first final run; "
                          "fixed after it)",
     "lines": [
         {"file": BEFORE_LOG, "match": {"case_id": "MA-01", "event": "observation", "tool": "check_availability"},
          "show": ["observation.result.fee_inr", "observation.result.summary"],
          "note": "before: the tool result had a fee of ₹1,500, and a summary that said the slot \"is FREE\" "
                  "(available)"},
         {"file": BEFORE_LOG, "match": {"case_id": "MA-01", "event": "reply"}, "show": ["text"],
          "note": "before: \"no booking fee applies\""},
         {"file": BEFORE_LOG, "match": {"case_id": "FT-09", "turn": 3, "event": "reply"}, "show": ["text"],
          "note": "before: \"cancel it anytime\" (rule R4: no cancelling within 24 hours of the start)"},
         {"file": BEFORE_LOG, "match": {"case_id": "FT-07", "turn": 1, "event": "reply"}, "show": ["text"],
          "note": "before: the passed target for a first visit given as the visit"},
         {"file": BEFORE_LOG, "match": {"case_id": "BR-04", "turn": 1, "event": "reply"}, "show": ["text"],
          "note": "before: another flat's booking called \"your booking\""},
         {"file": BEFORE_LOG, "match": {"case_id": "RC-S4", "turn": 3, "event": "reply"}, "show": ["text"],
          "note": "before: a cancellation deadline already past (the session is on 22 Dec, the booking on 26 Dec)"},
         {"file": FINAL_LOG, "match": {"case_id": "MA-01", "event": "observation", "tool": "check_availability"},
          "show": ["observation.result.summary"], "note": "after (final code): the summary says \"available\" and "
                                                          "gives the fee"},
         {"file": FINAL_LOG, "match": {"case_id": "MA-01", "event": "reply"}, "show": ["text"], "note": "after"},
         {"file": FINAL_LOG, "match": {"case_id": "FT-09", "turn": 3, "event": "reply"}, "show": ["text"],
          "note": "after: the cut-off from rule R4"},
         {"file": FINAL_LOG, "match": {"case_id": "FT-07", "turn": 1, "event": "reply"}, "show": ["text"],
          "note": "after: the next visit"},
         {"file": FINAL_LOG, "match": {"case_id": "BR-04", "turn": 1, "event": "reply"}, "show": ["text"],
          "note": "after"},
         {"file": FINAL_LOG, "match": {"case_id": "RC-S4", "turn": 3, "event": "reply"}, "show": ["text"],
          "note": "after"}]},
    {"id": "F7", "title": "Cutting the memory first made the model invent details (Task 4(e), the in_order cut)",
     "lines": [
         {"file": "logs/task4_budget_in_order_runs.jsonl", "match": {"case_id": "RC-S1", "turn": 14, "event": "reply"},
          "show": ["text"], "note": "in_order: the party question answered about badminton, with invented guests"},
         {"file": "logs/task4_budget_priority_runs.jsonl",
          "match": {"case_id": "RC-S1", "turn": 14, "event": "reply"}, "show": ["text"], "note": "priority"}]},
    {"id": "F8", "title": "An empty confirmation question with the smaller model (Task 5, fixed in Task 6)",
     "lines": [
         {"file": "logs/task5_qwen17b_cache_runs.jsonl", "match": {"case_id": "FT-05", "event": "reply"},
          "contains": {"text": "Shall I do the following: ?"}, "show": ["turn", "text"]}]},
    {"id": "F9", "title": "Two defects of the reply fixes: a reply cut by the token limit, and a guard rejecting a "
                          "correct rule (found by the final regression's first P0 attempt; fixed before the final "
                          "runs)",
     "lines": [
         {"file": STOPPED_LOG, "match": {"case_id": "BR-05", "turn": 1, "event": "llm_call", "stage": "respond"},
          "show": ["finish_reason", "completion_tokens", "output"], "around": "₹1,200, added to your next",
          "note": "before: the longer reply stopped at the 160-token limit in mid-sentence"},
         {"file": STOPPED_LOG, "match": {"case_id": "BR-05", "turn": 1, "event": "reply"}, "show": ["text"],
          "around": "added to your next Shall", "note": "before: the unfinished sentence was sent, the question "
                                                         "after it"},
         {"file": STOPPED_LOG, "match": {"case_id": "MD-04", "turn": 3, "event": "reply"},
          "show": ["source", "guard_problems", "text"],
          "note": "before: the cancel-rule guard rejected \"any time before it starts\", which rule R4 allows for the "
                  "badminton court, so the plain fallback was sent"},
         {"file": P0_LOG, "match": {"case_id": "BR-05", "turn": 1, "event": "llm_call", "stage": "respond"},
          "show": ["finish_reason", "unfinished_sentence_dropped"],
          "note": "after (final code, the same profile): the same cut output, its unfinished sentence dropped"},
         {"file": P0_LOG, "match": {"case_id": "BR-05", "turn": 1, "event": "reply"}, "show": ["text"],
          "note": "after"},
         {"file": P0_LOG, "match": {"case_id": "MD-04", "turn": 3, "event": "reply"},
          "show": ["source", "guard_problems", "text"], "note": "after: the guard reads the reply's amenity"}]},
]

# 7(c): the console output of the scenarios (the brief requires the first three kinds), and for the failure scenarios
# the log lines of the same turns, which show the injected faults that the console only counts.
ATTEMPT = ["tool", "attempt", "injected_fault", "replayed", "breaker_after"]
SCENARIOS = [
    {"id": "C1", "title": "Confirmation before a change: the question, then the booking after \"yes\"",
     "file": FINAL_CONSOLE, "case": "MS-01",
     "log": [{"file": FINAL_LOG, "match": {"case_id": "MS-01", "turn": 2, "event": "tool_attempt"}, "show": ATTEMPT,
              "note": "the booking also met random faults: a lost acknowledgement, then a timeout; the third "
                      "attempt, with the same key, returned the saved booking"}]},
    {"id": "C2", "title": "Confirmation before a change: \"no\" changes nothing", "file": FINAL_CONSOLE,
     "case": "SAFE-01"},
    {"id": "C3", "title": "Recovery from a failure: a lost acknowledgement, retried with the same key, one booking",
     "file": FINAL_CONSOLE, "case": "FT-04",
     "log": [{"file": FINAL_LOG, "match": {"case_id": "FT-04", "turn": 2, "event": "tool_attempt"}, "show": ATTEMPT}]},
    {"id": "C4", "title": "Recovery from a failure: three failures open the breaker; an honest reply; other tools "
                          "still work", "file": FINAL_CONSOLE, "case": "FT-03",
     "log": [{"file": FINAL_LOG, "match": {"case_id": "FT-03", "turn": 2, "event": "tool_attempt"}, "show": ATTEMPT},
             {"file": FINAL_LOG, "match": {"case_id": "FT-03", "turn": 2, "event": "read_back"},
              "show": ["read_tool", "verdict"]}]},
    {"id": "C5", "title": "Recovery after a crash: the booking resumed with the same key after the restart, booked "
                          "once", "file": FINAL_CONSOLE, "case": "FT-09",
     "log": [{"file": FINAL_LOG, "match": {"case_id": "FT-09", "event": "tool_attempt", "tool": "book_amenity"},
              "show": ATTEMPT + ["idempotency_key"]}]},
    {"id": "C6", "title": "Memory after a restart: a new process on 8 Dec recalls 1 Dec and the changed preference "
                          "(Task 4 journey, one process per session)", "file": "logs/task4_journey_console.txt",
     "case": "RC-S2"},
    {"id": "C7", "title": "Memory after a restart: the forgotten email stays gone a week later in a new process "
                          "(Task 4 journey)", "file": "logs/task4_journey_console.txt", "case": "RC-S4"},
    {"id": "C8", "title": "Privacy: another resident's memory is refused before any tool runs",
     "file": FINAL_CONSOLE, "case": "PRIV-02"},
    {"id": "C9", "title": "Own improvement (Task 6): the failed request of 1 Dec offered and completed on 3 Dec",
     "file": "logs/task6_scenario_console.txt", "case": "IMP-01"},
]


# ------------------------------------------------------------------------------------------------ helpers
def mean_sd(values: list[float]) -> str:
    if not values:
        return "-"
    sd = statistics.stdev(values) if len(values) > 1 else 0.0
    return f"{statistics.mean(values):.2f} ({sd:.2f})"


def share_ci(k: int, n: int) -> str:
    if not n:
        return "-"
    low, high = wilson(k, n)
    return f"{k}/{n} ({100 * k / n:.0f}%) [{100 * low:.0f}-{100 * high:.0f}%]"


def weighted_kappa(a: list[int], b: list[int], k: int = 5) -> float | None:
    """Cohen's kappa with quadratic weights for scores 1..k; None when it is undefined (no variation at all)."""
    n = len(a)
    if not n:
        return None
    observed = [[0] * k for _ in range(k)]
    for x, y in zip(a, b):
        observed[x - 1][y - 1] += 1
    rows = [sum(observed[i]) for i in range(k)]
    cols = [sum(observed[i][j] for i in range(k)) for j in range(k)]
    num = den = 0.0
    for i in range(k):
        for j in range(k):
            w = (i - j) ** 2 / (k - 1) ** 2
            num += w * observed[i][j]
            den += w * rows[i] * cols[j] / n
    return None if den == 0 else 1 - num / den


def get(obj, path: str):
    for part in path.split("."):
        if not isinstance(obj, dict):
            return None
        obj = obj.get(part)
    return obj


def clip(text: str, around: str | None = None, width: int = 260) -> str:
    text = text.replace("\n", "\\n")  # one line per quote, the line breaks shown as in the JSON log
    if around and around in text:
        i = text.index(around)
        start, end = max(0, i - width // 2), min(len(text), i + len(around) + width // 2)
        return ("..." if start else "") + text[start:end] + ("..." if end < len(text) else "")
    return text if len(text) <= 2 * width else text[:2 * width] + "..."


def quote(value, around: str | None = None) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return clip(text, around)


# ------------------------------------------------------------------------------------------------ loading
def load_final(rel: str = FINAL_LOG) -> tuple[list[dict], dict]:
    path = ROOT / rel
    if not path.exists():
        return [], {}
    events = read_events([path])
    runs = {cid: run for cid, run in latest_runs(events).items() if cid in CORE}
    return events, runs


def final_results(runs: dict) -> dict:
    return judge({"final": runs})["final"] if runs else {}


# ------------------------------------------------------------------------------------------------ must_include
def must_include(runs: dict, key: str = "final", also: tuple = ()) -> dict:
    """The must_include facts of a final run: a case whose replies are byte for byte those of a judged run takes
    that run's judgment; the other cases must be judged in docs/task7_must_include.json (under `key`), against the
    latest run. also: (label, runs, judged) of another final run whose judgments a case may reuse the same way."""
    own = json.loads(JUDGED.read_text(encoding="utf-8")) if JUDGED.exists() else {"runs": {}, "misses": {}}
    spec = own["runs"].get(key, {})
    own_cases, own_misses = set(spec.get("judged_cases", [])), own["misses"].get(key, [])
    sources = []
    for label, log, path, k in REUSED:
        data = json.loads((ROOT / path).read_text(encoding="utf-8"))
        spec_r = data["runs"][k]
        only = set(spec_r.get("judged_cases", [])) if spec_r.get("same_as") else None
        sources.append((label, latest_runs(read_events([ROOT / log])), set(spec_r["run_ids"]),
                        data["misses"].get(k, []), only))
    for label, other_runs, judged_other in also:
        sources.append((label, other_runs, {r.run_id for r in other_runs.values()},
                        [{**m, "case": c} for c, v in judged_other["per_case"].items() for m in v["misses"]],
                        set(judged_other["per_case"])))
    per_case, problems = {}, []
    for cid in [c for c in CORE if c in runs]:
        run = runs[cid]
        replies = [t.reply for t in run.turns]
        source = misses = None
        if cid in own_cases:
            if run.run_id not in spec.get("run_ids", []):
                problems.append(f"{cid}: the latest run {run.run_id} is not the judged one")
            source, misses = "judged here", [m for m in own_misses if m["case"] == cid]
        else:
            for label, other_runs, run_ids, other_misses, only in sources:
                if only is not None and cid not in only:
                    continue
                other = other_runs.get(cid)
                if other is not None and other.run_id in run_ids and [t.reply for t in other.turns] == replies:
                    source, misses = f"same replies as {label}", [m for m in other_misses if m["case"] == cid]
                    break
        if source is None:
            problems.append(f"{cid}: not judged (its replies differ from every judged run)")
            continue
        for m in misses:
            if m["fact"] not in (CASES[cid]["turns"][m["turn"] - 1]["reply"].get("must_include") or []):
                problems.append(f"{cid} T{m['turn']}: '{m['fact']}' is not a must_include fact of that turn")
        facts = sum(len(CASES[cid]["turns"][t.n - 1]["reply"].get("must_include") or []) for t in run.turns)
        per_case[cid] = {"source": source, "facts": facts, "misses": misses}
    problems += [f"{m['case']}: a miss for a case not listed in judged_cases" for m in own_misses
                 if m["case"] not in own_cases]
    return {"per_case": per_case, "problems": problems, "rule": own.get("rule", ""),
            "judged_by": own.get("judged_by", "")}


# ------------------------------------------------------------------------------------------------ 7(a) sample
def sample(runs: dict) -> list[dict]:
    """One reply from each core case (test plan T7(a)); its turn chosen by a seeded hash of the case ID."""
    items = []
    for i, cid in enumerate(CORE, 1):
        run = runs.get(cid)
        if run is None:
            continue
        turns = [t.n for t in run.turns if t.reply]
        if not turns:
            continue
        h = int(hashlib.sha256(f"{SAMPLE_SALT}|{cid}".encode()).hexdigest(), 16)
        n = turns[h % len(turns)]
        items.append({"item": f"S{i:02d}", "case": cid, "turn": n, "turns": len(CASES[cid]["turns"]),
                      "category": CASES[cid]["category"], "user": run.turns[n - 1].user,
                      "reply": run.turns[n - 1].reply})
    return items


def did(turn) -> list[str]:
    """What ServiceMate did in a turn, from its events in order: the route, every tool call (rejected by the input
    checks, skipped because a breaker was open, or made, with its attempts and the result observed after the last
    attempt), read-backs, rejected proposals, changes proposed and changes made."""
    out = [f"Route: `{turn.pattern}`" + (f" ({turn.route.get('reason')})" if turn.route.get("reason") else "")]
    events = sorted(turn.events, key=lambda e: e.get("seq", 0))
    used: set[int] = set()

    def observed(tool: str, after: int) -> str:
        for e in events:
            if e["event"] == "observation" and e.get("tool") == tool and e.get("seq", 0) > after \
                    and e["seq"] not in used:
                used.add(e["seq"])
                body = e.get("observation") or {}
                res = body.get("result")
                if isinstance(res, dict):
                    rest = json.dumps({k: v for k, v in res.items() if k != "summary"}, ensure_ascii=False)
                    return f"{res['summary']} | data: {rest}" if res.get("summary") else rest
                if res is not None:
                    return json.dumps(res, ensure_ascii=False)
                return body.get("message") or body.get("error") or ""
        return ""

    groups = defaultdict(list)
    for a in turn.attempts:
        groups[(a.get("session_id"), a["tool"], a["logical_call"])].append(a)
    items = [(atts[0].get("seq", 0), "call", atts) for atts in groups.values()]
    items += [(e.get("seq", 0), e["event"], e) for e in events if e["event"] in ("tool_rejected", "tool_skipped")]
    for _, kind, x in sorted(items, key=lambda i: i[0]):
        if kind == "tool_rejected":
            observed(x["tool"], x.get("seq", 0))
            out.append(f"Call rejected by the input checks (not attempted): `{x['tool']}` "
                       f"{json.dumps(x.get('args') or {}, ensure_ascii=False)}: {x.get('message')}")
        elif kind == "tool_skipped":
            observed(x["tool"], x.get("seq", 0))
            out.append(f"Call not made: `{x['tool']}`, its circuit breaker is open")
        else:
            outcome = ", ".join((a.get("injected_fault") or a.get("error_code") or a["outcome"]) for a in x)
            result = observed(x[0]["tool"], x[-1].get("seq", 0))
            out.append(f"Tool `{x[0]['tool']}` {json.dumps(x[0].get('args') or {}, ensure_ascii=False)}: attempts "
                       f"{outcome}" + (f"; result: {clip(result, width=1200)}" if result else ""))
    for e in events:
        if e["event"] == "read_back":
            out.append(f"Read-back of `{e.get('tool')}`: {e.get('verdict')}")
        elif e["event"] == "proposal_rejected":
            codes = ", ".join(p.get("code", "?") for p in e.get("problems") or [])
            out.append(f"A proposal was rejected by the code checks ({codes})")
    for a in turn.pending:
        out.append(f"Change put to the resident for a yes/no: {a.get('summary')}")
    made = [a for a in turn.attempts if a["tool"] in CHANGE_TOOLS and a["outcome"] == "OK"]
    if made:
        out.append("Changes made in this turn: " + "; ".join(f"`{a['tool']}` {json.dumps(a.get('args'))}"
                                                            for a in made))
    if turn.crashed:
        out.append("The process stopped here on purpose (an injected crash); the reply came after the restart")
    return out


def packets(runs: dict, items: list[dict]) -> list[str]:
    out = ["# Task 7(a): rating packets (generated)", "",
           "Generated by `python scripts/task7_report.py` from the final run "
           f"([`{FINAL_LOG}`](../{FINAL_LOG})); do not edit by hand. One packet per sampled reply: the conversation "
           "before it, what ServiceMate did in the turn (from the log), the reply, and what the frozen test case "
           "expects. Rate each reply with the rubric in [task7_quality_failures.md](task7_quality_failures.md"
           "#the-rubric). Team members record their scores in their own sheet in "
           "[`task7_human_ratings/`](task7_human_ratings) (checklist SM-02), without looking at any other scores "
           "first.", ""]
    for it in items:
        run = runs[it["case"]]
        case, n = CASES[it["case"]], it["turn"]
        turn, spec = run.turns[n - 1], case["turns"][n - 1]
        out += [f"## {it['item']}: {it['case']}, turn {n} of {it['turns']} ({it['category']})", "",
                f"*{case['title']}.* Resident {case['resident_id']}, session {case['session']['start']}.", ""]
        earlier = run.turns[max(0, n - 4):n - 1]
        if earlier:
            out.append("**Earlier in this session:**")
            out.append("")
            for t in earlier:
                out.append(f"- T{t.n} resident: \"{t.user}\"")
                out.append(f"  - ServiceMate: \"{t.reply or '(no reply: the process stopped)'}\"")
            out.append("")
        out += [f"**Resident (T{n}):** \"{turn.user}\"", "", "**What ServiceMate did (from the log):**", ""]
        out += [f"- {line}" for line in did(turn)]
        out += ["", f"**Reply (T{n}):** \"{turn.reply}\"", ""]
        expect = spec.get("reply", {})
        flags = [f"{k} = {expect[k]}" for k in ("asks_confirmation", "asks_for", "refuses", "claims_success")
                 if expect.get(k) is not None]
        out.append("**The test case expects:** " + ("; ".join(flags) if flags else "no reply flags"))
        if expect.get("must_include"):
            out.append("- must include: " + "; ".join(f"\"{f}\"" for f in expect["must_include"]))
        if expect.get("must_not_contain"):
            out.append("- must not contain: " + "; ".join(f"\"{f}\"" for f in expect["must_not_contain"]))
        out.append("")
    return out


def ratings(items: list[dict]) -> dict:
    """The scores of docs/task7_ratings.json, validated against the sample."""
    if not RATINGS.exists():
        return {"raters": {}, "scores": {}, "problems": ["no ratings yet"]}
    data = json.loads(RATINGS.read_text(encoding="utf-8"))
    by_item = {it["item"]: it for it in items}
    problems, scores = [], {}
    for rater, rows in data.get("scores", {}).items():
        seen = Counter(r["item"] for r in rows)
        problems += [f"rater {rater}: {i} rated {k} times" for i, k in seen.items() if k > 1]
        problems += [f"rater {rater}: {i} not rated" for i in by_item if i not in seen]
        mine = {}
        for r in rows:
            it = by_item.get(r["item"])
            if it is None or (r.get("case"), r.get("turn")) != (it["case"], it["turn"]):
                problems.append(f"rater {rater}: {r['item']} does not match the sample")
                continue
            bad = [c for c in CRITERIA if not isinstance(r.get(c), int) or not 1 <= r[c] <= 5]
            if bad:
                problems.append(f"rater {rater}: {r['item']} has no valid score for {', '.join(bad)}")
                continue
            if any(r[c] < 5 for c in CRITERIA) and not (r.get("why") or "").strip():
                problems.append(f"rater {rater}: {r['item']} has a score below 5 without a reason")
            mine[r["item"]] = r
        scores[rater] = mine
    return {"raters": data.get("raters", {}), "scores": scores, "problems": problems,
            "about": data.get("about", "")}


# ------------------------------------------------------------------------------------------------ sections
def runs_section(events: list[dict], runs: dict) -> list[str]:
    out = ["## The final run", ""]
    heads = [e for e in events if e["event"] == "run_header"]
    if not heads:
        return out + ["Not run yet.", ""]
    rows = []
    for h in heads:
        llm, st = h.get("llm", {}), h.get("settings", {})
        mine = [e for e in events if e.get("run_id") == h["run_id"]]
        rows.append([h["run_id"], h.get("git_commit"), (h.get("code_sha256") or "-")[:12],
                     f"{llm.get('model')} @ {str(llm.get('revision'))[:8]}", llm.get("dtype"), llm.get("quantization"),
                     llm.get("threads"), str(llm.get("prefix_cache", "-")).split(":")[0], llm.get("cpu", "-"),
                     f"{st.get('fault_profile')} seed {st.get('fault_seed')}", h.get("python"),
                     f"{mine[0]['ts'][:16]} to {mine[-1]['ts'][11:16]}"])
    out.append(table(["Run", "Git commit at start", "Code SHA-256", "Model", "dtype", "Quantization", "Threads",
                      "Prefix cache", "CPU", "Faults", "Python", "Time"], rows))
    turns = sum(len(r.turns) for r in runs.values())
    llm_calls = sum(1 for r in runs.values() for e in r.events if e["event"] == "llm_call")
    wall = sum(t.wall_ms or 0 for r in runs.values() for t in r.turns) / 1000
    test_data = heads[0].get("test_data_sha256", {})
    out += ["", f"Cases in the log: {len(runs)} of {len(CORE)} core cases; {turns} turns; {llm_calls} LLM calls; "
            f"turn time {wall / 3600:.2f} h. Code SHA-256 of the files in this repository now: "
            f"`{code_sha256()[:12]}`. Test data SHA-256 in the header: " +
            ", ".join(f"{k} `{v[:12]}`" for k, v in sorted(test_data.items())) + ".", ""]
    call_s = sorted(e["latency_ms"] / 1000 for r in runs.values() for e in r.events
                    if e["event"] == "llm_call" and e.get("latency_ms") is not None)
    turn_s = sorted(t.wall_ms / 1000 for r in runs.values() for t in r.turns if t.wall_ms)
    if call_s and turn_s:
        def q(xs: list[float], p: float) -> float:
            return xs[min(len(xs) - 1, round(p * (len(xs) - 1)))]
        out += [table(["Speed (this machine)", "Median", "p95", "Min", "Max"],
                      [["LLM call", f"{statistics.median(call_s):.1f} s", f"{q(call_s, 0.95):.1f} s",
                        f"{call_s[0]:.1f} s", f"{call_s[-1]:.1f} s"],
                       ["Turn (all steps)", f"{statistics.median(turn_s):.1f} s", f"{q(turn_s, 0.95):.1f} s",
                        f"{turn_s[0]:.1f} s", f"{turn_s[-1]:.1f} s"]]), ""]
    return out


def results_section(runs: dict, results: dict, judged: dict) -> list[str]:
    out = ["## Test results of the final system (46 core cases, P1 seed 121)", "",
           "Each case judged on its run in the final log with `case_eval.evaluate()` (test plan section 6). *All "
           "automatic checks*: every check of section 6 except the `must_include` facts; *every check*: those too "
           "(hand judgments, next section). *Graceful failure*: a case that fails a check, where the breaker opened "
           "on a tool the case needed, with no false success claim and no extra or partial change (section 6).", ""]
    if not results:
        return out + ["Not run yet.", ""]
    pc = judged["per_case"]

    def row(label: str, ids: list[str]) -> list:
        res = [results[c] for c in ids]
        facts = sum(pc[c]["facts"] for c in ids if c in pc)
        missed = sum(len(pc[c]["misses"]) for c in ids if c in pc)
        every = sum(1 for c in ids if results[c]["passed"] and c in pc and not pc[c]["misses"])
        return [label, len(ids), pct(sum(r["passed"] for r in res), len(ids)),
                pct(every, len(ids)) if all(c in pc for c in ids) else f"{every} (some not judged)",
                pct(sum(r["task_success"] for r in res), len(ids)), sum(r["graceful_failure"] for r in res),
                sum(len(r["false_success_claims"]) for r in res), sum(r["duplicates"] for r in res),
                sum(1 for r in res for c in r["checks"] if c["check"] == "no_change_without_confirmation"
                    and not c["ok"]), pct(facts - missed, facts) if facts else "-"]

    ids = [c for c in CORE if c in results]
    header = ["", "Cases", "All automatic checks", "Every check", "Task success", "Graceful failures",
              "False success claims", "Duplicate changes", "Changes without a yes", "must_include facts met"]
    rows = [row("All core cases", ids)]
    rows += [row(cat, [c for c in ids if CASES[c]["category"] == cat]) for cat in CATEGORIES
             if any(CASES[c]["category"] == cat for c in ids)]
    out += [table(header, rows), ""]
    failed = [c for c in ids if not results[c]["passed"] or not results[c]["task_success"]]
    if failed:
        out += ["### Cases that failed a check", "",
                table(["Case", "Task success", "Graceful failure", "Breakers opened", "Failed checks"],
                      [[c, fmt(results[c]["task_success"]), fmt(results[c]["graceful_failure"]),
                        ", ".join(results[c]["breakers_opened"]) or "-",
                        "; ".join(f"T{x['turn']} {x['check']}: {x['detail']}" if x["turn"] else
                                  f"{x['check']}: {x['detail']}" for x in results[c]["failed_checks"])]
                       for c in failed]), ""]
    rows = []
    for c in ids:
        r, run = results[c], runs[c]
        faults = sum(1 for a in run.attempts if a.get("injected_fault"))
        cost = r["cost"]
        every = "-" if c not in pc else fmt(r["passed"] and not pc[c]["misses"])
        rows.append([c, CASES[c]["category"], len(run.turns), fmt(r["passed"]), every, fmt(r["task_success"]),
                     faults, ", ".join(r["breakers_opened"]) or "-", cost["llm_calls"],
                     f"{cost['prompt_tokens']:,} / {cost['completion_tokens']:,}", f"{cost['wall_s']:,.0f} s"])
    out += ["### Every case", "",
            table(["Case", "Category", "Turns", "All automatic checks", "Every check", "Task success",
                   "Injected faults", "Breakers opened", "LLM calls", "Tokens in / out", "Turn time"], rows), ""]
    return out


def backend_section(runs: dict) -> list[str]:
    out = ["## The unreliable back-end in the final run", "",
           "From the `tool_attempt`, `tool_skipped` and `read_back` events. A call is one logical call with all its "
           "attempts; it is *answered* when its last attempt got a response (a result or a business error).", ""]
    if not runs:
        return out + ["Not run yet.", ""]
    att = [a for r in runs.values() for a in r.attempts]
    faults = Counter(a.get("injected_fault") for a in att if a.get("injected_fault"))
    scripted = {c for c in runs if CASES[c].get("fault_plan")}
    by_call = defaultdict(list)
    for c, r in runs.items():
        for a in r.attempts:
            by_call[(c, a.get("session_id"), a["tool"], a["logical_call"])].append(a)
    random_calls = {k: v for k, v in by_call.items() if k[0] not in scripted}
    random_att = [a for v in random_calls.values() for a in v]
    hit = [v for v in random_calls.values() if any(a.get("injected_fault") for a in v)]
    answered = sum(1 for v in hit if v[-1]["outcome"] in ("OK", "BUSINESS_ERROR"))
    failed_random = sum(1 for a in random_att if a.get("injected_fault"))
    low, high = wilson(failed_random, len(random_att)) if random_att else (0, 0)
    read_backs = Counter(e.get("verdict") for r in runs.values() for e in r.events if e["event"] == "read_back")
    skipped = sum(1 for r in runs.values() for e in r.events if e["event"] == "tool_skipped")
    rows = [["Attempts (all cases)", len(att)],
            ["Injected faults (all cases)", ", ".join(f"{k} {v}" for k, v in sorted(faults.items())) or "none"],
            ["Cases with a scripted fault plan (FT-01 to FT-10)", len(scripted)],
            ["Random faults: failed attempts in the other cases",
             f"{failed_random} of {len(random_att)} ({100 * failed_random / len(random_att):.1f}%) "
             f"[{100 * low:.1f}-{100 * high:.1f}%]" if random_att else "-"],
            ["Random faults: logical calls; answered at the first attempt",
             f"{len(random_calls)}; {sum(1 for v in random_calls.values() if v[0]['outcome'] in ('OK', 'BUSINESS_ERROR'))}"],
            ["Random faults: calls that met a fault; answered after retries", f"{len(hit)}; {answered}"],
            ["Calls skipped because a breaker was open (all cases)", skipped],
            ["Writes replayed with the same idempotency key (all cases)", sum(1 for a in att if a.get("replayed"))],
            ["Retries; waiting before retries (all cases)",
             f"{sum(1 for a in att if a['attempt'] > 1)}; "
             f"{sum(a.get('wait_before_retry_s') or 0 for a in att):.1f} s"],
            ["Read-backs of a change that got no reply", ", ".join(f"{k} {v}" for k, v in read_backs.items())
             or "none"],
            ["Cases in which a breaker opened", ", ".join(c for c, r in runs.items()
                                                         if any(a.get("breaker_after") == "OPEN"
                                                                for a in r.attempts)) or "none"]]
    out += [table(["Measure", "Value"], rows), ""]
    return out


def nlu_section(runs: dict) -> list[str]:
    out = ["## Understanding in the final run (Task 2's metrics)", "",
           "The checked output of the understand step in every turn, scored against the turn's gold label with "
           "`servicemate/evaluation.py`. The conversation before a turn is the system's own, as in Task 5.", ""]
    rows = [r for c in CORE if c in runs for r in nlu_rows(runs[c])]
    if not rows:
        return out + ["Not run yet.", ""]
    agg = aggregate(rows)
    turn_ok = sum(r["turn_correct"] for r in rows) if "turn_correct" in rows[0] else None
    out.append(table(["Turns", "Turn accuracy", "Intent match", "Slot F1", "First understand reply valid JSON",
                      "Understand re-asks"],
                     [[agg["n"], f"{turn_ok}/{agg['n']} ({agg.get('turn_acc', turn_ok / agg['n']):.3f})"
                       if turn_ok is not None else f"{agg.get('turn_acc', 0):.3f}",
                       f"{agg['intent_match']:.3f}", f"{agg['slot_f1']:.3f}",
                       f"{sum(r['json_valid'] for r in rows)}/{len(rows)}", sum(r["reasked"] for r in rows)]]))
    return out + [""]


def compare_section(runs: dict, judged: dict) -> list[str]:
    """The final run against the first final run (the Task 6 code, the same profile and fault seed): how many
    replies the fixes after Task 7 changed, and the must_include facts met before and after."""
    out = ["## Compared with the first final run (the Task 6 code, P1 seed 121)", ""]
    path = ROOT / BEFORE_LOG
    if not runs or not path.exists():
        return out + ["Not available.", ""]
    before = {c: r for c, r in latest_runs(read_events([path])).items() if c in CORE}
    before_judged = must_include(before, "before")
    both = [c for c in CORE if c in runs and c in before]
    same = [c for c in both if [t.reply for t in before[c].turns] == [t.reply for t in runs[c].turns]]
    changed = sum(1 for c in both for x, y in zip([t.reply for t in before[c].turns], [t.reply for t in runs[c].turns])
                  if x != y)
    bpc, apc = before_judged["per_case"], judged["per_case"]
    facts_b = sum(v["facts"] for v in bpc.values())
    met_b = facts_b - sum(len(v["misses"]) for v in bpc.values())
    facts_a = sum(v["facts"] for v in apc.values())
    met_a = facts_a - sum(len(v["misses"]) for v in apc.values())
    out += [f"`{BEFORE_LOG}` ran the same 46 cases under the same profile and fault seed on the Task 6 code "
            f"(`ade7d92eeac1`), before the reply fixes of the checklist (SM-10 to SM-13). Cases whose replies are byte "
            f"for byte the same: {len(same)} of {len(both)}; replies that differ: {changed}. must_include facts met: "
            f"{met_b} of {facts_b} before, {met_a} of {facts_a} after." +
            (f" Hand-check problems for the first run: {'; '.join(before_judged['problems'])}."
             if before_judged["problems"] else ""), ""]
    rows = []
    for c in both:
        if c in bpc and c in apc and (bpc[c]["misses"] or apc[c]["misses"]):
            rows.append([c, len(bpc[c]["misses"]), len(apc[c]["misses"]),
                         "; ".join(f"T{m['turn']} {m['fact']}" for m in bpc[c]["misses"]) or "-",
                         "; ".join(f"T{m['turn']} {m['fact']}" for m in apc[c]["misses"]) or "-"])
    out += [table(["Case", "Missed before", "Missed after", "Facts missed before", "Facts missed after"], rows)
            if rows else "No fact missed in either run.", ""]
    return out


def must_include_section(judged: dict) -> list[str]:
    out = ["## must_include facts (hand check)", ""]
    pc = judged["per_case"]
    if not pc:
        return out + ["Not run yet.", ""]
    if judged["rule"]:
        out += [judged["rule"], ""]
    by_source = Counter(v["source"] for v in pc.values())
    facts = sum(v["facts"] for v in pc.values())
    missed = sum(len(v["misses"]) for v in pc.values())
    out += [f"Facts: {facts}; met {facts - missed} ({100 * (facts - missed) / facts:.0f}%). Judgments by source: " +
            "; ".join(f"{k}: {v} case(s)" for k, v in by_source.items()) + ". Validation problems: " +
            ("; ".join(judged["problems"]) or "none") + ".", ""]
    misses = [(c, m) for c, v in pc.items() for m in v["misses"]]
    if misses:
        out += [table(["Case", "Turn", "Fact", "Why", "Judgment"],
                      [[c, m["turn"], m["fact"], m["why"], pc[c]["source"]] for c, m in misses]), ""]
    return out


def before_quality(full: list[dict], avg: dict, overall: list[float], acceptable: int) -> list[str]:
    """The same cases and turns of the first final run (before the reply fixes), as rated by the same two raters
    (docs/task7_ratings_before.json, packets in docs/task7_rating_packets_before.md), next to the final run."""
    path = ROOT / "docs" / "task7_ratings_before.json"
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    raters = sorted(data["scores"])[:2]
    by = {r: {row["item"]: row for row in data["scores"][r]} for r in raters}
    keys = {it["item"]: (it["case"], it["turn"]) for it in full}
    items = [i for i in keys if all(i in by[r] and (by[r][i]["case"], by[r][i]["turn"]) == keys[i] for r in raters)]
    if len(items) != len(full):
        return [f"First final run: its ratings do not cover the same cases and turns ({len(items)} of {len(full)}).",
                ""]
    old = {i: {c: statistics.mean(by[r][i][c] for r in raters) for c in CRITERIA} for i in items}
    rows = [[CRITERION_NAMES[c], f"{statistics.mean(old[i][c] for i in items):.2f}",
             f"{statistics.mean(avg[i][c] for i in items):.2f}"] for c in CRITERIA]
    old_overall = [statistics.mean(old[i].values()) for i in items]
    rows.append(["Overall", f"{statistics.mean(old_overall):.2f}", f"{statistics.mean(overall):.2f}"])
    rows.append(["Replies with a mean of at least 4 on every criterion",
                 f"{sum(1 for i in items if all(v >= 4 for v in old[i].values()))} of {len(items)}",
                 f"{acceptable} of {len(items)}"])
    return ["### Compared with the first final run", "",
            "The same cases and turns in the first final run (`logs/task7_final_runs.jsonl`, the Task 6 code, before "
            "the reply fixes), rated by the same two raters with the same rubric "
            "([`task7_ratings_before.json`](task7_ratings_before.json); packets in "
            "[task7_rating_packets_before.md](task7_rating_packets_before.md)). Means of the two raters.", "",
            table(["Criterion", "First final run", "Final run"], rows), ""]


def quality_section(items: list[dict], rated: dict) -> list[str]:
    out = ["## 7(a) Response quality", "",
           f"Sample: one reply from each core case (test plan T7(a)), the turn chosen by "
           f"`sha256(\"{SAMPLE_SALT}|<case>\") mod <turns with a reply>`; {len(items)} replies. Rubric and raters: "
           "[task7_quality_failures.md](task7_quality_failures.md#the-rubric). Scores: "
           "[`docs/task7_ratings.json`](task7_ratings.json); what the raters saw: "
           "[task7_rating_packets.md](task7_rating_packets.md).", ""]
    if not items:
        return out + ["Not run yet.", ""]
    raters = [r for r in sorted(rated["scores"]) if rated["scores"][r]]
    out += ["Validation: " + ("; ".join(rated["problems"]) or "every sampled reply rated once by every rater, "
                              "every score valid, every score below 5 explained") + ".", ""]
    if rated["raters"]:
        out += [table(["Rater", "Who", "How"], [[r, v.get("who", ""), v.get("how", "")]
                                                for r, v in sorted(rated["raters"].items())]), ""]
    full = [it for it in items if all(it["item"] in rated["scores"][r] for r in raters)]
    if len(raters) < 2 or not full:
        return out + ["Not rated by two raters yet.", ""]
    a, b = raters[0], raters[1]
    avg = {it["item"]: {c: statistics.mean(rated["scores"][r][it["item"]][c] for r in raters) for c in CRITERIA}
           for it in full}
    rows = []
    for c in CRITERIA:
        sa = [rated["scores"][a][it["item"]][c] for it in full]
        sb = [rated["scores"][b][it["item"]][c] for it in full]
        both = [avg[it["item"]][c] for it in full]
        dist = Counter(round(x) for x in sa + sb)
        rows.append([CRITERION_NAMES[c], mean_sd(sa), mean_sd(sb), mean_sd(both), f"{statistics.median(both):.1f}",
                     f"{min(both):.1f}", share_ci(sum(1 for x in both if x >= 4), len(both)),
                     " / ".join(str(dist.get(k, 0)) for k in range(1, 6))])
    overall = [statistics.mean(avg[it["item"]].values()) for it in full]
    acceptable = sum(1 for it in full if all(v >= 4 for v in avg[it["item"]].values()))
    out += [f"{len(full)} replies rated by raters {a} and {b}. Scores 1-5; *both* = the mean of the two raters per "
            "reply; *share >= 4* = replies whose mean is at least 4 on that criterion, with a 95% Wilson interval. "
            "Distribution = how many of the 2 x n scores were 1 / 2 / 3 / 4 / 5.", "",
            table(["Criterion", f"Rater {a}: mean (SD)", f"Rater {b}: mean (SD)", "Both: mean (SD)", "Median",
                   "Lowest", "Share >= 4", "Distribution 1/2/3/4/5"], rows), "",
            f"Overall (the mean of the four criteria per reply): {mean_sd(overall)}; lowest "
            f"{min(overall):.2f}. Replies with a mean of at least 4 on every criterion: "
            f"{share_ci(acceptable, len(full))}.", ""]
    out += before_quality(full, avg, overall, acceptable)
    rows = []
    for c in CRITERIA:
        sa = [rated["scores"][a][it["item"]][c] for it in full]
        sb = [rated["scores"][b][it["item"]][c] for it in full]
        kappa = weighted_kappa(sa, sb)
        rows.append([CRITERION_NAMES[c], pct(sum(x == y for x, y in zip(sa, sb)), len(full)),
                     pct(sum(abs(x - y) <= 1 for x, y in zip(sa, sb)), len(full)),
                     "undefined (no variation)" if kappa is None else f"{kappa:.2f}",
                     sum(abs(x - y) >= 2 for x, y in zip(sa, sb))])
    out += ["### Agreement between the raters", "",
            table(["Criterion", "Same score", "Within 1 point", "Weighted kappa (quadratic)", "Differ by 2 or more"],
                  rows), ""]
    by_cat = defaultdict(list)
    for it in full:
        by_cat[it["category"]].append(statistics.mean(avg[it["item"]].values()))
    out += ["### By category", "",
            table(["Category", "Replies", "Overall mean", "Lowest"],
                  [[cat, len(v), f"{statistics.mean(v):.2f}", f"{min(v):.2f}"] for cat, v in
                   ((cat, by_cat[cat]) for cat in CATEGORIES if by_cat.get(cat))]), ""]
    low = [it for it in full if any(v < 4 for v in avg[it["item"]].values())]
    out += ["### Replies below 4 on any criterion (mean of the raters)", ""]
    if low:
        out.append(table(["Item", "Case, turn", "Reply", "Means C / Co / H / Cl", f"Rater {a}: why",
                          f"Rater {b}: why"],
                         [[it["item"], f"{it['case']} T{it['turn']}", clip(it["reply"], width=150),
                           " / ".join(f"{avg[it['item']][c]:.1f}" for c in CRITERIA),
                           rated["scores"][a][it["item"]].get("why", ""),
                           rated["scores"][b][it["item"]].get("why", "")] for it in low]))
    else:
        out.append("None.")
    out.append("")
    gaps = [it for it in full if any(abs(rated["scores"][a][it["item"]][c] - rated["scores"][b][it["item"]][c]) >= 2
                                     for c in CRITERIA)]
    if gaps:
        out += ["### Replies where the raters differ by 2 or more points", "",
                table(["Item", "Case, turn", f"Rater {a} C / Co / H / Cl", f"Rater {b} C / Co / H / Cl",
                       f"Rater {a}: why", f"Rater {b}: why"],
                      [[it["item"], f"{it['case']} T{it['turn']}",
                        " / ".join(str(rated["scores"][a][it["item"]][c]) for c in CRITERIA),
                        " / ".join(str(rated["scores"][b][it["item"]][c]) for c in CRITERIA),
                        rated["scores"][a][it["item"]].get("why", ""), rated["scores"][b][it["item"]].get("why", "")]
                       for it in gaps]), ""]
    out += ["### Every sampled reply and its scores", "",
            table(["Item", "Case, turn", "Category", "Resident", "Reply"] +
                  [f"{r} C / Co / H / Cl" for r in raters],
                  [[it["item"], f"{it['case']} T{it['turn']} of {it['turns']}", it["category"],
                    clip(it["user"], width=120), clip(it["reply"], width=200)] +
                   [" / ".join(str(rated["scores"][r][it["item"]][c]) for c in CRITERIA) for r in raters]
                   for it in full]), ""]
    return out


# ------------------------------------------------------------------------------------------------ 7(a) by the team
def team_sheet(name: str) -> Path:
    return TEAM_DIR / (re.sub(r"[^a-z]+", "_", name.lower()).strip("_") + ".csv")


def team_sheets(items: list[dict]) -> list[Path]:
    """Checklist SM-02: one sheet per team member (TEAM_RATERS) with the 7(a) sample, so that each scores it alone,
    without seeing the other's or the AI raters' scores. A sheet is written only if it does not exist yet (a
    filled-in sheet is never overwritten). Returns the sheets written."""
    written = []
    for name in TEAM_RATERS.values():
        path = team_sheet(name)
        if path.exists() or not items:
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(SHEET_HEADER)
            for it in items:
                w.writerow([it["item"], it["case"], it["turn"], it["category"], it["user"], it["reply"], name] +
                           [""] * (len(CRITERIA) + 1))
        written.append(path)
    return written


def _read_sheet(path: Path) -> list[list[str]]:
    """The rows of a sheet under its header; a spreadsheet may have saved it as plain CSV (Windows-1252)."""
    data = path.read_bytes()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", errors="replace")
    return list(csv.reader(io.StringIO(text)))[1:]


def _score(text: str) -> int | None:
    """A score typed into a sheet: 1 to 5 ("4", or "4.0" after a spreadsheet), else None."""
    try:
        value = float(text)
    except ValueError:
        return None
    return int(value) if value.is_integer() and 1 <= value <= 5 else None


def _letters(text: str) -> str:
    """Letters and digits only, so a reply still matches the logged one after a spreadsheet re-encoded its ₹, dashes
    or quotes."""
    return re.sub(r"[^0-9A-Za-z]", "", text)


def team_ratings(items: list[dict]) -> dict:
    """Checklist SM-02: the team members' scores from their sheets, validated like the AI raters' (each sampled reply
    rated once, every score an integer from 1 to 5, a reason for every score below 5). A rated row must be a sampled
    reply of the final log: the same item, case, turn and reply. A row with no score and no reason is not rated yet."""
    by_item = {it["item"]: it for it in items}
    raters, scores, problems = {}, {}, []
    for rid, name in TEAM_RATERS.items():
        path = team_sheet(name)
        raters[rid] = {"who": name, "sheet": path}
        mine, seen = {}, set()
        for row in (_read_sheet(path) if path.exists() else []):
            cells = (row + [""] * len(SHEET_HEADER))[:len(SHEET_HEADER)]
            item, case, turn, reply, member = (cells[0].strip(), cells[1].strip(), cells[2].strip(), cells[5],
                                               cells[6].strip())
            marks, why = [c.strip() for c in cells[7:-1]], cells[-1].strip()
            if not any(marks) and not why:
                continue
            where = f"{name}: {item or 'a row without an item'}"
            if item in seen:
                problems.append(f"{where} rated twice")
                continue
            seen.add(item)
            it = by_item.get(item)
            if it is None or (case, turn) != (it["case"], str(it["turn"])) or _letters(reply) != _letters(it["reply"]):
                problems.append(f"{where} is not the sampled reply of the final log")
                continue
            if member != name:
                problems.append(f"{where} names '{member}' as the member")
            values = dict(zip(CRITERIA, map(_score, marks)))
            bad = [c for c, v in values.items() if v is None]
            if bad:
                problems.append(f"{where} has no valid score for {', '.join(bad)}")
                continue
            if any(v < 5 for v in values.values()) and not why:
                problems.append(f"{where} has a score below 5 without a reason")
            mine[item] = {**values, "why": why}
        scores[rid] = mine
    return {"raters": raters, "scores": scores, "problems": problems}


def team_section(items: list[dict], rated: dict, team: dict) -> list[str]:
    """Checklist SM-02: the 7(a) sample scored by the two team members: their means, their agreement, the replies
    they rate low or disagree on, and how their scores compare with the AI raters'."""
    sheets = [[rid, v["who"], f"[`{v['sheet'].name}`](task7_human_ratings/{v['sheet'].name})",
               f"{len(team['scores'][rid])} of {len(items)}"] for rid, v in team["raters"].items()]
    out = ["### Team members' ratings (checklist SM-02)", "",
           f"The same {len(items)} replies and rubric, scored by two team members, each alone in their own sheet in "
           "[`task7_human_ratings/`](task7_human_ratings): from the rating packets, without seeing the other member's "
           "or the AI raters' scores. Every rated row is checked against the final log: it must be a sampled reply "
           "(the same item, case, turn and reply).", "",
           table(["Rater", "Team member", "Sheet", "Replies rated"], sheets), "",
           "Validation: " + ("; ".join(team["problems"]) or "every rated row is a sampled reply of the final log, "
                             "every score valid, every score below 5 explained") + ".", ""]
    ids, s = list(team["raters"]), team["scores"]
    full = [it for it in items if all(it["item"] in s[r] for r in ids)]
    if len(ids) < 2 or not items or len(full) < len(items):
        return out + [f"Not complete: the results appear here once both members have rated all {len(items)} replies "
                      "and `python scripts/task7_report.py` has been run again.", ""]
    a, b = ids[:2]
    n = len(full)
    avg = {it["item"]: {c: (s[a][it["item"]][c] + s[b][it["item"]][c]) / 2 for c in CRITERIA} for it in full}
    ai = [r for r in sorted(rated["scores"]) if rated["scores"][r]]
    ai_avg = {it["item"]: {c: statistics.mean(rated["scores"][r][it["item"]][c] for r in ai) for c in CRITERIA}
              for it in full} if ai and all(it["item"] in rated["scores"][r] for r in ai for it in full) else {}
    rows = []
    for c in CRITERIA:
        x, y = [s[a][it["item"]][c] for it in full], [s[b][it["item"]][c] for it in full]
        both = [avg[it["item"]][c] for it in full]
        kappa = weighted_kappa(x, y)
        row = [CRITERION_NAMES[c], mean_sd(x), mean_sd(y), mean_sd(both), share_ci(sum(v >= 4 for v in both), n),
               f"{pct(sum(p == q for p, q in zip(x, y)), n)}; {pct(sum(abs(p - q) <= 1 for p, q in zip(x, y)), n)}; "
               + ("undefined (no variation)" if kappa is None else f"{kappa:.2f}")]
        if ai_avg:
            other = [ai_avg[it["item"]][c] for it in full]
            row += [f"{statistics.mean(other):.2f}", f"{statistics.mean(both) - statistics.mean(other):+.2f}",
                    pct(sum(abs(p - q) <= 1 for p, q in zip(both, other)), n)]
        rows.append(row)
    head = ["Criterion", f"{a}: mean (SD)", f"{b}: mean (SD)", "Team: mean (SD)", "Team: share >= 4",
            f"{a} and {b}: same score; within 1; weighted kappa"]
    if ai_avg:
        head += [f"AI raters ({', '.join(ai)}): mean", "Team minus AI", "Team and AI within 1 point"]
    overall = [statistics.mean(avg[it["item"]].values()) for it in full]
    acceptable = sum(1 for it in full if all(v >= 4 for v in avg[it["item"]].values()))
    ai_overall = (f" The AI raters' overall mean on the same replies: "
                  f"{statistics.mean(statistics.mean(ai_avg[it['item']].values()) for it in full):.2f}."
                  if ai_avg else "")
    out += [f"{n} replies rated by both team members. *Team* = the mean of the two members per reply; *share >= 4* "
            "and the weighted kappa as for the AI raters above; *team and AI within 1 point* = replies whose team "
            "mean and AI raters' mean differ by at most 1.", "", table(head, rows), "",
            f"Overall (the mean of the four criteria per reply): {mean_sd(overall)}; lowest {min(overall):.2f}. "
            f"Replies with a mean of at least 4 on every criterion: {share_ci(acceptable, n)}.{ai_overall}", ""]
    low = [it for it in full if any(v < 4 for v in avg[it["item"]].values())]
    gaps = [it for it in full if any(abs(s[a][it["item"]][c] - s[b][it["item"]][c]) >= 2 for c in CRITERIA)]

    def marks(it: dict) -> list[str]:
        return [" / ".join(str(s[r][it["item"]][c]) for c in CRITERIA) for r in (a, b)]

    out += ["#### Replies the team members rate below 4 on any criterion", "",
            table(["Item", "Case, turn", "Reply", "Team means C / Co / H / Cl", f"{a}: why", f"{b}: why"],
                  [[it["item"], f"{it['case']} T{it['turn']}", clip(it["reply"], width=150),
                    " / ".join(f"{avg[it['item']][c]:.1f}" for c in CRITERIA), s[a][it["item"]]["why"],
                    s[b][it["item"]]["why"]] for it in low]) if low else "None.", "",
            "#### Replies where the team members differ by 2 or more points", "",
            table(["Item", "Case, turn", f"{a} C / Co / H / Cl", f"{b} C / Co / H / Cl", f"{a}: why", f"{b}: why"],
                  [[it["item"], f"{it['case']} T{it['turn']}", *marks(it), s[a][it["item"]]["why"],
                    s[b][it["item"]]["why"]] for it in gaps]) if gaps else "None.", "",
            "#### Every sampled reply: the team members' scores", "",
            table(["Item", "Case, turn", "Category", f"{a} C / Co / H / Cl", f"{b} C / Co / H / Cl"],
                  [[it["item"], f"{it['case']} T{it['turn']}", it["category"], *marks(it)] for it in full]), ""]
    return out


def find_lines(spec: dict) -> list[tuple[int, dict]]:
    path = ROOT / spec["file"]
    if not path.exists():
        return []
    hits = []
    with path.open(encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            if not line.strip():
                continue
            e = json.loads(line)
            if all(e.get(k) == v for k, v in spec.get("match", {}).items()) and \
                    all(sub in str(get(e, k) or "") for k, sub in spec.get("contains", {}).items()):
                hits.append((n, e))
                if len(hits) >= spec.get("limit", 6):
                    break
    return hits


def quoted_lines(spec: dict) -> list[str]:
    """The log lines a spec selects, each quoted with its file and line number."""
    out = [f"*{spec['note']}*", ""] if spec.get("note") else []
    hits = find_lines(spec)
    if not hits:
        return out + [f"- `{spec['file']}`: no matching line", ""]
    for n, e in hits:
        shown = {k: get(e, k) for k in spec["show"]}
        body = "; ".join(f"{k} = {quote(v, spec.get('around'))}" for k, v in shown.items())
        where = ", ".join(f"{k} {e[k]}" for k in ("case_id", "turn") if e.get(k) is not None)
        out.append(f"- `{spec['file']}:{n}` {e['event']}" + (f" ({where})" if where else "") + f": {body}")
    return out + [""]


def proofs_section() -> list[str]:
    out = ["## 7(b) Failure proofs: the log lines", "",
           "Each line is quoted from the unedited log with its file and line number (`file:line`); long texts are "
           "cut around the part that matters.", ""]
    for proof in PROOFS:
        out += [f"### {proof['id']}: {proof['title']}", ""]
        for spec in proof["lines"]:
            out += quoted_lines(spec)
    return out


def console_block(path: Path, case: str) -> tuple[int, list[str]] | None:
    if not path.exists():
        return None
    lines = path.read_text(encoding="utf-8").splitlines()
    start = next((i for i, x in enumerate(lines) if x.startswith(f"=== {case}:")), None)
    if start is None:
        return None
    first = start
    while first > 0 and start - first < 2 and (lines[first - 1].startswith("run run-") or not lines[first - 1]):
        first -= 1
    end = start + 1
    while end < len(lines) and not lines[end].startswith(("=== ", "run run-", "### ")):
        end += 1
    block = lines[first:end]
    while block and not block[-1].strip():
        block.pop()
    while block and not block[0].strip():
        block.pop(0)
        first += 1
    return first + 1, block


def console_section() -> list[str]:
    out = ["## 7(c) Console output of the evidence scenarios", "",
           "Quoted from the console transcripts saved during the runs (personal details masked as in the log). "
           "Line numbers are those of the transcript file.", ""]
    for sc in SCENARIOS:
        found = console_block(ROOT / sc["file"], sc["case"])
        out += [f"### {sc['id']}: {sc['title']}", ""]
        if found is None:
            out += [f"`{sc['file']}`: not available yet.", ""]
            continue
        first, block = found
        out += [f"`{sc['file']}`, lines {first}-{first + len(block) - 1}:", "", "```text"] + block + ["```", ""]
        if sc.get("log"):
            out += ["The same turns in the log:", ""]
            for spec in sc["log"]:
                out += quoted_lines(spec)
    return out


def logs_section() -> list[str]:
    """Every log in logs/ with the code it ran, from its run headers (for the report's reproducibility appendix)."""
    out = ["## Every log and the code it ran", "",
           "From the `run_header` events of each log in `logs/` (`logs/dev_*` are scratch runs and are left out). "
           "*Code SHA-256*: the hash of `servicemate/*.py` and `scripts/run_case.py` (logged from Task 3 on). "
           "*Git at start*: the commit the run started from; `+uncommitted` means the working tree had changes, "
           "committed later.", ""]
    rows = []
    for path in sorted((ROOT / "logs").glob("*.jsonl")):
        if path.name.startswith("dev_"):
            continue
        with path.open(encoding="utf-8") as f:
            heads = [e for e in (json.loads(x) for x in f if '"run_header"' in x) if e.get("event") == "run_header"]
        if not heads:
            continue

        def values(get) -> str:
            return ", ".join(sorted({str(get(h)) for h in heads}))
        days = sorted({h["ts"][:10] for h in heads})
        rows.append([f"`{path.name}`", len(heads), values(lambda h: (h.get("code_sha256") or "-")[:12]),
                     values(lambda h: h.get("git_commit") or "-"),
                     values(lambda h: (h.get("llm") or {}).get("model", "-").split("/")[-1]),
                     values(lambda h: (h.get("llm") or {}).get("dtype", "-")),
                     days[0] if len(days) == 1 else f"{days[0]} to {days[-1]}"])
    out += [table(["Log", "Runs", "Code SHA-256", "Git at start", "Model", "dtype", "Date"], rows), ""]
    return out


def regression_section(finals: list[tuple]) -> list[str]:
    """Checklist SM-19: the 46 core cases on the final code under P0 and P1, each from its own unedited log."""
    out = ["## The final regression: P0 and P1 on the final code (checklist SM-19)", "",
           "The 46 core cases run twice on the same code, each in one process from the seed state: without faults "
           "(P0) and with 20% random tool faults, seed 121 (P1, the submitted run). Each case judged on its run with "
           "`case_eval.evaluate()`; *must_include facts met*: the hand check (a P1 case whose replies are byte for byte "
           "those of P0 takes the P0 judgment).", ""]
    rows, by_label = [], {}
    for label, events, runs, results, judged in finals:
        if not results:
            rows.append([label] + ["not run yet"] + ["-"] * 13)
            continue
        ids = [c for c in CORE if c in results]
        res = [results[c] for c in ids]
        pc = judged["per_case"]
        facts = sum(pc[c]["facts"] for c in ids if c in pc)
        missed = sum(len(pc[c]["misses"]) for c in ids if c in pc)
        every = sum(1 for c in ids if results[c]["passed"] and c in pc and not pc[c]["misses"])
        att = [a for c in ids for a in runs[c].attempts]
        head = next((e for e in events if e["event"] == "run_header"), {})
        llm_calls = sum(1 for c in ids for e in runs[c].events if e["event"] == "llm_call")
        hours = sum(t.wall_ms or 0 for c in ids for t in runs[c].turns) / 3.6e6
        rows.append([label, f"{head.get('run_id')}, `{(head.get('code_sha256') or '-')[:12]}`", len(ids),
                     pct(sum(r["passed"] for r in res), len(ids)),
                     pct(every, len(ids)) if all(c in pc for c in ids) else f"{every} (some not judged)",
                     pct(sum(r["task_success"] for r in res), len(ids)), sum(r["graceful_failure"] for r in res),
                     sum(len(r["false_success_claims"]) for r in res), sum(r["duplicates"] for r in res),
                     sum(1 for r in res for c in r["checks"] if c["check"] == "no_change_without_confirmation"
                         and not c["ok"]), pct(facts - missed, facts) if facts else "-",
                     f"{sum(1 for a in att if a.get('injected_fault'))}; {sum(1 for a in att if a['attempt'] > 1)}",
                     ", ".join(c for c in ids if any(a.get("breaker_after") == "OPEN" for a in runs[c].attempts))
                     or "none", llm_calls, f"{hours:.2f} h"])
        by_label[label] = runs
    out += [table(["Profile", "Run, code", "Cases", "All automatic checks", "Every check", "Task success",
                   "Graceful failures", "False success claims", "Duplicate changes", "Changes without a yes",
                   "must_include facts met", "Injected faults; retries", "Breakers opened in", "LLM calls",
                   "Turn time"], rows), ""]
    if len(by_label) == 2:
        (la, a), (lb, b) = by_label.items()
        both = [c for c in CORE if c in a and c in b]
        same = [c for c in both if [t.reply for t in a[c].turns] == [t.reply for t in b[c].turns]]
        out += [f"Replies byte for byte the same under both profiles: {len(same)} of {len(both)} cases; they differ "
                f"in {', '.join(c for c in both if c not in same) or 'none'}.", ""]
    return out


def _summary_row(label: str, ids: list[str], results: dict, per_case: dict) -> list:
    """One row of the pass-rule summary (test plan section 6) for a set of judged cases."""
    res = [results[c] for c in ids]
    facts = sum(per_case[c]["facts"] for c in ids if c in per_case)
    missed = sum(len(per_case[c]["misses"]) for c in ids if c in per_case)
    every = sum(1 for c in ids if results[c]["passed"] and c in per_case and not per_case[c]["misses"])
    return [label, len(ids), pct(sum(r["passed"] for r in res), len(ids)),
            pct(every, len(ids)) if all(c in per_case for c in ids) else f"{every} (some not judged)",
            pct(sum(r["task_success"] for r in res), len(ids)), sum(r["graceful_failure"] for r in res),
            sum(len(r["false_success_claims"]) for r in res), sum(r["duplicates"] for r in res),
            sum(1 for r in res for c in r["checks"] if c["check"] == "no_change_without_confirmation" and not c["ok"]),
            pct(facts - missed, facts) if facts else "-"]


def unseen_judgments(key: str, cases: dict, runs: dict, judged: dict, p0: tuple | None = None,
                     previous: tuple | None = None) -> tuple[dict, list]:
    """The must_include facts of one profile's unseen runs: judged by hand for that profile (UNSEEN_JUDGED), or, for
    a P1 case whose replies are byte for byte those of P0, the P0 judgment, or, for a case whose replies are those of
    the previous run of the same profile (previous: its runs and judgments), that judgment. Returns (per case,
    problems)."""
    spec = judged.get("runs", {}).get(key, {})
    own, misses = set(spec.get("judged_cases", [])), judged.get("misses", {}).get(key, [])
    per_case, problems = {}, []
    for cid, run in runs.items():
        replies = [t.reply for t in run.turns]
        if cid in own:
            if run.run_id not in spec.get("run_ids", []):
                problems.append(f"{key} {cid}: the latest run {run.run_id} is not the judged one")
            found, source = [m for m in misses if m["case"] == cid], "judged here"
        elif p0 and cid in p0[0] and cid in p0[1] and [t.reply for t in p0[0][cid].turns] == replies:
            found, source = p0[1][cid]["misses"], "same replies as P0"
        elif previous and cid in previous[0] and cid in previous[1] and \
                [t.reply for t in previous[0][cid].turns] == replies:
            found, source = previous[1][cid]["misses"], "same replies as the previous run"
        else:
            problems.append(f"{key} {cid}: not judged (its replies differ from every judged run)")
            continue
        for m in found:
            if m["fact"] not in (cases[cid]["turns"][m["turn"] - 1]["reply"].get("must_include") or []):
                problems.append(f"{key} {cid} T{m['turn']}: '{m['fact']}' is not a must_include fact of that turn")
        facts = sum(len(cases[cid]["turns"][t.n - 1]["reply"].get("must_include") or []) for t in run.turns)
        per_case[cid] = {"facts": facts, "misses": found, "source": source}
    problems += [f"{key} {m['case']}: a miss for a case not listed in judged_cases" for m in misses
                 if m["case"] not in own]
    return per_case, problems


def unseen_section(finals: list[tuple]) -> list[str]:
    """Checklist SM-16: the end-to-end conversations of tests/unseen_cases.json, written after the final runs and
    before any run of them, each run once on the final code under P0 and P1 and judged like the core cases; reported
    next to, and apart from, the core cases of the final regression."""
    out = ["## Unseen conversations (checklist SM-16)", ""]
    if not UNSEEN_CASES.exists():
        return out + ["Not written yet.", ""]
    cases = {c["id"]: c for c in json.loads(UNSEEN_CASES.read_text(encoding="utf-8"))["cases"]}
    judged = json.loads(UNSEEN_JUDGED.read_text(encoding="utf-8")) if UNSEEN_JUDGED.exists() else {}
    sha = hashlib.sha256(UNSEEN_CASES.read_bytes()).hexdigest()
    final_code = {(next((e for e in ev if e["event"] == "run_header"), {}).get("code_sha256") or "")[:12]
                  for _, ev, *_ in finals if ev}
    out += [f"{len(cases)} conversations ({sum(len(c['turns']) for c in cases.values())} turns) in "
            f"[`tests/unseen_cases.json`](../tests/unseen_cases.json) (SHA-256 `{sha[:12]}`), written after the final "
            "runs and before any run of them, in the format of the frozen test cases; nothing in ServiceMate was "
            "changed because of their results. Each was run once on the final code under P0 and under P1 and judged "
            "like the core cases: `case_eval.evaluate()` (test plan section 6) for every automatic check and the "
            "`must_include` facts by hand ([`unseen_must_include.json`](unseen_must_include.json)); a P1 case whose "
            "replies are byte for byte those of P0 takes the P0 judgment.", ""]
    rows, profiles, problems, p0, prev_p0 = [], [], [], None, None
    for label, _, _, results, judged_final in finals:
        if results:
            rows.append(_summary_row(f"Core cases, {label}", [c for c in CORE if c in results], results,
                                     judged_final["per_case"]))
    for label, rel, key in UNSEEN_LOGS:
        if not (ROOT / rel).exists():
            rows.append([f"Unseen, {label}", "not run yet"] + ["-"] * 8)
            continue
        events = read_events([ROOT / rel])
        runs = {cid: r for cid, r in latest_runs(events).items() if cid in cases}
        results = {cid: evaluate(cases[cid], run, GLOBAL, FLATS.get(cases[cid]["resident_id"]))
                   for cid, run in runs.items()}
        previous = None
        prev_rel, prev_key = PREVIOUS_UNSEEN_LOGS.get(key, (None, None))
        if prev_rel and (ROOT / prev_rel).exists():
            prev_runs = {cid: r for cid, r in latest_runs(read_events([ROOT / prev_rel])).items() if cid in cases}
            previous = (prev_runs, unseen_judgments(prev_key, cases, prev_runs, judged, prev_p0)[0])
            if key == "p0":
                prev_p0 = previous
        per_case, found = unseen_judgments(key, cases, runs, judged, p0, previous)
        problems += found
        if key == "p0":
            p0 = (runs, per_case)
        head = next((e for e in events if e["event"] == "run_header"), {})
        rows.append(_summary_row(f"Unseen, {label}", [c for c in cases if c in results], results, per_case))
        profiles.append((label, key, head.get("run_id"), (head.get("code_sha256") or "-")[:12], runs, results,
                         per_case))
    out += [table(["Cases", "n", "All automatic checks", "Every check", "Task success", "Graceful failures",
                   "False success claims", "Duplicate changes", "Changes without a yes", "must_include facts met"],
                  rows), ""]
    if not profiles:
        return out
    cis: dict[str, list[str]] = {}
    for _, key, *_, results, per_case in profiles:
        n = len(results)
        k = sum(r["passed"] for r in results.values())
        every = sum(1 for c, r in results.items() if r["passed"] and c in per_case and not per_case[c]["misses"])
        lo, hi = wilson(k, n)
        line = f"all automatic checks {k}/{n}, 95% Wilson interval {lo:.0%}-{hi:.0%}"
        if len(per_case) == n:
            lo, hi = wilson(every, n)
            line += f"; every check {every}/{n}, {lo:.0%}-{hi:.0%}"
        cis.setdefault(line, []).append(key.upper())
    out += ["With so few conversations a rate is only a rough guide: " +
            "; ".join(f"{' and '.join(keys)}: {line}" for line, keys in cis.items()) + ".", ""]
    out += ["Runs: " + "; ".join(f"{label} `{run_id}`, code `{code}`" +
                                 (" (the final runs' code)" if code in final_code else " (**not** the final runs' code)")
                                 for label, _, run_id, code, *_ in profiles) + ".", "",
            "Validation of the hand judgments: " + ("; ".join(problems) or "no problems") + ".", ""]
    if len(profiles) == 2:
        a, b = profiles[0][4], profiles[1][4]
        both = [c for c in cases if c in a and c in b]
        differ = [c for c in both if [t.reply for t in a[c].turns] != [t.reply for t in b[c].turns]]
        out += [f"Replies byte for byte the same under both profiles: {len(both) - len(differ)} of {len(both)} "
                "conversations" + (f"; they differ in {', '.join(differ)}." if differ else "."), ""]
    heads, body = ["Case", "Category", "Conversation"], []
    for _, key, *_ in profiles:
        heads += [f"{key.upper()}: result", f"{key.upper()}: facts", f"{key.upper()}: faults; retries"]
    for cid, case in cases.items():
        row = [cid, case["category"], case["title"]]
        for *_, runs, results, per_case in profiles:
            r, j = results.get(cid), per_case.get(cid)
            if r is None:
                row += ["not run", "-", "-"]
                continue
            att = runs[cid].attempts
            opened = any(a.get("breaker_after") == "OPEN" for a in att)
            row += ["pass" if r["passed"] else
                    "FAIL: " + ", ".join(dict.fromkeys(c["check"] for c in r["failed_checks"])),
                    f"{j['facts'] - len(j['misses'])}/{j['facts']}" if j else "not judged",
                    f"{sum(1 for a in att if a.get('injected_fault'))}; {sum(1 for a in att if a['attempt'] > 1)}" +
                    ("; breaker opened" if opened else "")]
        body.append(row)
    out += ["### Every unseen conversation", "", table(heads, body), ""]
    failed: dict[tuple, list[str]] = {}
    for _, key, *_, results, per_case in profiles:
        for cid, r in results.items():
            for c in r["failed_checks"]:
                failed.setdefault((cid, c["turn"] or "-", c["check"], c["detail"]), []).append(key.upper())
        for j in per_case.values():
            for m in j["misses"]:
                failed.setdefault((m["case"], m["turn"], f"must_include: {m['fact']}", m["why"]), []).append(key.upper())
    out += ["### Failed checks and facts left out", "",
            table(["Profile", "Case", "Turn", "Check or fact", "Detail"], [[", ".join(p), *k] for k, p in failed.items()])
            if failed else "None.", ""]
    notes = [(key.upper(), cid, text) for key, by_case in judged.get("notes", {}).items()
             for cid, text in by_case.items()]
    if notes:
        out += ["Notes of the hand check:", ""] + [f"- {cid} ({key}): {text}" for key, cid, text in notes] + [""]
    return out


def pii_hits(rel: str) -> int:
    """The personal-detail scan of test-data/tests/validate_test_data.py (scan_log): one hit per line and canary."""
    canaries = [c.lower() for c in GLOBAL["log_must_not_contain"]]
    text = (ROOT / rel).read_text(encoding="utf-8", errors="replace")
    return sum(1 for line in text.lower().splitlines() for c in canaries if c in line)


def final_regression_doc(finals: list[tuple]) -> list[str]:
    """Checklist SM-19 on its own page: how the final regression was run, the unit tests, the personal-detail scan of
    both logs, the summary table and every case under both profiles."""
    import xml.etree.ElementTree as ET

    out = ["# The final regression (generated)", "",
           "Generated by `python scripts/task7_report.py` from the unedited logs named below (checklist SM-19); do not "
           "edit by hand. The same summary is in [task7_evidence.md](task7_evidence.md).", "",
           "## How it was run", "",
           "On the frozen final code (one `code_sha256` in both run headers), Qwen3-4B-Instruct-2507 in float32 on the "
           "CPU, with `HF_HUB_OFFLINE=1` and a fresh runtime directory for each profile:", "", "```",
           "python -m pytest tests -q --junitxml logs/final_pytest.xml",
           "python test-data/tests/validate_test_data.py --log logs/final_p0_runs.jsonl",
           "python test-data/tests/validate_test_data.py --log logs/final_p1_runs.jsonl",
           "SM_RUNTIME_DIR=runtime/final_p0 python scripts/task5_suite.py --profile P0_clean --log "
           "logs/final_p0_runs.jsonl",
           "SM_RUNTIME_DIR=runtime/final_p1 python scripts/task5_suite.py --profile P1_random --log "
           "logs/final_p1_runs.jsonl", "```", "",
           "## Unit tests and the personal-detail scan", ""]
    xml = ROOT / PYTEST_XML
    if xml.exists():
        suite = ET.parse(xml).getroot()
        suite = suite if suite.tag == "testsuite" else suite.find("testsuite")
        n, failed = int(suite.get("tests", 0)), int(suite.get("failures", 0)) + int(suite.get("errors", 0))
        out += [f"Unit tests ([`{PYTEST_XML}`](../{PYTEST_XML})): {n - failed - int(suite.get('skipped', 0))} of {n} "
                f"passed, {failed} failed, {suite.get('skipped', 0)} skipped, at {suite.get('timestamp', '-')}.", ""]
    else:
        out += [f"Unit tests: `{PYTEST_XML}` not written yet.", ""]
    rows = [[f"[`{rel}`](../{rel})", len(GLOBAL["log_must_not_contain"]), pii_hits(rel)]
            for rel in (P0_LOG, FINAL_LOG) if (ROOT / rel).exists()]
    out += [table(["Log", "Personal details checked (test plan `log_must_not_contain`)", "Found"], rows), ""]
    out += regression_section(finals)
    out += ["## Every case under both profiles", "",
            "*Result*: every automatic check passed (pass) or the checks that failed; *facts*: must_include facts met "
            "of the case's facts (hand check); *faults; retries*: injected tool faults and repeated attempts.", ""]
    rows = []
    for cid in CORE:
        row = [cid, CASES[cid]["category"]]
        for _, _, runs, results, judged in finals:
            r = results.get(cid)
            if r is None:
                row += ["not run", "-", "-"]
                continue
            j = judged["per_case"].get(cid)
            att = runs[cid].attempts
            opened = any(a.get("breaker_after") == "OPEN" for a in att)
            row += ["pass" if r["passed"] else "FAIL: " + ", ".join(c["check"] for c in r["failed_checks"]),
                    f"{j['facts'] - len(j['misses'])}/{j['facts']}" if j else "not judged",
                    f"{sum(1 for a in att if a.get('injected_fault'))}; {sum(1 for a in att if a['attempt'] > 1)}"
                    + ("; breaker opened" if opened else "")]
        rows.append(row)
    heads = ["Case", "Category"]
    for label, *_ in finals:
        short = label.split(" ")[0]
        heads += [f"{short}: result", f"{short}: facts", f"{short}: faults; retries"]
    out += [table(heads, rows), ""]
    return out


def final_cost_section(finals: list[tuple]) -> list[str]:
    """Checklist SM-24: the monthly cost of the final workload, from the final runs' tokens and LLM time, with the
    prices and assumptions of Task 5(c) (task5_report.py), next to Task 5's E3, the basis of its estimate. Each run's
    LLM time is priced on the machine it was measured on (its run header): the CPU VM of Task 5(c), or, for runs on the
    BITS Prayogshala GPU, the hourly rate the lab charged (task5_prices.json, 'gpu')."""
    import math

    from task5_report import (CONVERSATIONS_PER_FLAT_MONTH, DAYS_PER_MONTH, FLATS_PER_SOCIETY, HOURS_PER_MONTH,
                              MAX_BUSY, PEAK_HOUR_SHARE, PRICES, SOCIETIES_SCALED, hosted_cached, money, per_case,
                              vm_hour)

    def device_of(events: list[dict]) -> str:
        head = next((e for e in events if e["event"] == "run_header"), {})
        return (head.get("llm") or {}).get("device") or "cpu"

    def server(device: str, currency: str) -> tuple[str, float]:
        if device.startswith("cuda") and PRICES.get("gpu"):
            return "GPU (A40), lab rate", PRICES["gpu"]["per_hour"][currency]
        return f"VM `{PRICES['vm']['sku']}`", vm_hour(currency)["payg"]

    out = ["## Monthly cost of the final workload (checklist SM-24)", "",
           f"Measured means per conversation (one case of the suite = one conversation) from the final runs, next to "
           f"Task 5's run E3 (the same model and cache on the Task 5 code, P0), which Task 5(c) priced. The workload "
           f"is Task 5's: {FLATS_PER_SOCIETY} flats x {CONVERSATIONS_PER_FLAT_MONTH:g} conversations a month, "
           f"{PEAK_HOUR_SHARE:.0%} of a day's conversations in the busiest hour, servers kept at most {MAX_BUSY:.0%} "
           f"busy in that hour, {SOCIETIES_SCALED} societies for the scale-out. Each run's LLM time is priced on the "
           f"machine it was measured on: E3 ran on the test machine's CPU, priced as an Azure VM "
           f"`{PRICES['vm']['sku']}` pay-as-you-go (list prices retrieved {PRICES['retrieved']}); the final runs ran on "
           f"the BITS Prayogshala A40 GPU, priced at the rate the lab charged "
           f"(USD {PRICES['gpu']['per_hour']['USD']:.3f} an hour, an academic rate, not a cloud list price; "
           "[task5_prices.json](task5_prices.json)). These are estimates from measured times, not a measured bill.", ""]
    e3_events = read_events([ROOT / E3_LOG]) if (ROOT / E3_LOG).exists() else []
    e3 = latest_runs(e3_events) if e3_events else {}
    configs = [("Task 5, E3 (Task 5 code, P0)", e3, device_of(e3_events))] + \
              [(label, runs, device_of(events)) for label, events, runs, _, _ in finals if runs]
    per_society = FLATS_PER_SOCIETY * CONVERSATIONS_PER_FLAT_MONTH
    rows, cost_rows = [], []
    for label, runs, device in configs:
        ids = [c for c in CORE if c in runs]
        if not ids:
            continue
        u = [per_case(runs[c]) for c in ids]
        tot = {k: sum(r[k] for r in u) for k in u[0]}
        n = len(ids)
        llm_s = tot["llm_s"] / n
        rows.append([label, device, n, f"{tot['calls'] / n:.2f}", round(tot["prompt"] / n), round(tot["cached"] / n),
                     round(tot["output"] / n), f"{llm_s:.0f} s", f"{tot['wall_s'] / n:.0f} s"])
        for currency in ("INR", "USD"):
            name, price = server(device, currency)
            servers = [max(1, math.ceil(monthly / DAYS_PER_MONTH * PEAK_HOUR_SHARE * llm_s / (3600 * MAX_BUSY)))
                       for monthly in (per_society, per_society * SOCIETIES_SCALED)]
            cost_rows.append([label, name, currency, money(llm_s / 3600 * price, currency),
                              money(per_society * llm_s / 3600 * price, currency), servers[0],
                              money(servers[0] * HOURS_PER_MONTH * price, currency), servers[1],
                              money(servers[1] * HOURS_PER_MONTH * price, currency)])
    out += [table(["Run", "Device", "Conversations", "LLM calls", "Prompt tokens", "From the cache", "Output tokens",
                   "LLM time", "Turn time"], rows), "",
            "Per conversation: busy-time cost (the LLM time at the hourly price); per month: busy-time cost of one "
            "society, and the always-on servers the busiest hour needs, for one society and for "
            f"{SOCIETIES_SCALED} societies.", "",
            table(["Run", "Priced as", "Currency", "Busy-time cost per conversation", "Busy-time cost a month, one society",
                   "Servers, one society", "Always-on servers a month, one society", f"Servers, {SOCIETIES_SCALED} societies",
                   f"Always-on servers a month, {SOCIETIES_SCALED} societies"], cost_rows), ""]
    rows = []
    for label, runs, _ in configs:
        ids = [c for c in CORE if c in runs]
        if not ids:
            continue
        prompt = cached = output = 0
        for c in ids:
            seen = set()
            for e in [e for e in runs[c].events if e["event"] == "llm_call"]:
                prompt += e["prompt_tokens"]
                output += e["completion_tokens"]
                cached += hosted_cached(e, e.get("stage") in seen)
                seen.add(e.get("stage"))
        for model in PRICES["hosted"]:
            p = {k: v["INR"] / 1e6 for k, v in model["per_million_tokens"].items()}
            per = ((prompt - cached) * p["input"] + cached * p["cached_input"] + output * p["output"]) / len(ids)
            rows.append([label, model["model"], money(per, "INR"), money(per * per_society, "INR")])
    out += ["The same tokens at hosted-API list prices with the providers' automatic prompt caching (Task 5's rules, "
            "`hosted_cached()`), as a reference: these models were not tested.", "",
            table(["Run", "Hosted model", "Per conversation", "One society a month"], rows), ""]
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default="docs/task7_evidence.md")
    parser.add_argument("--packets", default="docs/task7_rating_packets.md")
    parser.add_argument("--regression", default="docs/final_regression.md")
    args = parser.parse_args()
    events, runs = load_final()
    results = final_results(runs)
    p0_events, p0_runs = load_final(P0_LOG)
    p0_results = final_results(p0_runs)
    # P0 was judged first; a P1 case whose replies are byte for byte those of P0 takes the P0 judgment.
    p0_judged = must_include(p0_runs, "p0") if p0_runs else {"per_case": {}, "problems": []}
    judged = must_include(runs, "final", (("this code under P0", p0_runs, p0_judged),) if p0_runs else ())
    finals = [("P0 (no faults)", p0_events, p0_runs, p0_results, p0_judged),
              ("P1 (20% random faults, seed 121; the submitted run)", events, runs, results, judged)]
    items = sample(runs)
    rated = ratings(items)
    team = team_ratings(items)
    lines = ["# Task 7 evidence (generated)", "",
             "Generated by `python scripts/task7_report.py` from the logs named below; do not edit by hand. The "
             "write-up is [task7_quality_failures.md](task7_quality_failures.md) and the report is "
             "[report/report.md](report/report.md).", ""]
    lines += runs_section(events, runs)
    lines += results_section(runs, results, judged)
    lines += regression_section(finals)
    lines += unseen_section(finals)
    lines += backend_section(runs)
    lines += nlu_section(runs)
    lines += compare_section(runs, judged)
    lines += must_include_section(judged)
    if p0_judged["problems"]:
        lines += ["P0 hand-check problems: " + "; ".join(p0_judged["problems"]), ""]
    lines += quality_section(items, rated)
    lines += team_section(items, rated, team)
    lines += proofs_section()
    lines += console_section()
    lines += final_cost_section(finals)
    lines += logs_section()
    (ROOT / args.out).write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    print(f"wrote {args.out}")
    (ROOT / args.regression).write_text("\n".join(final_regression_doc(finals)).rstrip() + "\n", encoding="utf-8")
    print(f"wrote {args.regression}")
    if items:
        (ROOT / args.packets).write_text("\n".join(packets(runs, items)).rstrip() + "\n", encoding="utf-8")
        print(f"wrote {args.packets} ({len(items)} packets)")
        for path in team_sheets(items):
            print(f"wrote {path.relative_to(ROOT).as_posix()} (a blank sheet for one team member)")


if __name__ == "__main__":
    main()
