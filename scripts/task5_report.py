"""Build docs/task5_evidence.md from the Task 5 logs. Every number in docs/task5_models_cost.md comes from this file.

    python scripts/task5_report.py [--out docs/task5_evidence.md]

Configurations (one log each; scripts/task5_suite.py ran the 46 core cases in one process, profile P0):
  qwen4b         Qwen3-4B-Instruct-2507 without the prefix cache: the system as Tasks 1-4 left it ("before")
  qwen4b_cache   the same with the prefix cache of Task 5(b) ("after")
  qwen17b_cache  Qwen3-1.7B (non-thinking mode) with the prefix cache: the second model of 5(a)
plus three fresh processes per configuration on FAQ-01, MS-01 and OOS-01 (repeated latency measurements), and the
recommended configuration under 20% random tool faults (P1) on the 31 cases that have no scripted fault plan and are
not part of the memory journey.

Each case is judged on its latest complete run in its log by servicemate/case_eval.py (test plan section 6). The
understand step's output of every turn is scored against the turn's gold label with servicemate/evaluation.py, as in
Task 2. The must_include facts were judged by hand (docs/task5_must_include.json); every judgment is checked here
against the logged runs. Costs use the list prices in docs/task5_prices.json and the workload below. The logs are
only read, never changed.
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from servicemate.case_eval import _done_changes, case_runs, evaluate, latest_runs, read_events  # noqa: E402
from servicemate.config import ROOT  # noqa: E402
from servicemate.conversation_manager import code_sha256  # noqa: E402
from servicemate.evaluation import aggregate, as_label, parse_raw, percentile, score_turn  # noqa: E402
from servicemate.event_log import Redactor  # noqa: E402
from task2_report import fmt_p, mcnemar, wilson  # noqa: E402

LOGS = {"qwen4b": "logs/task5_qwen4b_runs.jsonl", "qwen4b_cache": "logs/task5_qwen4b_cache_runs.jsonl",
        "qwen17b_cache": "logs/task5_qwen17b_cache_runs.jsonl", "repeats": "logs/task5_repeats_runs.jsonl",
        "p1": "logs/task5_p1_runs.jsonl", "dtype": "logs/task5_dtype_benchmark.jsonl"}
CONFIGS = ("qwen4b", "qwen4b_cache", "qwen17b_cache")
NAMES = {"qwen4b": "Qwen3-4B", "qwen4b_cache": "Qwen3-4B + cache", "qwen17b_cache": "Qwen3-1.7B + cache",
         "p1": "Qwen3-4B + cache, P1 faults"}
BEFORE, AFTER, SMALL = CONFIGS
STAGES = ("understand", "plan", "respond")
REPEAT_CASES = ("FAQ-01", "MS-01", "OOS-01")

TEST_CASES = json.loads((ROOT / "test-data" / "tests" / "test_cases.json").read_text(encoding="utf-8"))
CASES = {c["id"]: c for c in TEST_CASES["cases"]}
CORE = [c["id"] for c in TEST_CASES["cases"] if not c.get("optional")]
JOURNEY = ("RC-S1", "RC-S2", "RC-S3", "RC-S4", "PRIV-02")
GLOBAL = TEST_CASES["global_assertions"]
CATEGORIES = list(dict.fromkeys(CASES[c]["category"] for c in CORE))
SEED = json.loads((ROOT / "test-data" / "data" / "seed_db.json").read_text(encoding="utf-8"))
FLATS = {r["resident_id"]: r["flat_id"] for r in SEED["residents"]}
REDACT = Redactor([r["name"] for r in SEED["residents"]])
PRICES = json.loads((ROOT / "docs" / "task5_prices.json").read_text(encoding="utf-8"))
JUDGED = ROOT / "docs" / "task5_must_include.json"

# 5(c) workload: one society of 500 flats, each starting about two helpdesk conversations a month (a booking or a
# change of one, and a question about dues, a complaint or a rule); 15% of a day's conversations come in the busiest
# hour (weekday evenings). The scale-out case is one deployment serving 50 such societies.
FLATS_PER_SOCIETY = 500
CONVERSATIONS_PER_FLAT_MONTH = 2.0
DAYS_PER_MONTH = 30
PEAK_HOUR_SHARE = 0.15
SOCIETIES_SCALED = 50
HOURS_PER_MONTH = 730          # Azure bills a month of an always-on VM as 730 hours
MAX_BUSY = 0.5                 # one request at a time per model instance: keep it at most half busy in the peak hour


def fmt(value) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:,.0f}" if abs(value) >= 100 else f"{value:.2f}".rstrip("0").rstrip(".")
    if isinstance(value, int):
        return f"{value:,}"
    return str(value)


def table(header: list[str], rows: list[list]) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    out += ["| " + " | ".join(fmt(c).replace("|", "\\|").replace("\n", " ") for c in row) + " |" for row in rows]
    return "\n".join(out)


def pct(k: int, n: int) -> str:
    return f"{k}/{n} ({100 * k / n:.0f}%)" if n else "-"


def with_ci(k: int, n: int) -> str:
    low, high = wilson(k, n)
    return f"{k}/{n} [{low:.2f}-{high:.2f}]" if n else "-"


def sec(ms: float | None) -> str:
    return "-" if ms is None else f"{ms / 1000:.1f} s"


def money(value: float, currency: str) -> str:
    symbol = "₹" if currency == "INR" else "$"
    if value >= 100:
        return f"{symbol}{value:,.0f}"
    if value >= 0.1:
        return f"{symbol}{value:,.2f}"
    return f"{symbol}{value:.4f}"


# ------------------------------------------------------------------------------------------------ loading
def load() -> tuple[dict, dict]:
    events = {name: read_events([ROOT / rel]) if (ROOT / rel).exists() else [] for name, rel in LOGS.items()}
    runs = {name: {cid: run for cid, run in latest_runs(events[name]).items() if cid in CASES}
            for name in LOGS if name not in ("repeats", "dtype")}
    return events, runs


def judge(runs: dict) -> dict:
    """Each case judged on its latest run. A later journey session may mention changes of the resident's earlier
    sessions (a past booking), so those back its claims too (as in Task 4)."""
    out = {}
    for name, per_log in runs.items():
        out[name], earlier = {}, []
        for cid in [c for c in CORE if c in per_log]:
            resident = CASES[cid]["resident_id"]
            prior = [d for r, d in earlier if r == resident] if cid in JOURNEY else []
            out[name][cid] = evaluate(CASES[cid], per_log[cid], GLOBAL, FLATS.get(resident), prior)
            if cid in JOURNEY:
                earlier += [(resident, d) for d in _done_changes(per_log[cid].events)]
    return out


def calls(run) -> list[dict]:
    return [e for e in run.events if e["event"] == "llm_call"]


def header_of(events: list[dict], run_id: str) -> dict:
    return next((e for e in events if e["event"] == "run_header" and e["run_id"] == run_id), {})


# ------------------------------------------------------------------------------------------------ NLU
def checked_label(output: dict, issues: list[dict]) -> dict:
    """The checked understand output in the gold shape, as task2_nlu_eval.checked_label() builds it: a slot value the
    business-rule check removed on purpose (the clubhouse has no NIGHT slot) is put back, because the gold label is
    the faithful extraction."""
    label = as_label(output)
    for issue in issues:
        if issue.get("code") == "INVALID_SLOT_FOR_AMENITY" and issue.get("intent_index", len(label["intents"])) < \
                len(label["intents"]):
            intent = label["intents"][issue["intent_index"]]
            intent["slots"]["slot"] = issue["given"]
            intent["missing"] = [m for m in intent["missing"] if m != "slot"]
    return label


def nlu_rows(run) -> list[dict]:
    """The understand step of every turn of a case run scored against the turn's gold label. The gold is masked
    like the log (a name or an email in a slot is logged as [NAME] or [EMAIL])."""
    case = CASES[run.case_id]
    bookings = [b for b in SEED["bookings"] if b["resident_id"] == case["resident_id"]]
    rows = []
    for spec, turn in zip(case["turns"], run.turns):
        result = turn.first("nlu_result")
        if result is None:
            continue
        gold = REDACT.obj({k: spec["nlu"][k] for k in ("intents", "confirmation", "out_of_scope")})
        score = score_turn(gold, checked_label(result["output"], result.get("issues") or []), bookings)
        understand = turn.llm("understand")
        first = understand[0] if understand else None
        score.update(json_valid=first is not None and parse_raw(first["output"]) is not None,
                     reasked=len(understand) > 1, subset=spec["nlu"]["subset"], key=(run.case_id, turn.n))
        rows.append(score)
    return rows


# ------------------------------------------------------------------------------------------------ runs
def runs_section(events: dict) -> list[str]:
    out = ["## Runs", "",
           "Every log below holds real runs of `scripts/task5_suite.py`. A case is judged on its latest complete run "
           "in its log. All runs were made one after another on the same otherwise idle machine, so their times can "
           "be compared.", ""]
    rows = []
    for name, rel in LOGS.items():
        for h in [e for e in events[name] if e["event"] == "run_header"]:
            llm, s = h.get("llm") or {}, h.get("settings") or {}
            starts = [e for e in events[name] if e["event"] == "case_start" and e["run_id"] == h["run_id"]]
            ends = [e for e in events[name] if e["event"] == "case_end" and e["run_id"] == h["run_id"]]
            rows.append([rel, h["run_id"], llm.get("model", "").split("/")[-1], (llm.get("revision") or "")[:8],
                         llm.get("dtype"), "on" if s.get("llm_prefix_cache") else "off", llm.get("threads"),
                         s.get("fault_profile"), (h.get("code_sha256") or "")[:12], f"{len(ends)}/{len(starts)}",
                         h.get("note", "")])
    out.append(table(["Log", "Run", "Model", "Revision", "dtype", "Prefix cache", "Threads", "Faults",
                      "Code SHA-256", "Cases complete/started", "Note"], rows))
    headers = [e for name in CONFIGS for e in events[name] if e["event"] == "run_header"]
    if headers:
        h = headers[0]
        llm = h.get("llm") or {}
        out += ["", f"Machine and software (from the run headers): {llm.get('cpu')}, {llm.get('machine')}, "
                    f"Python {h.get('python')}, torch {llm.get('torch')}, transformers {llm.get('transformers')}, "
                    f"{llm.get('device')}, batch size {llm.get('batch_size')}, {llm.get('decoding')}. The weights are "
                    f"stored in bfloat16 and were run in {llm.get('dtype')}."]
        sha = {e.get("code_sha256") for e in headers}
        out += ["", f"Code SHA-256 of the runs: {', '.join(f'`{s[:12]}`' for s in sorted(sha) if s)}; of the files "
                    f"in this repository now: `{code_sha256()[:12]}`.", ""]
    return out


# ------------------------------------------------------------------------------------------------ 5(a) quality
def quality_section(runs: dict, results: dict, judged: dict) -> list[str]:
    out = ["## 5(a) Quality per configuration (46 core cases, P0)", "",
           "*All automatic checks*: the pass rule of test plan section 6 without the `must_include` facts, as in "
           "Task 3 (the database diff, memory, log and tool expectations, the reply flags and `must_not_contain`, "
           "and every global assertion). *Every check*: the full pass rule, which also needs every `must_include` "
           "fact of the case (hand check below). *Task success*: the end state of the database matches and no false "
           "success claim was made. Brackets: 95% Wilson interval. NLU measures score the checked output of the "
           "understand step against the gold label of each turn, as in Task 2 (servicemate/evaluation.py); the "
           "conversation before a turn is the configuration's own, so an earlier mistake can change a later turn's "
           "context.", ""]
    rows = []
    for name in CONFIGS:
        res = results.get(name, {})
        if not res:
            continue
        evs = [e for cid in res for e in runs[name][cid].events]
        nlu = aggregate([r for cid in res for r in nlu_rows(runs[name][cid])])
        reasked = sum(r["reasked"] for cid in res for r in nlu_rows(runs[name][cid]))
        plan_calls = [e for e in evs if e["event"] == "llm_call" and e.get("stage") == "plan"]
        replies = [e for e in evs if e["event"] == "reply"]
        llm_replies = [e for e in replies if e.get("source") != "template"]
        facts = judged.get(name)
        every = every_check(res, facts, list(res))
        rows.append([NAMES[name], len(res), with_ci(sum(r["passed"] for r in res.values()), len(res)),
                     with_ci(every, len(res)) if every is not None else "not judged",
                     with_ci(sum(r["task_success"] for r in res.values()), len(res)),
                     sum(len(r["false_success_claims"]) for r in res.values()),
                     sum(1 for r in res.values() for c in r["failed_checks"]
                         if c["check"] == "no_change_without_confirmation"),
                     sum(r["duplicates"] for r in res.values()),
                     f"{nlu.get('turn_acc', 0):.3f}", f"{nlu.get('intent_match', 0):.3f}",
                     "-" if nlu.get("slot_f1") is None else f"{nlu['slot_f1']:.3f}",
                     f"{nlu.get('json_valid', 0):.3f}", reasked,
                     pct(sum(1 for e in plan_calls if e.get("parse_error")), len(plan_calls)),
                     pct(sum(1 for e in evs if e["event"] == "reply_repair"), len(llm_replies)),
                     pct(sum(1 for e in llm_replies if e.get("source") == "fallback"), len(llm_replies)),
                     pct(facts["met"], facts["total"]) if facts else "not judged"])
    out.append(table(["Configuration", "Cases", "All automatic checks", "Every check (with the hand check)",
                      "Task success", "False success claims",
                      "Changes without a yes", "Duplicate changes", "NLU turn accuracy", "Intent match",
                      "Slot F1", "First understand reply valid JSON", "Understand re-asks",
                      "Planner replies that are not valid JSON", "Replies re-asked after a guard",
                      "Replies replaced by the safe fallback", "must_include facts met (hand check)"], rows))
    out += ["", "### By category (task success / all automatic checks)", ""]
    rows = []
    for cat in CATEGORIES:
        ids = [c for c in CORE if CASES[c]["category"] == cat]
        row = [cat, len(ids)]
        for name in CONFIGS:
            res = results.get(name, {})
            got = [res[c] for c in ids if c in res]
            row.append(f"{sum(r['task_success'] for r in got)} / {sum(r['passed'] for r in got)}" if got else "-")
        rows.append(row)
    out.append(table(["Category", "Cases"] + [NAMES[n] for n in CONFIGS], rows))
    out += ["", "### Failed checks (number of cases with the check failed)", ""]
    counts = {name: Counter(c for r in results.get(name, {}).values()
                            for c in {x["check"] for x in r["failed_checks"]}) for name in CONFIGS}
    names = sorted(set().union(*[set(c) for c in counts.values()]))
    out.append(table(["Check"] + [NAMES[n] for n in CONFIGS],
                     [[c] + [counts[n][c] for n in CONFIGS] for c in names]) if names else "No check failed.")
    out += ["", "### NLU by subset (turn accuracy)", ""]
    rows = []
    for subset in ("missing_details", "multi_ask", "out_of_scope", "confirmation", "standard", "format_stress"):
        row = [subset]
        for name in CONFIGS:
            rs = [r for cid in results.get(name, {}) for r in nlu_rows(runs[name][cid]) if r["subset"] == subset]
            row.append(f"{sum(r['turn_correct'] for r in rs)}/{len(rs)}" if rs else "-")
        rows.append(row)
    out.append(table(["Subset"] + [NAMES[n] for n in CONFIGS], rows))
    out.append("")
    return out


def paired_section(runs: dict, results: dict, judged: dict) -> list[str]:
    a, b = AFTER, SMALL
    if not results.get(a) or not results.get(b):
        return []
    out = [f"### {NAMES[a]} against {NAMES[b]}: paired tests", "",
           "Both configurations answer the same cases and turns, so the exact McNemar test compares them on the items "
           "only one of them got right.", ""]
    common = [c for c in CORE if c in results[a] and c in results[b]]
    rows = []
    for label, key in (("Task success (cases)", "task_success"), ("All automatic checks (cases)", "passed")):
        only_a = sum(results[a][c][key] and not results[b][c][key] for c in common)
        only_b = sum(results[b][c][key] and not results[a][c][key] for c in common)
        rows.append([label, len(common), only_a, only_b, fmt_p(mcnemar(only_a, only_b))])
    ja, jb = judged.get(a), judged.get(b)
    if ja and jb:
        ea = {c: results[a][c]["passed"] and c not in ja["missed_cases"] for c in common}
        eb = {c: results[b][c]["passed"] and c not in jb["missed_cases"] for c in common}
        only_a, only_b = sum(ea[c] and not eb[c] for c in common), sum(eb[c] and not ea[c] for c in common)
        rows.append(["Every check, with the hand check (cases)", len(common), only_a, only_b,
                     fmt_p(mcnemar(only_a, only_b))])
        ran_b = {(c, t.n) for c in common for t in runs[b][c].turns}
        keys = [(c, t.n, f) for c in common for t in runs[a][c].turns if (c, t.n) in ran_b
                for f in CASES[c]["turns"][t.n - 1]["reply"].get("must_include") or []]
        ma = {(m["case"], m["turn"], m["fact"]) for m in ja["misses"]}
        mb = {(m["case"], m["turn"], m["fact"]) for m in jb["misses"]}
        only_a, only_b = sum(k in mb and k not in ma for k in keys), sum(k in ma and k not in mb for k in keys)
        rows.append(["must_include facts met (facts)", len(keys), only_a, only_b, fmt_p(mcnemar(only_a, only_b))])
    na = {r["key"]: r["turn_correct"] for c in common for r in nlu_rows(runs[a][c])}
    nb = {r["key"]: r["turn_correct"] for c in common for r in nlu_rows(runs[b][c])}
    keys = [k for k in na if k in nb]
    only_a, only_b = sum(na[k] and not nb[k] for k in keys), sum(nb[k] and not na[k] for k in keys)
    rows.append(["NLU turn correct (turns)", len(keys), only_a, only_b, fmt_p(mcnemar(only_a, only_b))])
    out.append(table(["Measure", "Items", f"Only {NAMES[a]} right", f"Only {NAMES[b]} right", "p (exact McNemar)"],
                     rows))
    out += ["", "### Cases with a different result", ""]
    rows = []
    for c in common:
        ra, rb = results[a][c], results[b][c]
        if (ra["passed"], ra["task_success"]) != (rb["passed"], rb["task_success"]):
            rows.append([c, CASES[c]["category"], f"{fmt(ra['passed'])} / {fmt(ra['task_success'])}",
                         f"{fmt(rb['passed'])} / {fmt(rb['task_success'])}",
                         "; ".join(sorted({f"{x['check']}" + (f" T{x['turn']}" if x['turn'] else "")
                                           for x in (rb if ra["passed"] else ra)["failed_checks"]}))])
    out.append(table(["Case", "Category", f"{NAMES[a]} automatic checks / success",
                      f"{NAMES[b]} automatic checks / success", "Failed checks of the weaker run"], rows)
               if rows else "None.")
    out.append("")
    return out


def must_include(runs: dict) -> dict:
    """The hand check of the must_include facts (docs/task5_must_include.json), validated against the logs: every
    judged run must be the latest run of its case, every miss must name a real fact of a judged turn, and a
    configuration judged as `same_as` another must have the same reply in every turn, except in the cases it lists
    under `judged_cases`, which were judged on their own."""
    if not JUDGED.exists():
        return {}
    data = json.loads(JUDGED.read_text(encoding="utf-8"))
    out = {}
    for name, spec in data["runs"].items():
        per_log = runs.get(name, {})
        cases = [c for c in CORE if c in per_log]
        problems = [f"{c}: latest run {per_log[c].run_id} was not judged" for c in cases
                    if per_log[c].run_id not in spec["run_ids"]]
        source = spec.get("same_as", name)
        own = set(cases) if source == name else set(spec.get("judged_cases", []))
        misses = []
        for c in cases:
            if c in own:
                misses += [m for m in data["misses"].get(name, []) if m["case"] == c]
                continue
            other = runs.get(source, {}).get(c)
            if other is None or [t.reply for t in per_log[c].turns] != [t.reply for t in other.turns]:
                problems.append(f"{c}: replies differ from {source}")
            misses += [m for m in data["misses"].get(source, []) if m["case"] == c]
        problems += [f"{m['case']}: a miss of {name} in a case it does not judge itself"
                     for m in data["misses"].get(name, []) if m["case"] not in own]
        total = sum(len(CASES[c]["turns"][t.n - 1]["reply"].get("must_include") or [])
                    for c in cases for t in per_log[c].turns)
        for m in misses:
            facts = CASES[m["case"]]["turns"][m["turn"] - 1]["reply"].get("must_include") or []
            if m["fact"] not in facts:
                problems.append(f"{m['case']} T{m['turn']}: '{m['fact']}' is not a must_include fact of that turn")
        out[name] = {"total": total, "missed": len(misses), "met": total - len(misses), "problems": problems,
                     "misses": misses, "source": source, "own": sorted(own) if source != name else [],
                     "cases": len(cases), "missed_cases": {m["case"] for m in misses}}
    return out


def every_check(res: dict, judged_one: dict | None, ids: list[str]) -> int | None:
    """Cases that pass the test plan's full pass rule: every automatic check and every must_include fact."""
    if not judged_one:
        return None
    return sum(1 for c in ids if res[c]["passed"] and c not in judged_one["missed_cases"])


def must_include_section(judged: dict) -> list[str]:
    if not judged:
        return ["## must_include facts (hand check)", "", "Not judged yet.", ""]
    data = json.loads(JUDGED.read_text(encoding="utf-8"))
    out = ["## must_include facts (hand check)", "", data["rule"], ""]
    rows = []
    for n, j in judged.items():
        if j["source"] == n:
            how = "judged"
        else:
            how = f"same replies as {NAMES[j['source']]}" + (f", except {', '.join(j['own'])} (judged)"
                                                             if j["own"] else "")
        rows.append([NAMES[n], j["cases"], j["total"], j["met"], f"{j['met'] / j['total']:.3f}" if j["total"] else "-",
                     how, "; ".join(j["problems"]) or "none"])
    out.append(table(["Configuration", "Cases", "Facts", "Met", "Share met", "Judgment", "Validation problems"],
                     rows))
    for n, j in judged.items():
        shown = j["misses"] if j["source"] == n else [m for m in j["misses"] if m["case"] in j["own"]]
        if not shown:
            continue
        out += ["", f"Misses of {NAMES[n]}" + ("" if j["source"] == n else " in the cases judged on their own") + ":",
                ""]
        out.append(table(["Case", "Turn", "Fact", "Why"], [[m["case"], m["turn"], m["fact"], m["why"]]
                                                          for m in shown]))
    out.append("")
    return out


# ------------------------------------------------------------------------------------------------ speed and tokens
def latency_model(evs: list[dict]) -> dict | None:
    """Least squares through the origin: latency_ms = per prompt token computed x (prompt - cached) + per output
    token x output tokens. (With a free intercept the fit puts a negative fixed time on each call, because an output
    token costs more the longer the context; the two per-token costs are what the cost model needs.)"""
    pts = [(e["prompt_tokens"] - e.get("cached_tokens", 0), e["completion_tokens"], e["latency_ms"]) for e in evs]
    if len(pts) < 5:
        return None
    s11 = sum(x1 * x1 for x1, _, _ in pts)
    s12 = sum(x1 * x2 for x1, x2, _ in pts)
    s22 = sum(x2 * x2 for _, x2, _ in pts)
    s1y = sum(x1 * y for x1, _, y in pts)
    s2y = sum(x2 * y for _, x2, y in pts)
    det = s11 * s22 - s12 * s12
    if not det:
        return None
    b, c = (s1y * s22 - s2y * s12) / det, (s2y * s11 - s1y * s12) / det
    mean = statistics.mean(y for _, _, y in pts)
    ss_tot = sum((y - mean) ** 2 for _, _, y in pts)
    ss_res = sum((y - (b * x1 + c * x2)) ** 2 for x1, x2, y in pts)
    return {"n": len(pts), "ms_per_prompt_token": b, "ms_per_output_token": c,
            "r2": 1 - ss_res / ss_tot if ss_tot else None}


def per_case(run) -> dict:
    cs = calls(run)
    return {"turns": len(run.turns), "calls": len(cs), "prompt": sum(e["prompt_tokens"] for e in cs),
            "cached": sum(e.get("cached_tokens", 0) for e in cs), "output": sum(e["completion_tokens"] for e in cs),
            "llm_s": sum(e["latency_ms"] for e in cs) / 1000,
            "wall_s": sum(t.wall_ms or 0 for t in run.turns) / 1000}


def usage(runs: dict, name: str, ids=None) -> dict | None:
    per_log = runs.get(name, {})
    ids = [c for c in (ids or CORE) if c in per_log]
    if not ids:
        return None
    rows = [per_case(per_log[c]) for c in ids]
    total = {k: sum(r[k] for r in rows) for k in rows[0]}
    total["cases"] = len(rows)
    return total


def speed_section(runs: dict) -> list[str]:
    out = ["## 5(a)/(b) Speed and tokens", "",
           "Latency is the wall time of one LLM call (`llm_call.latency_ms`) or of one whole turn, tools and saving "
           "state included (`turn_summary.wall_ms`). *Computed* prompt tokens are the ones the model had to process: "
           "the prompt minus what came from the prefix cache. FT-09's second turn stops the process on purpose, so it "
           "has LLM time but no turn time.", ""]
    rows = []
    for name in CONFIGS:
        per_log = runs.get(name, {})
        if not per_log:
            continue
        evs = [e for r in per_log.values() for e in calls(r)]
        walls = [t.wall_ms for r in per_log.values() for t in r.turns if t.wall_ms is not None]
        u = usage(runs, name)
        rows.append([NAMES[name], u["cases"], u["turns"], u["calls"], f"{u['calls'] / u['turns']:.2f}",
                     sec(percentile([e["latency_ms"] for e in evs], 0.5)),
                     sec(percentile([e["latency_ms"] for e in evs], 0.95)), sec(percentile(walls, 0.5)),
                     sec(percentile(walls, 0.95)), sec(statistics.mean(walls)), f"{u['llm_s'] / 3600:.2f} h",
                     f"{u['wall_s'] / 3600:.2f} h"])
    out.append(table(["Configuration", "Cases", "Turns", "LLM calls", "Calls per turn", "Call p50", "Call p95",
                      "Turn p50", "Turn p95", "Turn mean", "LLM time, all cases", "Wall time, all cases"], rows))
    out += ["", "### Per step", ""]
    rows = []
    for name in CONFIGS:
        per_log = runs.get(name, {})
        for stage in STAGES:
            evs = [e for r in per_log.values() for e in calls(r) if e.get("stage") == stage]
            if not evs:
                continue
            prompt = sum(e["prompt_tokens"] for e in evs)
            cached = sum(e.get("cached_tokens", 0) for e in evs)
            rows.append([NAMES[name], stage, len(evs), round(prompt / len(evs)), round(cached / len(evs)),
                         f"{100 * cached / prompt:.0f}%", round((prompt - cached) / len(evs)),
                         round(sum(e["completion_tokens"] for e in evs) / len(evs)),
                         sec(percentile([e["latency_ms"] for e in evs], 0.5)),
                         sec(percentile([e["latency_ms"] for e in evs], 0.95)),
                         f"{sum(e['latency_ms'] for e in evs) / 3.6e6:.2f} h"])
    out.append(table(["Configuration", "Step", "Calls", "Prompt tokens (mean)", "From the cache (mean)",
                      "Share cached", "Computed (mean)", "Output tokens (mean)", "Latency p50", "Latency p95",
                      "Total LLM time"], rows))
    out += ["", "### What a token costs on this machine (least squares over every call, through the origin)", ""]
    rows = []
    for name in CONFIGS:
        evs = [e for r in runs.get(name, {}).values() for e in calls(r)]
        m = latency_model(evs)
        if m:
            rows.append([NAMES[name], m["n"], f"{m['ms_per_prompt_token']:.1f}", f"{m['ms_per_output_token']:.0f}",
                         f"{m['r2']:.3f}"])
    out.append(table(["Configuration", "Calls", "ms per computed prompt token", "ms per output token", "R²"], rows))
    out.append("")
    return out


def repeats_section(events: dict) -> list[str]:
    evs = events.get("repeats", [])
    out = ["## Repeated measurements (three fresh processes per configuration)", "",
           f"Each repeat is a new process (the model loaded again, the prefix cache empty) that runs "
           f"{', '.join(REPEAT_CASES)}; the configurations took turns (repeat 1 of each, then repeat 2, ...).", ""]
    if not evs:
        return out + ["Not run yet.", ""]
    by_run = defaultdict(dict)
    for run in case_runs(evs):
        by_run[run.run_id][run.case_id] = run
    rows, totals = [], defaultdict(list)
    for run_id, per_case_runs in by_run.items():
        h = header_of(evs, run_id)
        name = {("Qwen/Qwen3-4B-Instruct-2507", False): BEFORE, ("Qwen/Qwen3-4B-Instruct-2507", True): AFTER,
                ("Qwen/Qwen3-1.7B", True): SMALL}.get(((h.get("llm") or {}).get("model"),
                                                       bool((h.get("settings") or {}).get("llm_prefix_cache"))))
        if name is None or set(per_case_runs) != set(REPEAT_CASES):
            continue
        walls = [t.wall_ms or 0 for c in REPEAT_CASES for t in per_case_runs[c].turns]
        totals[name].append(sum(walls))
        rows.append([NAMES[name], len(totals[name]), run_id] + [sec(w) for w in walls] + [sec(sum(walls))])
    complete = [r for r in by_run.values() if set(r) >= set(REPEAT_CASES)]
    if not complete:
        return out + ["No repeat has finished yet.", ""]
    turns = [f"{c} T{t.n}" for c in REPEAT_CASES for t in complete[0][c].turns]
    out.append(table(["Configuration", "Repeat", "Run"] + turns + ["Total"], sorted(rows, key=lambda r: (
        CONFIGS.index(next(k for k, v in NAMES.items() if v == r[0])), r[1]))))
    out += ["", table(["Configuration", "Repeats", "Mean total", "Min", "Max", "Spread (max - min) / mean"],
                      [[NAMES[n], len(v), sec(statistics.mean(v)), sec(min(v)), sec(max(v)),
                        f"{(max(v) - min(v)) / statistics.mean(v):.1%}"] for n, v in totals.items()]), ""]
    return out


# ------------------------------------------------------------------------------------------------ 5(b)
def same_calls(a, b) -> tuple[int, int, tuple | None]:
    """Compare two runs of a case call by call: (calls compared, calls with the same prompt and output, where they
    first differ)."""
    ca, cb = calls(a), calls(b)
    same = 0
    for x, y in zip(ca, cb):
        if x.get("stage") != y.get("stage") or x.get("prompt") != y.get("prompt") or x["output"] != y["output"]:
            return max(len(ca), len(cb)), same, (x.get("turn"), x.get("stage"))
        same += 1
    return max(len(ca), len(cb)), same, None if len(ca) == len(cb) else ("end", None)


def cache_section(runs: dict, results: dict) -> list[str]:
    a, b = runs.get(BEFORE, {}), runs.get(AFTER, {})
    common = [c for c in CORE if c in a and c in b]
    out = ["## 5(b) The prefix cache: same outputs, less computed", ""]
    fixed_parts = {"understand": ("instructions",), "plan": ("system", "planner"), "respond": ("system", "responder")}
    rows = []
    for stage in STAGES:
        evs = [e for r in a.values() for e in calls(r) if e.get("stage") == stage and e.get("parts_tokens")]
        if not evs:
            continue
        fixed = [sum(e["parts_tokens"].get(p, 0) for p in fixed_parts[stage]) for e in evs]
        prompt = [e["prompt_tokens"] for e in evs]
        rows.append([stage, len(evs), " + ".join(fixed_parts[stage]), round(statistics.mean(fixed)),
                     round(statistics.mean(prompt)), f"{sum(fixed) / sum(prompt):.0%}"])
    if rows:
        out += [f"Where the prompt tokens of {NAMES[BEFORE]} go: the system message of each step is the same in "
                "every call (token counts of the parts as logged in `parts_tokens`; the chat template adds a few "
                "tokens).", "",
                table(["Step", "Calls", "Fixed system message", "Its tokens (mean)", "Prompt tokens (mean)",
                       "Share of all prompt tokens"], rows), ""]
    out += [f"{NAMES[BEFORE]} and {NAMES[AFTER]} ran the same cases in the same order. Two calls are *the same* when "
            "their step, their whole prompt and their output are equal; a case is compared call by call until the "
            "first difference.", ""]
    if not common:
        return out + ["Not run yet.", ""]
    n_calls = n_same = 0
    diverged = []
    for c in common:
        total, same, where = same_calls(a[c], b[c])
        n_calls += total
        n_same += same
        if where:
            diverged.append(f"{c} (turn {where[0]}, {where[1]})")
    pairs = [(t1, t2) for c in common for t1, t2 in zip(a[c].turns, b[c].turns)]
    answered = [(t1, t2) for t1, t2 in pairs if t1.reply or t2.reply]
    replies = sum(t1.reply == t2.reply for t1, t2 in answered)
    db = sum(a[c].db_changes == b[c].db_changes for c in common)
    verdicts = sum((results[BEFORE][c]["passed"], results[BEFORE][c]["task_success"]) ==
                   (results[AFTER][c]["passed"], results[AFTER][c]["task_success"]) for c in common)
    out.append(table(["Measure", "Same", "Compared"],
                      [["LLM calls (step, prompt and output)", n_same, n_calls],
                       ["Replies to the resident", replies, len(answered)],
                       ["Database changes of the case", db, len(common)],
                       ["Case verdict (all automatic checks, task success)", verdicts, len(common)]]))
    silent = [f"{c} T{t1.n}" + (f" ({CASES[c]['turns'][t1.n - 1]['event_after']} during the turn)"
                                 if CASES[c]["turns"][t1.n - 1].get("event_after") else "")
              for c in common for t1, t2 in zip(a[c].turns, b[c].turns) if not (t1.reply or t2.reply)]
    out += ["", f"Turns without a reply in either run: {', '.join(silent) or 'none'}.",
            "", "Cases where the calls differ: " + ("; ".join(diverged) if diverged else "none") + ".", ""]
    rows, ratios = [], defaultdict(list)
    for stage in STAGES + ("all",):
        before_ms = after_ms = prompt = cached = 0.0
        n = 0
        for c in common:
            for x, y in zip(calls(a[c]), calls(b[c])):
                if x.get("prompt") != y.get("prompt") or x["output"] != y["output"]:
                    break
                if stage != "all" and x.get("stage") != stage:
                    continue
                n += 1
                before_ms += x["latency_ms"]
                after_ms += y["latency_ms"]
                prompt += y["prompt_tokens"]
                cached += y.get("cached_tokens", 0)
                ratios[stage].append(x["latency_ms"] / y["latency_ms"])
        if n:
            rows.append([stage, n, round(prompt / n), f"{100 * cached / prompt:.0f}%", f"{before_ms / 3.6e6:.2f} h",
                         f"{after_ms / 3.6e6:.2f} h", f"{1 - after_ms / before_ms:.0%}",
                         f"{percentile(ratios[stage], 0.5):.2f}x", f"{min(ratios[stage]):.2f}x",
                         f"{max(ratios[stage]):.2f}x"])
    out += ["### Paired calls: the same prompt with and without the cache", "",
            table(["Step", "Paired calls", "Prompt tokens (mean)", "Served from the cache", f"Time, {NAMES[BEFORE]}",
                   f"Time, {NAMES[AFTER]}", "Time saved", "Speed-up p50", "Min", "Max"], rows), ""]
    ta = [t.wall_ms for c in common for t in a[c].turns if t.wall_ms]
    tb = [t.wall_ms for c in common for t in b[c].turns if t.wall_ms]
    out += ["### Turn latency before and after", "",
            table(["Configuration", "Turns", "p50", "p95", "Mean", "Max"],
                  [[NAMES[n], len(v), sec(percentile(v, 0.5)), sec(percentile(v, 0.95)), sec(statistics.mean(v)),
                    sec(max(v))] for n, v in ((BEFORE, ta), (AFTER, tb))]), ""]
    first = [e for c in common for e in calls(b[c])[:1]]
    cold = [e for c in common for e in calls(b[c]) if not e.get("cached_tokens")]
    out += [f"Calls of {NAMES[AFTER]} that found nothing to reuse: {len(cold)} (the first call of each prompt "
            f"template in the process, and calls whose prompt shares no prefix with the slot); first calls of a case "
            f"that reused a prefix from the case before: {sum(1 for e in first if e.get('cached_tokens'))} of "
            f"{len(first)}.", ""]
    return out


# ------------------------------------------------------------------------------------------------ 5(c)
def vm_hour(currency: str) -> dict:
    vm = PRICES["vm"]
    return {"payg": vm["pay_as_you_go_per_hour"][currency], "ri1": vm["reserved_1_year_total"][currency] / 8760,
            "ri3": vm["reserved_3_years_total"][currency] / (3 * 8760)}


def hosted_cached(e: dict, seen_stage: bool) -> int:
    """Prompt tokens a hosted API with automatic prompt caching (rules in docs/task5_prices.json) would bill at the
    cached rate: none for the first call of a step in a conversation (a cache of the provider expires after 5-10
    minutes without use, and a society's conversations are far apart), none below 1,024 prompt tokens, and otherwise
    the common prefix with the step's previous call (what the local cache reused), rounded down to 128-token steps
    after the first 1,024."""
    rules = PRICES["hosted_prompt_caching"]
    reused = e.get("cached_tokens", 0)
    if not seen_stage or e["prompt_tokens"] < rules["min_prompt_tokens"] or reused < rules["first_tokens_identical"]:
        return 0
    return rules["first_tokens_identical"] + (reused - rules["first_tokens_identical"]) // rules["increment_tokens"] \
        * rules["increment_tokens"]


def hosted_tokens(runs: dict, name: str) -> dict:
    prompt = cached = output = 0
    per_log = runs.get(name, {})
    for c in CORE:
        if c not in per_log:
            continue
        seen = set()
        for e in calls(per_log[c]):
            prompt += e["prompt_tokens"]
            output += e["completion_tokens"]
            cached += hosted_cached(e, e.get("stage") in seen)
            seen.add(e.get("stage"))
    return {"prompt": prompt, "cached": cached, "output": output}


def cost_section(runs: dict, results: dict, p1_ratio: dict | None) -> list[str]:
    out = ["## 5(c) Monthly cost", ""]
    per_society = FLATS_PER_SOCIETY * CONVERSATIONS_PER_FLAT_MONTH
    workloads = [("one society", per_society), (f"{SOCIETIES_SCALED} societies", per_society * SOCIETIES_SCALED)]
    out += [f"Workload: {FLATS_PER_SOCIETY} flats x {CONVERSATIONS_PER_FLAT_MONTH:g} conversations per flat per month "
            f"= {per_society:,.0f} conversations a month ({per_society / DAYS_PER_MONTH:.1f} a day); "
            f"{PEAK_HOUR_SHARE:.0%} of a day's conversations in the busiest hour. Scale-out: {SOCIETIES_SCALED} "
            f"such societies on one deployment ({per_society * SOCIETIES_SCALED:,.0f} a month). A conversation is "
            f"one case of the suite (one session); the measured means per conversation are over the 46 core "
            f"cases. Prices: [docs/task5_prices.json](task5_prices.json), retrieved {PRICES['retrieved']}.", ""]
    rows = []
    for name in CONFIGS:
        u = usage(runs, name)
        if not u:
            continue
        n = u["cases"]
        rows.append([NAMES[name], n, f"{u['turns'] / n:.2f}", f"{u['calls'] / n:.2f}", round(u["prompt"] / n),
                     round(u["cached"] / n), round((u["prompt"] - u["cached"]) / n), round(u["output"] / n),
                     f"{u['llm_s'] / n:.0f} s", f"{u['wall_s'] / n:.0f} s"])
    out.append(table(["Configuration", "Conversations", "Turns", "LLM calls", "Prompt tokens", "From the cache",
                      "Computed prompt tokens", "Output tokens", "LLM time", "Wall time"], rows))
    out += ["", "Measured means per conversation, from the logs above.", ""]
    rows = []
    for name in CONFIGS:
        u, res = usage(runs, name), results.get(name, {})
        if not u or not res:
            continue
        ok = sum(r["task_success"] for r in res.values())
        for currency in ("INR", "USD"):
            per = u["llm_s"] / u["cases"] / 3600 * vm_hour(currency)["payg"]
            rows.append([NAMES[name], currency, f"{ok}/{len(res)}", money(per, currency),
                         money(per * len(res) / ok, currency) if ok else "-"])
    out += ["A conversation that fails has to be had again or taken to the office, so the busy-time cost (below) is "
            "also given per successful conversation: the cost of all conversations divided by the successful ones.",
            "", table(["Configuration", "Currency", "Task success", "Busy-time cost per conversation",
                       "Per successful conversation"], rows), "",
            "### Self-hosted on a VM of the test machine's class", "",
            f"`{PRICES['vm']['sku']}` ({PRICES['vm']['os']}, {PRICES['vm']['region']}); "
            "the model serves one request at a time, so a conversation keeps the VM busy for its LLM time. "
            f"*VMs needed*: enough that the busiest hour keeps each VM at most {MAX_BUSY:.0%} busy, so a "
            "resident rarely waits behind another resident's turn. *Busy-time cost*: what the LLM time would cost "
            "if only busy time were paid for (pay-as-you-go hourly price, prorated); it is the cost per "
            "conversation that the optimisation changes.", ""]
    for currency in ("INR", "USD"):
        price = vm_hour(currency)
        rows = []
        for name in CONFIGS:
            u = usage(runs, name)
            if not u:
                continue
            llm_s = u["llm_s"] / u["cases"]
            for label, monthly in workloads:
                peak_s = monthly / DAYS_PER_MONTH * PEAK_HOUR_SHARE * llm_s
                vms = max(1, math.ceil(peak_s / (3600 * MAX_BUSY)))
                busy_h = monthly * llm_s / 3600
                rows.append([NAMES[name], label, f"{llm_s:.0f} s", f"{peak_s / 3600:.2f}", vms,
                             money(llm_s / 3600 * price["payg"], currency), f"{busy_h:,.1f} h",
                             money(busy_h * price["payg"], currency),
                             money(vms * HOURS_PER_MONTH * price["payg"], currency),
                             money(vms * HOURS_PER_MONTH * price["ri1"], currency),
                             money(vms * HOURS_PER_MONTH * price["ri3"], currency)])
        out += [f"In {currency}:", "",
                table(["Configuration", "Workload", "LLM time per conversation", "Peak-hour load (VMs kept busy)",
                       "VMs needed", "Busy-time cost per conversation", "Busy hours a month", "Busy-time cost a month",
                       "Always-on VMs, pay-as-you-go", "Always-on, 1-year reserved", "Always-on, 3-year reserved"],
                      rows), ""]
    out += ["### Price per million tokens: self-hosted (from the measured time per token) and hosted list prices", "",
            "Self-hosted: the pay-as-you-go price of one VM-second times the seconds a token takes on this machine, "
            "from the least-squares fit on the run without the cache, where every prompt token is computed (a cached "
            "prompt token costs nothing to compute). Fits on runs with the cache are skewed: their few computed prompt "
            "tokens no longer grow with the context, so the fit moves the context's cost onto the output tokens.", ""]
    rows = []
    m = latency_model([e for r in runs.get(BEFORE, {}).values() for e in calls(r)])
    for currency in ("INR", "USD") if m else ():
        per_s = vm_hour(currency)["payg"] / 3600
        rows.append([f"{NAMES[BEFORE]}, self-hosted on this machine's class", currency,
                     money(per_s * m["ms_per_prompt_token"] / 1000 * 1e6, currency), "0 (reused, not computed)",
                     money(per_s * m["ms_per_output_token"] / 1000 * 1e6, currency)])
    for model in PRICES["hosted"]:
        for currency in ("INR", "USD"):
            p = model["per_million_tokens"]
            rows.append([f"{model['model']}, hosted list price", currency, money(p["input"][currency], currency),
                         money(p["cached_input"][currency], currency), money(p["output"][currency], currency)])
    out += [table(["Model", "Currency", "Prompt (input) token", "Cached prompt token", "Output token"], rows), ""]
    out += ["### How the number of VMs depends on the busy limit", "",
            f"VMs needed = max(1, ⌈busy seconds in the busiest hour / (3,600 s x limit)⌉). The estimate above uses "
            f"{MAX_BUSY:.0%}.", ""]
    rows = []
    for name in CONFIGS:
        u = usage(runs, name)
        if not u:
            continue
        llm_s = u["llm_s"] / u["cases"]
        for label, monthly in workloads:
            peak_s = monthly / DAYS_PER_MONTH * PEAK_HOUR_SHARE * llm_s
            rows.append([NAMES[name], label] + [max(1, math.ceil(peak_s / (3600 * limit))) for limit in (0.5, 0.7, 0.9)])
    out += [table(["Configuration", "Workload", "VMs at 50% busy", "at 70%", "at 90%"], rows), ""]
    out += ["### The same tokens at hosted-API list prices (cost reference only: these models were not tested)", "",
            f"Tokens of the {NAMES[AFTER]} run, whose log records for every call how much of its prompt it shares "
            "with the previous call of the same step (the prompts are the same as without the cache). A hosted "
            "model's tokenizer counts somewhat differently, and its answers would differ. *Without caching*: every "
            "prompt token at the input price. *With caching*: the provider's automatic prompt caching as documented "
            "(`hosted_cached()`: nothing for the first call of a step in a conversation, nothing below 1,024 tokens, "
            "128-token steps), cached tokens at the cached-input price.", ""]
    rows = []
    t, u = hosted_tokens(runs, AFTER), usage(runs, AFTER)
    if u:
        for model in PRICES["hosted"]:
            for currency in ("INR", "USD"):
                p = {k: v[currency] / 1e6 for k, v in model["per_million_tokens"].items()}
                plain = (t["prompt"] * p["input"] + t["output"] * p["output"]) / u["cases"]
                cached = ((t["prompt"] - t["cached"]) * p["input"] + t["cached"] * p["cached_input"] +
                          t["output"] * p["output"]) / u["cases"]
                rows.append([model["model"], currency, f"{100 * t['cached'] / t['prompt']:.0f}%",
                             money(plain, currency), money(cached, currency),
                             money(plain * per_society, currency), money(cached * per_society, currency),
                             money(plain * per_society * SOCIETIES_SCALED, currency),
                             money(cached * per_society * SOCIETIES_SCALED, currency)])
    out.append(table(["Hosted model", "Currency", "Prompt tokens billed as cached", "Per conversation, no caching",
                      "Per conversation, with caching", "One society a month, no caching",
                      "One society a month, with caching", f"{SOCIETIES_SCALED} societies a month, no caching",
                      f"{SOCIETIES_SCALED} societies a month, with caching"], rows) if rows else "Not run yet.")
    if p1_ratio:
        out += ["", "### With the unreliable back-end (P1)", "",
                f"Measured on the {p1_ratio['cases']} cases run under both P0 and P1 with {NAMES[AFTER]}: the P1 run "
                f"used {p1_ratio['calls']:.2f}x the LLM calls, {p1_ratio['llm_s']:.2f}x the LLM time, "
                f"{p1_ratio['prompt']:.2f}x the prompt tokens and {p1_ratio['output']:.2f}x the output tokens of the "
                f"P0 run, and {p1_ratio['wall_s']:.2f}x its wall time (compare the spread of the repeated "
                f"measurements above). The LLM-time ratio applied to the busy-time cost above (one society, "
                f"{NAMES[AFTER]}):", ""]
        u = usage(runs, AFTER)
        if u:
            rows = []
            for currency in ("INR", "USD"):
                llm_s = u["llm_s"] / u["cases"]
                base = per_society * llm_s / 3600 * vm_hour(currency)["payg"]
                rows.append([currency, money(base, currency), money(base * p1_ratio["llm_s"], currency),
                             f"{p1_ratio['llm_s'] - 1:+.1%}"])
            out.append(table(["Currency", "Busy-time cost a month, P0", "Busy-time cost a month, P1", "Change"],
                             rows))
    out.append("")
    return out


# ------------------------------------------------------------------------------------------------ P1
def p1_section(runs: dict, results: dict, judged: dict) -> tuple[list[str], dict | None]:
    p1, p0 = runs.get("p1", {}), runs.get(AFTER, {})
    common = [c for c in CORE if c in p1 and c in p0]
    out = ["## Reliability: the recommended configuration under 20% random tool faults (P1)", "",
           "Profile P1_random, seed 121 (test plan section 7): each tool attempt fails with probability 0.2 "
           "(TIMEOUT 40%, SERVER_ERROR 40%, LOST_ACK 20%), up to 3 attempts per call with waits of 0.3 s and 0.6 s "
           "(plus up to 0.1 s of jitter), and a breaker per tool opens after 3 failures in a row. Compared with the "
           "P0 run of the same cases. *Graceful failures* as `case_eval` counts them: cases that fail a check, "
           "where the breaker opened on a tool the test case requires, with no false success claim and no extra "
           "change.", ""]
    if not common:
        return out + ["Not run yet.", ""], None
    outcome_rows, tool_rows = [], []
    for name, per_log in ((AFTER, p0), ("p1", p1)):
        res = {c: results[name][c] for c in common}
        j = judged.get(name)
        if j:
            missed = [m for m in j["misses"] if m["case"] in common]
            facts = sum(len(CASES[c]["turns"][t.n - 1]["reply"].get("must_include") or [])
                        for c in common for t in per_log[c].turns)
            every, facts_met = pct(every_check(res, j, common), len(common)), pct(facts - len(missed), facts)
        else:
            every = facts_met = "not judged"
        att = [a for c in common for a in per_log[c].attempts]
        faults = Counter(a.get("injected_fault") for a in att if a.get("injected_fault"))
        by_call = defaultdict(list)
        for c in common:
            for a in per_log[c].attempts:
                by_call[(c, a.get("session_id"), a["tool"], a["logical_call"])].append(a)
        hit = [v for v in by_call.values() if any(a.get("injected_fault") for a in v)]
        answered = sum(1 for v in hit if v[-1]["outcome"] in ("OK", "BUSINESS_ERROR"))
        first = sum(1 for v in by_call.values() if v[0]["outcome"] in ("OK", "BUSINESS_ERROR"))
        skipped = sum(1 for c in common for e in per_log[c].events if e.get("event") == "tool_skipped")
        outcome_rows.append([NAMES[name], len(common), pct(sum(r["passed"] for r in res.values()), len(common)),
                             every, pct(sum(r["task_success"] for r in res.values()), len(common)),
                             sum(r["graceful_failure"] for r in res.values()),
                             sum(len(r["false_success_claims"]) for r in res.values()),
                             sum(r["duplicates"] for r in res.values()), facts_met])
        tool_rows.append([NAMES[name], len(by_call), len(att),
                          ", ".join(f"{k} {v}" for k, v in sorted(faults.items())) or "none",
                          pct(sum(faults.values()), len(att)), pct(first, len(by_call)), len(hit),
                          f"{answered}/{len(hit)}" if hit else "-", len(hit) - answered, skipped,
                          sum(1 for a in att if a.get("replayed")), sum(1 for a in att if a["attempt"] > 1),
                          f"{sum(a.get('wait_before_retry_s') or 0 for a in att):.1f} s",
                          sum(1 for c in common if any(a.get("breaker_after") == "OPEN" for a in per_log[c].attempts))])
    out.append(table(["Configuration", "Cases", "All automatic checks", "Every check (with the hand check)",
                      "Task success", "Graceful failures", "False success claims", "Duplicate changes",
                      "must_include facts met (hand check)"], outcome_rows))
    out += ["", "The tool layer (`tool_attempt` and `tool_skipped` events). A call is one logical call of a tool with "
            "all its attempts; it is *answered* when its last attempt got a response (a result or a business error) "
            "and *unavailable* when all its attempts failed or the breaker opened.", "",
            table(["Configuration", "Tool calls", "Attempts", "Injected faults", "Failed attempts (rate)",
                   "Calls answered at the first attempt", "Calls that met a fault", "Answered after a fault",
                   "Unavailable", "Skipped (breaker open)", "Writes replayed (same key)", "Retries",
                   "Waiting before retries", "Cases with a breaker opened"], tool_rows)]
    u0, u1 = usage(runs, AFTER, common), usage(runs, "p1", common)
    ratio = {k: u1[k] / u0[k] for k in ("llm_s", "prompt", "output", "wall_s", "calls")}
    ratio["cases"] = len(common)
    out += ["", table(["Per conversation", "P0", "P1", "P1 / P0"],
                      [[label, f"{u0[k] / len(common):,.1f}", f"{u1[k] / len(common):,.1f}", f"{ratio[k]:.2f}"]
                       for label, k in (("LLM calls", "calls"), ("Prompt tokens", "prompt"),
                                        ("Output tokens", "output"), ("LLM time (s)", "llm_s"),
                                        ("Wall time (s)", "wall_s"))]), ""]
    key = lambda run: [(e.get("stage"), e.get("prompt"), e["output"]) for e in calls(run)]  # noqa: E731
    same = [c for c in common if key(p0[c]) == key(p1[c])]
    t0 = sum(e["latency_ms"] for c in same for e in calls(p0[c])) / 1000
    t1 = sum(e["latency_ms"] for c in same for e in calls(p1[c])) / 1000
    out += [f"Cases whose LLM calls (step, prompt and output) were the same under P0 and P1: {len(same)} of "
            f"{len(common)} (not: {', '.join(c for c in common if c not in same) or 'none'}). Their LLM time: "
            f"{t0:,.1f} s under P0 and {t1:,.1f} s under P1 ({t1 / t0 - 1:+.1%}) for the same computation.", ""]
    rows = [[c, t.n, CASES[c]["turns"][t.n - 1]["user"], t.reply or "-", t1_.reply or "-"]
            for c in common if c not in same for t, t1_ in zip(p0[c].turns, p1[c].turns) if t.reply != t1_.reply]
    if rows:
        out += ["### Replies that differ from P0", "",
                table(["Case", "Turn", "Resident", f"{NAMES[AFTER]}, P0", NAMES["p1"]], rows), ""]
    rows = []
    j0, j1 = judged.get(AFTER), judged.get("p1")
    for c in common:
        r0, r1 = results[AFTER][c], results["p1"][c]
        faults = [a for a in p1[c].attempts if a.get("injected_fault")]
        m0 = sum(1 for m in j0["misses"] if m["case"] == c) if j0 else None
        m1 = sum(1 for m in j1["misses"] if m["case"] == c) if j1 else None
        if faults or (r0["passed"], r0["task_success"]) != (r1["passed"], r1["task_success"]) or m0 != m1:
            rows.append([c, len(faults), ", ".join(sorted({a["tool"] for a in faults})) or "-",
                         ", ".join(r1["breakers_opened"]) or "-", f"{fmt(r0['passed'])} / {fmt(r0['task_success'])}",
                         f"{fmt(r1['passed'])} / {fmt(r1['task_success'])}", f"{fmt(m0)} / {fmt(m1)}",
                         fmt(r1["graceful_failure"]), "; ".join(sorted({x["check"] for x in r1["failed_checks"]})) or "-"])
    out += ["### Cases that met a fault or changed result", "",
            table(["Case", "Faults injected", "Tools hit", "Breakers opened", "P0 automatic checks / success",
                   "P1 automatic checks / success", "must_include facts missed, P0 / P1", "Graceful failure",
                   "Failed checks under P1"], rows) if rows else "None.", ""]
    return out, ratio


# ------------------------------------------------------------------------------------------------ per case
def per_case_section(runs: dict, results: dict) -> list[str]:
    names = [n for n in CONFIGS if runs.get(n)]
    if not names:
        return []
    out = ["## Tokens and cost per case (P0)", "",
           "Each cell: task success; LLM calls; prompt tokens (computed by the model); output tokens; LLM time; "
           "busy-time cost at the pay-as-you-go VM price of 5(c). The last row is the mean per conversation used "
           "in 5(c).", ""]

    def cell(name: str, case_id: str | None) -> str:
        ids = [case_id] if case_id else [c for c in CORE if c in runs[name]]
        if case_id and case_id not in runs[name]:
            return "-"
        rows = [per_case(runs[name][c]) for c in ids]
        n = len(rows)
        prompt, cached = sum(r["prompt"] for r in rows) / n, sum(r["cached"] for r in rows) / n
        llm_s = sum(r["llm_s"] for r in rows) / n
        ok = fmt(results[name][case_id]["task_success"]) if case_id else \
            f"{sum(results[name][c]['task_success'] for c in ids)}/{n}"
        return (f"{ok}; {sum(r['calls'] for r in rows) / n:,.{0 if case_id else 2}f}; {prompt:,.0f} "
                f"({prompt - cached:,.0f}); {sum(r['output'] for r in rows) / n:,.0f}; {llm_s:,.0f} s; "
                f"{money(llm_s / 3600 * vm_hour('INR')['payg'], 'INR')}")

    rows = [[c, CASES[c]["category"], len(CASES[c]["turns"])] + [cell(n, c) for n in names] for c in CORE]
    rows.append(["Mean", "", f"{sum(len(CASES[c]['turns']) for c in CORE) / len(CORE):.2f}"] +
                [cell(n, None) for n in names])
    out += [table(["Case", "Category", "Turns"] + [NAMES[n] for n in names], rows), ""]
    return out


# ------------------------------------------------------------------------------------------------ transcripts
def transcripts_section(runs: dict, results: dict) -> list[str]:
    a, b = AFTER, SMALL
    if not results.get(a) or not results.get(b):
        return []
    out = [f"## Transcripts of the cases where {NAMES[a]} and {NAMES[b]} differ", ""]
    for c in CORE:
        if c not in results[a] or c not in results[b]:
            continue
        ra, rb = results[a][c], results[b][c]
        if (ra["passed"], ra["task_success"]) == (rb["passed"], rb["task_success"]):
            continue
        out += [f"### {c}: {CASES[c]['title']}", ""]
        rows = []
        for n, spec in enumerate(CASES[c]["turns"], 1):
            ta = runs[a][c].turns[n - 1] if n <= len(runs[a][c].turns) else None
            tb = runs[b][c].turns[n - 1] if n <= len(runs[b][c].turns) else None
            rows.append([n, spec["user"], (ta.reply if ta else "-") or "-", (tb.reply if tb else "-") or "-"])
        out += [table(["Turn", "Resident", NAMES[a], NAMES[b]], rows), ""]
    return out


# ------------------------------------------------------------------------------------------------ dtype
def dtype_section(events: dict) -> list[str]:
    evs = [e for e in events.get("dtype", []) if e["event"] == "llm_call"]
    out = ["## Number format on this machine (setup)", "",
           "The first understand, plan and respond call of `logs/task4_privacy_runs.jsonl` (Task 4, made on another "
           "machine with native bfloat16) replayed with the same settings in each number format, one fresh model "
           "per format and no prefix cache (`scripts/task5_dtype_benchmark.py`).", ""]
    if not evs:
        return out + ["Not run yet.", ""]
    out.append(table(["dtype", "Step", "Prompt tokens", "Output tokens", "Latency", "Same output as the Task 4 log"],
                     [[e["dtype"], e["stage"], e["prompt_tokens"], e["completion_tokens"], sec(e["latency_ms"]),
                       fmt(e["same_output_as_source"])] for e in evs]))
    totals = defaultdict(float)
    for e in evs:
        totals[e["dtype"]] += e["latency_ms"]
    if len(totals) > 1:
        fastest = min(totals, key=totals.get)
        out += ["", "Total: " + "; ".join(f"{d} {sec(ms)}" for d, ms in totals.items()) +
                f". {fastest} is {max(totals.values()) / totals[fastest]:.2f}x as fast as the slowest."]
    out.append("")
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default="docs/task5_evidence.md")
    args = parser.parse_args()
    events, runs = load()
    results = judge(runs)
    judged = must_include(runs)
    p1_lines, p1_ratio = p1_section(runs, results, judged)
    lines = ["# Task 5 evidence (generated)", "",
             "Generated by `python scripts/task5_report.py` from the logs listed below; do not edit by hand. The "
             "write-up is [task5_models_cost.md](task5_models_cost.md).", ""]
    lines += runs_section(events)
    lines += dtype_section(events)
    lines += quality_section(runs, results, judged)
    lines += paired_section(runs, results, judged)
    lines += must_include_section(judged)
    lines += speed_section(runs)
    lines += repeats_section(events)
    lines += cache_section(runs, results)
    lines += cost_section(runs, results, p1_ratio)
    lines += p1_lines
    lines += per_case_section(runs, results)
    lines += transcripts_section(runs, results)
    out = ROOT / args.out
    out.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
