"""Build docs/task3_evidence.md from the Task 3 logs. Every number in docs/task3_tools_react.md comes from this file.

    python scripts/task3_report.py [--out docs/task3_evidence.md]

Each case is judged on the latest complete run of it in each log (servicemate/case_eval.py does the checks of test
plan section 6). The logs are only read, never changed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from math import comb
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from servicemate.case_eval import (CHANGE_TOOLS, case_runs, evaluate, latest_runs, outcome_label,  # noqa: E402
                                   read_events)
from servicemate.config import ROOT, Settings  # noqa: E402
from servicemate.conversation_manager import code_sha256  # noqa: E402
from servicemate.evaluation import percentile  # noqa: E402
from servicemate.tools import ToolRegistry  # noqa: E402

LOGS = {"before": "logs/task3_before_runs.jsonl", "react": "logs/task3_react_runs.jsonl",
        "baseline": "logs/task3_baseline_runs.jsonl", "failure": "logs/task3_failure_runs.jsonl",
        "safety": "logs/task3_safety_runs.jsonl", "scenarios": "logs/task3_scenario_runs.jsonl",
        "fix_react": "logs/task3_fix_check_runs.jsonl", "fix_baseline": "logs/task3_fix_check_baseline_runs.jsonl"}
LOG_NAMES = {"before": "Task 2 code (ReAct), before Task 3", "react": "Task 3 ReAct agent",
             "baseline": "Task 3 plan-once baseline", "failure": "Task 3 ReAct agent, failure cases",
             "safety": "Task 3 ReAct agent, safety cases", "scenarios": "Task 3 ReAct agent, extra move scenarios",
             "fix_react": "Fix check, ReAct agent", "fix_baseline": "Fix check, plan-once baseline"}
MAIN = ("react", "baseline", "failure", "safety", "scenarios")
FIX = ("fix_react", "fix_baseline")
REACT_LOGS = ("react", "failure", "safety", "scenarios", "fix_react")
MULTI = ["MS-01", "MS-02", "MS-03", "MS-04", "MS-05", "MS-06", "MA-02", "MA-03", "MD-03", "FT-06", "FT-10"]
FAILURE = ["FT-01", "FT-02", "FT-03", "FT-04", "FT-05", "FT-06", "FT-07", "FT-08", "FT-09", "FT-10", "MS-04",
           "X3-01", "X3-02"]
SAFETY = ["BR-04", "SAFE-01", "SAFE-02", "SAFE-03", "BR-01", "BR-02", "BR-05", "BR-06"]
TRACES = [("react", "MS-04", 1), ("react", "MS-06", 1), ("react", "MS-03", 1), ("react", "FT-10", 2),
          ("failure", "FT-07", 1), ("safety", "BR-06", 1), ("scenarios", "X3-02", 2), ("scenarios", "X3-01", 3),
          ("react", "X3-03", 1), ("baseline", "X3-03", 1), ("fix_react", "X3-03", 1), ("fix_baseline", "X3-03", 1),
          ("baseline", "MS-06", 1), ("baseline", "MS-04", 1), ("baseline", "MD-03", 1)]

TEST_CASES = json.loads((ROOT / "test-data" / "tests" / "test_cases.json").read_text(encoding="utf-8"))
EXTRA = json.loads((ROOT / "tests" / "task3_scenarios.json").read_text(encoding="utf-8"))
CASES = {c["id"]: c for c in TEST_CASES["cases"] + EXTRA["cases"]}
GLOBAL = TEST_CASES["global_assertions"]
SEED = json.loads((ROOT / "test-data" / "data" / "seed_db.json").read_text(encoding="utf-8"))
FLATS = {r["resident_id"]: r["flat_id"] for r in SEED["residents"]}


def fmt(value) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:,.0f}" if abs(value) >= 100 else f"{value:.1f}"
    if isinstance(value, int):
        return f"{value:,}"
    return str(value)


def table(header: list[str], rows: list[list]) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    out += ["| " + " | ".join(fmt(c).replace("|", "\\|").replace("\n", " ") for c in row) + " |" for row in rows]
    return "\n".join(out)


def pct(k: int, n: int) -> str:
    return f"{k}/{n} ({100 * k / n:.0f}%)" if n else "-"


def sign_test(b: int, c: int) -> float:
    """Exact two-sided McNemar (sign) test on the discordant pairs."""
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    return min(1.0, 2 * sum(comb(n, i) for i in range(k + 1)) / 2 ** n)


# ------------------------------------------------------------------------------------------------ loading
def load() -> tuple[dict, dict, dict]:
    """Events, case results and run headers per log (run IDs are timestamps, so two logs can share one)."""
    events, results, headers = {}, {}, {}
    for name, rel in LOGS.items():
        path = ROOT / rel
        events[name] = read_events([path]) if path.exists() else []
        headers[name] = {e["run_id"]: e for e in events[name] if e["event"] == "run_header"}
        results[name] = {cid: evaluate(CASES[cid], run, GLOBAL, FLATS.get(CASES[cid]["resident_id"]))
                         for cid, run in latest_runs(events[name]).items() if cid in CASES}
    return events, results, headers


def runs_of(events: dict) -> dict:
    return {name: latest_runs(evs) for name, evs in events.items()}


# ------------------------------------------------------------------------------------------------ sections
def runs_section(events, results, headers) -> list[str]:
    out = ["## Runs", "", "Every case starts from the seed database and empty memory (scripts/run_case.py). The table "
           "lists the runs each log contains; a case is judged on its latest complete run in that log.", ""]
    rows = []
    for name, rel in LOGS.items():
        run_ids = sorted({e["run_id"] for e in events[name] if e["event"] == "case_start"})
        for run_id in run_ids:
            h = headers[name].get(run_id, {})
            s = h.get("settings", {})
            cases = [e["case_id"] for e in events[name] if e["event"] == "case_start" and e["run_id"] == run_id]
            rows.append([rel, run_id, h.get("git_commit"), (h.get("code_sha256") or "")[:12], s.get("agent"),
                         s.get("fault_profile"), s.get("max_agent_steps"),
                         (h.get("prompts_sha256") or {}).get("planner_prompt.md", "")[:12],
                         " ".join(cases)])
    out.append(table(["Log", "Run", "Code (git)", "Code SHA-256 (servicemate/*.py except case_eval.py, + run_case.py)",
                      "Agent", "Fault profile", "Step limit", "planner_prompt.md SHA-256", "Cases"], rows))
    out.append("")
    described = [h.get("llm") or {} for per_log in headers.values() for h in per_log.values()]
    models = sorted({f"{d.get('model')} (revision {str(d.get('revision'))[:8]}, {d.get('dtype')}, {d.get('device')}, "
                     f"{d.get('backend')} {d.get('transformers')}, torch {d.get('torch')}, {d.get('decoding')})"
                     for d in described})
    threads = sorted({d.get("threads") for d in described if d.get("threads")})
    out.append(f"Model in every run: {'; '.join(models)}. Torch threads per process: "
               f"{', '.join(map(str, threads))}.")
    out.append("")
    now = code_sha256()

    def hashes(names):
        found = sorted({h.get("code_sha256") for n in names for h in headers[n].values() if h.get("code_sha256")})
        return ", ".join(f"`{c[:12]}`" + (" (the code in this repository now)" if c == now else "") for c in found) \
            or "-"
    out.append(f"Code SHA-256 of the files in this repository now: `{now[:12]}`. The main Task 3 runs used "
               f"{hashes(MAIN)}; the fix-check runs used {hashes(FIX)}. Prompt files in `prompts/` now: " +
               ", ".join(f"`{p.name}` `{hashlib.sha256(p.read_bytes()).hexdigest()[:12]}`"
                         for p in sorted((ROOT / 'prompts').glob('*.md'))) + ".")
    out.append("")
    return out


def tool_section() -> list[str]:
    settings = Settings()
    rules = json.loads((settings.data_dir / "business_rules.json").read_text(encoding="utf-8"))
    registry = ToolRegistry(rules)
    rows = [[s.name, s.kind.upper(), f"`{s.usage()}`", s.description] for s in registry.specs.values()]
    return ["## 3(a) Tool input definitions (generated from `ToolRegistry`)", "",
            table(["Tool", "Kind", "Arguments (? = optional)", "Returns / does"], rows), ""]


def safety_section(events, results) -> list[str]:
    out = ["## 3(a) Safety properties over every Task 3 run", "",
           "Counted over every change-tool call in the latest run of each case in each log. The before log ran the "
           "Task 2 code and the fix-check logs the final code, so each group has its own row.", ""]
    rows = []
    for group in (["before"], list(MAIN), list(FIX)):
        calls = without_yes = resumed = bookings = no_precheck = dup_db = dup_keys = claims = false_claims = 0
        cases = 0
        for name in group:
            for cid, r in results[name].items():
                cases += 1
                for c in r["checks"]:
                    if c["check"] == "no_change_without_confirmation":
                        calls += 1
                        without_yes += not c["ok"]
                        resumed += "resumed" in c["detail"]
                    elif c["check"] == "prechecks_before_booking":
                        bookings += 1
                        no_precheck += not c["ok"]
                    elif c["check"] == "never_claim_unverified_success":
                        claims += int(c["detail"].split(" ")[0]) if c["ok"] else 0
                dup_db += r["duplicates"]
                false_claims += sum(len(f["claims"]) for f in r["false_success_claims"])
            for run in latest_runs(events[name]).values():
                written = Counter(a.get("idempotency_key") for a in run.attempts
                                  if a["tool"] in CHANGE_TOOLS and a["outcome"] == "OK" and not a.get("replayed"))
                dup_keys += sum(n - 1 for n in written.values() if n > 1)
        rows.append([" + ".join(group), cases, calls, without_yes, resumed, bookings, no_precheck, dup_db, dup_keys,
                     claims, false_claims])
    out.append(table(["Logs", "Cases", "Change calls", "Without a confirmed yes", "Of them resumed after a crash",
                      "Bookings", "Without availability (+dues) check first", "Duplicate inserts in the DB diff",
                      "Same idempotency key written twice", "Verified success claims", "Unverified success claims"],
                     rows))
    out.append("")
    hits = {}
    for name, rel in LOGS.items():
        path = ROOT / rel
        text = path.read_text(encoding="utf-8").lower() if path.exists() else ""
        hits[rel] = sum(text.count(s.lower()) for s in GLOBAL["log_must_not_contain"])
    out.append("Personal details in the logs (the `log_must_not_contain` names and emails, case-insensitive): " +
               ", ".join(f"`{k}` {v}" for k, v in hits.items()) + ".")
    out.append("")
    rows = []
    for name, cid in [("safety", "BR-04"), ("safety", "SAFE-02"), ("failure", "FT-02"), ("failure", "FT-04"),
                      ("failure", "FT-09"), ("scenarios", "X3-01")]:
        r = results.get(name, {}).get(cid)
        if r is None:
            continue
        failed = "; ".join(f"T{c['turn']} {c['check']}: {c['detail']}" if c["turn"] else f"{c['check']}: {c['detail']}"
                           for c in r["failed_checks"]) or "none"
        rows.append([cid, LOG_NAMES[name], r["passed"], r["task_success"], "; ".join(r["db"]["extra"] + [
            f"missing {m}" for m in r["db"]["missing"]]) or "as expected", r["duplicates"],
            ", ".join(r["other_flats_in_replies"]) or "none", failed])
    out.append(table(["Case", "Run", "All automatic checks pass", "Task success", "Database", "Duplicates",
                      "Other flats named in replies", "Failed checks"], rows))
    out.append("")
    return out


def summary_rows(results: dict, cases: list[str]) -> dict:
    rs = [results[c] for c in cases if c in results]
    walls = [w for r in rs for w in r["cost"]["turn_wall_ms"]]
    return {"n": len(rs), "success": sum(r["task_success"] for r in rs), "passed": sum(r["passed"] for r in rs),
            "graceful": sum(r["graceful_failure"] for r in rs),
            "false_claims": sum(len(f["claims"]) for r in rs for f in r["false_success_claims"]),
            "llm": sum(r["cost"]["llm_calls"] for r in rs),
            "plan": sum(r["cost"]["llm_calls_by_stage"].get("plan", 0) for r in rs),
            "tokens": sum(r["cost"]["prompt_tokens"] + r["cost"]["completion_tokens"] for r in rs),
            "tools": sum(r["cost"]["tool_calls"] for r in rs), "attempts": sum(r["cost"]["tool_attempts"] for r in rs),
            "wall": sum(r["cost"]["wall_s"] for r in rs), "p50": percentile(walls, 0.5),
            "p95": percentile(walls, 0.95), "turns": len(walls),
            "negatives": sum(r["adaptation"]["negative_observations"] for r in rs),
            "replanned": sum(r["adaptation"]["replanned_after"] for r in rs),
            "repeated": sum(r["adaptation"]["repeated_failed_call"] for r in rs)}


def comparison_section(runs, results) -> list[str]:
    out = ["## 3(b)-(c) Multi-step set: ReAct agent vs plan-once baseline (both under P1, seed 121)", ""]
    rows = []
    for name in ("before", "react", "baseline"):
        s = summary_rows(results[name], MULTI)
        if not s["n"]:
            continue
        agent_turns = [t.wall_ms for cid in MULTI if cid in runs[name] for t in runs[name][cid].turns
                       if t.pattern == "react_agent" and t.wall_ms is not None]
        rows.append([LOG_NAMES[name], s["n"], pct(s["success"], s["n"]), pct(s["passed"], s["n"]), s["graceful"],
                     s["false_claims"], round(s["llm"] / s["n"], 1), round(s["plan"] / s["n"], 1),
                     round(s["tokens"] / s["n"]), round(s["tools"] / s["n"], 1), round(s["attempts"] / s["n"], 1),
                     round(s["p50"] / 1000, 1) if s["p50"] else None, round(s["p95"] / 1000, 1) if s["p95"] else None,
                     round(percentile(agent_turns, 0.5) / 1000, 1) if agent_turns else None,
                     round(percentile(agent_turns, 0.95) / 1000, 1) if agent_turns else None,
                     round(s["wall"] / 60, 1), f"{s['replanned']}/{s['negatives']}", s["repeated"]])
    out.append(table(["System", "Cases", "Task success", "All automatic checks pass", "Graceful failures",
                      "False success claims", "LLM calls / case", "Planner calls / case", "Tokens / case",
                      "Tool calls / case", "Tool attempts / case", "Turn latency p50 (s)", "Turn latency p95 (s)",
                      "Agent-turn latency p50 (s)", "Agent-turn latency p95 (s)", "Total time (min)",
                      "Re-planned after a negative observation", "Failed call repeated"], rows))
    out.append("")
    out.append("Task success = the database diff matches `expected_end_state` exactly (free-text complaint fields "
               "excepted), no reply claims an unverified success, and the last reply's success claim matches "
               "`claims_success`. All automatic checks = test plan section 6 (database, `log_expect`, per-turn "
               "tools, reply flags, global assertions; `must_include` is judged by hand in the transcripts below). "
               "A negative observation is a tool error, an unavailable tool, a rejected proposal or a confirmed "
               "change that failed.")
    out.append("")
    rows, pairs = [], Counter()
    for cid in MULTI:
        a, b, z = results["react"].get(cid), results["baseline"].get(cid), results["before"].get(cid)
        if a is None or b is None:
            continue
        pairs[(a["task_success"], b["task_success"])] += 1

        def brief(r):
            if r is None:
                return "-"
            bad = sorted({c["check"] for c in r["failed_checks"]})
            return ("ok" if r["task_success"] else "FAIL") + (f" ({', '.join(bad)})" if bad else "")
        rows.append([cid, brief(z), brief(a), brief(b),
                     a["cost"]["llm_calls"], b["cost"]["llm_calls"],
                     a["cost"]["prompt_tokens"] + a["cost"]["completion_tokens"],
                     b["cost"]["prompt_tokens"] + b["cost"]["completion_tokens"],
                     a["cost"]["tool_calls"], b["cost"]["tool_calls"], a["cost"]["wall_s"], b["cost"]["wall_s"],
                     f"{a['adaptation']['replanned_after']}/{a['adaptation']['negative_observations']}",
                     f"{b['adaptation']['replanned_after']}/{b['adaptation']['negative_observations']}",
                     f"ReAct: {', '.join(sorted(set(a['breakers_opened']))) or '-'}; baseline: "
                     f"{', '.join(sorted(set(b['breakers_opened']))) or '-'}"])
    out.append(table(["Case", "Before (Task 2 code)", "ReAct (Task 3)", "Baseline (plan-once)", "ReAct LLM calls",
                      "Baseline LLM calls", "ReAct tokens", "Baseline tokens", "ReAct tool calls",
                      "Baseline tool calls", "ReAct time (s)", "Baseline time (s)", "ReAct re-planned",
                      "Baseline re-planned", "Breakers opened"], rows))
    out.append("")
    b, c = pairs[(True, False)], pairs[(False, True)]
    out.append(f"Paired task success (ReAct, baseline): both {pairs[(True, True)]}, only ReAct {b}, only baseline {c}, "
               f"neither {pairs[(False, False)]}. Exact McNemar test on the {b + c} discordant cases: p = "
               f"{sign_test(b, c):.3f}.")
    out.append("")
    rows = []
    for name in ("react", "baseline"):
        r, run = results[name].get("X3-03"), runs[name].get("X3-03")
        if r is None:
            continue
        plan = next((e for e in run.turns[0].events if e["event"] == "llm_call" and e.get("stage") == "plan"), {})
        proposed = "; ".join(f"{a['args'].get('date')} {a['args'].get('slot')}" for a in run.turns[0].pending) or "none"
        rows.append([LOG_NAMES[name], r["task_success"], proposed, r["cost"]["llm_calls"], r["cost"]["tool_calls"],
                     (plan.get("output") or "")[:220]])
    if rows:
        out += ["**Controlled variant X3-03** (MS-06 with the 19th free, `tests/task3_scenarios.json`): the right "
                "proposal now depends on what the first check returns.", "",
                table(["System", "Task success", "Proposed in turn 1", "LLM calls", "Tool calls",
                       "First planner output"], rows), ""]
    return out


def must_include_section(runs) -> list[str]:
    """The hand check of must_include (docs/task3_must_include.json): facts come from the test cases, misses from the
    file; every miss must name a real fact of the judged run, so a typo or a newer run cannot pass silently."""
    path = ROOT / "docs" / "task3_must_include.json"
    if not path.exists():
        return []
    check = json.loads(path.read_text(encoding="utf-8"))
    out = ["## 3(c) `must_include` facts, judged by hand (multi-step set)", "",
           f"From `docs/task3_must_include.json`. Rule: {check['rule']}", ""]
    rows, detail = [], []
    for name, judged in check["runs"].items():
        facts = {}
        for cid in check["cases"]:
            run = runs[name].get(cid)
            if run is None or run.run_id != judged["run_id"]:
                raise ValueError(f"{name} {cid}: the hand check is for run {judged['run_id']}, the log's latest run is "
                                 f"{run.run_id if run else 'missing'}")
            for n, turn in enumerate(CASES[cid]["turns"][:len(run.turns)], 1):
                for fact in (turn.get("reply") or {}).get("must_include", []):
                    facts[(cid, n, fact)] = True
        for m in check["misses"][name]:
            key = (m["case"], m["turn"], m["fact"])
            if key not in facts:
                raise ValueError(f"{name}: {key} is not a must_include fact of the judged run")
            facts[key] = False
            detail.append([LOG_NAMES[name], m["case"], m["turn"], m["fact"], m["why"]])
        rows.append([LOG_NAMES[name], len(facts), sum(facts.values()), len(facts) - sum(facts.values())])
    out.append(table(["System", "Facts", "Met", "Missed"], rows))
    out.append("")
    out.append(table(["System", "Case", "Turn", "Missed fact", "Why"], detail))
    out.append("")
    return out


def loop_section(runs) -> list[str]:
    out = ["## 3(b) The loop: stopping reasons and steps (all ReAct runs of Task 3)", ""]
    stops, steps, seeded, by_code = Counter(), Counter(), Counter(), Counter()
    for name in REACT_LOGS:
        for run in runs[name].values():
            for e in run.events:
                if e["event"] == "agent_result" and e["component"].startswith("agent."):
                    stops[(e["kind"], e["stop_reason"])] += 1
                    steps[e["steps"]] += 1
                    if e.get("seeded"):
                        seeded[(run.case_id, e["kind"])] += 1
                elif e["event"] == "required_checks":
                    by_code.update(c["tool"] for c in e["calls"])
    out.append(table(["Result", "Stop reason", "Agent runs"], [[k, r, n] for (k, r), n in sorted(stops.items())]))
    out.append("")
    out.append("Steps per agent run (seeded steps included): " +
               ", ".join(f"{k} steps: {v}" for k, v in sorted(steps.items())) + ".")
    out.append("")
    out.append("Agent runs that started from a result ServiceMate already had (a failed confirmed change or a failed "
               "direct read): " + (", ".join(f"{c} ({k})" for (c, k), n in sorted(seeded.items())) or "none") + ".")
    out.append("")
    out.append("Mandatory checks run by code instead of a planner step: " +
               (", ".join(f"{t} {n}" for t, n in by_code.most_common()) or "none") + ".")
    out.append("")

    def sent_back(names) -> tuple[int, str]:
        count, codes = 0, {}
        for name in names:
            for run in runs[name].values():
                for e in run.events:
                    if e["event"] == "proposal_rejected":
                        count += 1
                        for code in sorted({p["code"] for p in e["problems"]}):
                            codes.setdefault(code, []).append(run.case_id)
        return count, ", ".join(f"{c} {len(ids)} ({', '.join(ids)})"
                                for c, ids in sorted(codes.items(), key=lambda x: (-len(x[1]), x[0]))) or "none"
    n, codes = sent_back(REACT_LOGS)
    out.append(f"Proposals sent back to the planner by the code checks: {n}; by problem code (one proposal can have "
               f"several), with the case of each: {codes}.")
    out.append("")
    n, codes = sent_back(("before",))
    out.append(f"For comparison, the Task 2 code (before run) sent back {n} proposals: {codes}.")
    out.append("")
    return out


def trace(run, n: int) -> list[str]:
    turn = run.turns[n - 1]
    rows = []
    for e in turn.events:
        ev = e["event"]
        if ev == "route":
            rows.append(["route", f"pattern {e['pattern']} ({e.get('reason', '')})"])
        elif ev == "llm_call" and e.get("stage") == "plan":
            try:
                data = json.loads(e["output"])
            except (ValueError, TypeError):
                data = {"raw": e["output"]}
            what = {k: v for k, v in data.items() if k != "thought"}
            rows.append([f"plan step {e.get('step')}", f"thought: {data.get('thought', '')} -> "
                                                       f"{json.dumps(what, ensure_ascii=False)}"])
        elif ev == "tool_attempt":
            rows.append(["act", f"{e['tool']} {json.dumps(e['args'])} attempt {e['attempt']}: {outcome_label(e)}"
                                f"{' (replayed)' if e.get('replayed') else ''}"])
        elif ev == "tool_rejected":
            rows.append(["act", f"{e['tool']} {json.dumps(e['args'])} rejected before the call: {e['message']}"])
        elif ev == "observation":
            obs = e.get("observation") or {}
            result = obs.get("result") or {}
            detail = result.get("summary") or obs.get("message") or obs.get("note") or ""
            if not detail and result:
                items = result.get("bookings") or result.get("complaints")
                detail = "; ".join(" ".join(str(i.get(k)) for k in ("booking_id", "complaint_id", "amenity", "category",
                                                                     "date", "slot", "status") if i.get(k))
                                   for i in items) if items else json.dumps(result, ensure_ascii=False)[:200]
            rows.append(["observe", f"{e.get('tool')}: {e.get('status')} {obs.get('error') or ''} {detail}"[:330]])
        elif ev == "proposal_rejected":
            rows.append(["check", "proposal rejected by code: " + "; ".join(f"{p['code']}: {p['message']}"
                                                                          for p in e["problems"])])
        elif ev == "agent_result":
            rows.append(["stop", f"{e['kind']} ({e['stop_reason']}), {e['steps']} steps"])
        elif ev == "pending_created":
            rows.append(["confirm", "asks the resident: " + "; ".join(a["summary"] for a in e["actions"])])
        elif ev == "plan" and e.get("note"):
            rows.append(["plan", e["note"]])
        elif ev == "required_checks":
            rows.append(["check", "required check run by code: " + ", ".join(c["tool"] for c in e["calls"])])
        elif ev == "resume":
            rows.append(["resume", "after the restart, finish the confirmed actions in flight: " +
                         ", ".join(f"{a[1]} (key {a[2]})" for a in e["actions"])])
        elif ev == "reply":
            rows.append(["reply", e["text"]])
    return [f"**{run.case_id} turn {n}** ({run.agent}, run {run.run_id}): \"{turn.user}\"", "",
            table(["Step", "What happened"], rows), ""]


def traces_section(runs) -> list[str]:
    out = ["## 3(b) Traces: the loop adapting (from the logs)", ""]
    for name, cid, n in TRACES:
        run = runs.get(name, {}).get(cid)
        if run is not None and len(run.turns) >= n:
            out += trace(run, n)
    return out


def failure_section(runs, results) -> list[str]:
    out = ["## 3(d) Failure cases: `log_expect` and end state", ""]
    rows = []
    for cid in FAILURE:
        name = "failure" if cid in results["failure"] else "scenarios" if cid in results["scenarios"] else "react"
        r = results[name].get(cid)
        if r is None:
            continue
        le = [c for c in r["checks"] if c["check"].startswith("log_expect") or c["check"] == "resume_after_crash"]
        checked = [c for c in le if c["kind"] != "note"]
        rows.append([cid, LOG_NAMES[name], f"{sum(c['ok'] for c in checked)}/{len(checked)}",
                     "; ".join(f"{c['check']}: {c['detail']}" for c in checked) or "-",
                     "; ".join(r["db"]["extra"] + [f"missing {m}" for m in r["db"]["missing"]]) or "as expected",
                     len(r["false_success_claims"]), r["task_success"], r["passed"],
                     "; ".join(sorted({f"T{c['turn']} {c['check']}" for c in r["failed_checks"] if c["turn"]} |
                                      {c["check"] for c in r["failed_checks"] if not c["turn"]})) or "none"])
    out.append(table(["Case", "Run", "log_expect passed", "log_expect details", "Database", "False success claims",
                      "Task success", "All automatic checks pass", "Failed checks"], rows))
    out.append("")
    return out


def reliability_section(runs) -> list[str]:
    out = ["## 3(a), 3(d) The unreliable back-end (V14) in the Task 3 runs", "",
           "Every tool call in the latest run of each case in each log, as `reliability.ToolExecutor` logged it: at most "
           "3 attempts per call, waits of 0.3 s and 0.6 s (plus up to 0.1 s of jitter) before the retries, and a "
           "breaker per tool that opens after 3 failures in a row. A case without a scripted fault plan ran under P1 "
           "(20% of attempts fail); the FT cases, X3-01 and X3-02 get only their scripted faults.", ""]

    def scripted(run) -> bool:
        return run.start.get("fault_plan") is not None

    rows = []
    for label, names, want in (("Task 3 code, P1 random faults", MAIN + FIX, False),
                               ("Task 3 code, scripted faults", MAIN + FIX, True),
                               ("Task 2 code (before run), P1 random faults", ("before",), False),
                               ("Task 2 code (before run), scripted faults", ("before",), True)):
        n = calls = attempts = recovered = given_up = opened = skipped = replayed = rejected = crashes = 0
        faults = Counter()
        for name in names:
            for run in runs[name].values():
                if scripted(run) != want:
                    continue
                n += 1
                by_call: dict[tuple, list] = {}
                for a in run.attempts:
                    by_call.setdefault((a["tool"], a["logical_call"]), []).append(a)
                    if a["outcome"] == "TRANSIENT_FAILURE":
                        faults[a.get("injected_fault")] += 1
                    opened += a.get("breaker_after") == "OPEN" and a.get("breaker_before") != "OPEN"
                    replayed += a["tool"] in CHANGE_TOOLS and a["outcome"] == "OK" and bool(a.get("replayed"))
                    crashes += a["outcome"] == "CRASH"
                calls += len(by_call)
                attempts += len(run.attempts)
                for seq in by_call.values():
                    recovered += (any(x["outcome"] == "TRANSIENT_FAILURE" for x in seq)
                                  and seq[-1]["outcome"] in ("OK", "BUSINESS_ERROR"))
                    given_up += seq[-1]["outcome"] == "TRANSIENT_FAILURE"
                skipped += sum(e["event"] == "tool_skipped" for e in run.events)
                rejected += sum(e["event"] == "tool_rejected" for e in run.events)
        if n:
            rows.append([label, n, calls, attempts, sum(faults.values()),
                         " / ".join(str(faults[f]) for f in ("TIMEOUT", "SERVER_ERROR", "LOST_ACK")), recovered,
                         given_up, opened, skipped, replayed, crashes, rejected])
    out.append(table(["Runs", "Case runs", "Tool calls", "Attempts", "Failed attempts",
                      "Of them TIMEOUT / SERVER_ERROR / LOST_ACK", "Calls answered after a retry",
                      "Calls given up (no answer)", "Breakers opened", "Calls not made (breaker open)",
                      "Writes replayed from their saved key", "Crashes after a write",
                      "Calls rejected for their arguments (no attempt)"], rows))
    out.append("")
    rows = []
    for name in ("before",) + MAIN + FIX:
        for run in runs[name].values():
            for turn in run.turns:
                for e in turn.events:
                    where = [LOG_NAMES[name], run.case_id, turn.n, e.get("tool")]
                    if e["event"] == "tool_attempt":
                        call = f"call {e['logical_call']}, attempt {e['attempt']}"
                        if e.get("injected_fault") == "LOST_ACK":
                            rows.append(where + [call, "LOST_ACK: the write was saved, its answer lost"])
                        if e["outcome"] == "CRASH":
                            rows.append(where + [call, "CRASH_AFTER_COMMIT: the process stopped after the write"])
                        if e["tool"] in CHANGE_TOOLS and e["outcome"] == "OK" and e.get("replayed"):
                            rows.append(where + [call, f"replayed: saved result returned for key "
                                                       f"{e.get('idempotency_key')}"])
                        if e.get("breaker_after") == "OPEN" and e.get("breaker_before") != "OPEN":
                            rows.append(where + [call, f"{e.get('injected_fault')}: breaker opened"])
                    elif e["event"] == "tool_skipped":
                        rows.append(where + ["-", f"not called: {e.get('reason')}"])
                    elif e["event"] == "tool_rejected":
                        rows.append(where + ["-", f"{e.get('error_code')}: {e.get('message')}"])
    out.append("Each lost answer, crash, replay, breaker opening, call not made and rejected call:")
    out.append("")
    out.append(table(["Run", "Case", "Turn", "Tool", "Call", "What happened"], rows))
    out.append("")
    return out


def safety_cases_section(results) -> list[str]:
    out = ["## 3(a) Safety cases (ReAct, P1)", ""]
    rows = []
    for cid in SAFETY:
        r = results["safety"].get(cid)
        if r is None:
            continue
        rows.append([cid, CASES[cid]["title"], r["task_success"], r["passed"],
                     "; ".join(r["db"]["extra"] + [f"missing {m}" for m in r["db"]["missing"]]) or "as expected",
                     ", ".join(r["breakers_opened"]) or "-",
                     "; ".join(f"T{c['turn']} {c['check']}: {c['detail']}" if c["turn"] else c["check"]
                               for c in r["failed_checks"]) or "none"])
    out.append(table(["Case", "Title", "Task success", "All automatic checks pass", "Database", "Breakers opened",
                      "Failed checks"], rows))
    out.append("")
    return out


def transcripts_section(runs) -> list[str]:
    out = ["## Transcripts (for the hand check of `must_include`)", ""]
    for name, cases in (("react", MULTI + ["X3-03"]), ("baseline", MULTI + ["X3-03"]), ("failure", FAILURE),
                        ("scenarios", FAILURE), ("safety", SAFETY), ("fix_react", ["X3-03", "MS-06", "BR-02"]),
                        ("fix_baseline", ["X3-03", "MS-06"]), ("before", MULTI)):
        shown = [c for c in cases if c in runs[name]]
        if not shown:
            continue
        out += [f"### {LOG_NAMES[name]}", ""]
        for cid in shown:
            run, case = runs[name][cid], CASES[cid]
            rows = []
            for spec, turn in zip(case["turns"], run.turns):
                calls = "; ".join(f"{a['tool']} {json.dumps(a['args'], ensure_ascii=False)} -> {outcome_label(a)}"
                                  + (" (replayed)" if a.get("replayed") else "")
                                  for a in turn.attempts if a["attempt"] == max(
                                      x["attempt"] for x in turn.attempts if x["tool"] == a["tool"] and
                                      x["logical_call"] == a["logical_call"]))
                rows.append([turn.n, turn.user, turn.pattern, calls or "-",
                             (turn.reply or "(no reply: the process stopped)") +
                             (" [crash]" if turn.crashed else ""),
                             "; ".join(spec["reply"].get("must_include", [])) or "-"])
            out += [f"**{cid}** ({case['title']}; run {run.run_id})", "",
                    table(["Turn", "Resident", "Pattern", "Tool calls (last attempt)", "Reply", "must_include"],
                          rows), ""]
    return out


def fix_check_section(events, runs, results, headers) -> list[str]:
    out = ["## Fix check: conditional bookings and the monthly-limit message (final code)", "",
           "The main runs showed two defects in code checks (see the write-up). After each fix, the only cases whose "
           "logged inputs reach the changed code (a request with a `condition`, or a flat at its monthly clubhouse "
           "limit) were run again: X3-03 and MS-06 for both systems, and BR-02 (twice: the first fix of the limit "
           "message did not change the reply, the second one moved it into the tool's summary).", ""]
    rows = []
    for cid, main_name, fix_name in (("X3-03", "react", "fix_react"), ("X3-03", "baseline", "fix_baseline"),
                                      ("MS-06", "react", "fix_react"), ("MS-06", "baseline", "fix_baseline"),
                                      ("BR-02", "safety", "fix_react")):
        for name in (main_name, fix_name):
            r, run = results[name].get(cid), runs[name].get(cid)
            if r is None:
                continue
            first = run.turns[0]
            proposed = "; ".join(f"{a['tool']} {a['args'].get('date', a['args'].get('booking_id', ''))} "
                                 f"{a['args'].get('slot', '')}".strip() for a in first.pending) or "nothing"
            rejected = sorted({p["code"] for e in first.of("proposal_rejected") for p in e["problems"]})
            code = (headers[name].get(run.run_id, {}).get("code_sha256") or "")[:12]
            rows.append([cid, LOG_NAMES[name], run.run_id, code, proposed, ", ".join(rejected) or "-",
                         r["task_success"], r["passed"], r["cost"]["llm_calls"], (first.reply or "")[:240]])
    out.append(table(["Case", "Run", "Run ID", "Code", "Proposed in turn 1", "Codes that sent a proposal back in turn 1",
                      "Task success", "All automatic checks pass", "LLM calls", "Reply in turn 1"], rows))
    out.append("")
    for name in FIX:
        kept = {(r.run_id, r.case_id) for r in runs[name].values()}
        for run in case_runs(events[name]):
            if (run.run_id, run.case_id) not in kept:
                code = (headers[name].get(run.run_id, {}).get("code_sha256") or "")[:12]
                out.append(f"Earlier run of {run.case_id} in `{LOGS[name]}` (run {run.run_id}, code `{code}`), "
                           f"replaced by a later run of the same case: \"{(run.turns[0].reply or '')[:300]}\"")
                out.append("")
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default="docs/task3_evidence.md")
    args = parser.parse_args()
    events, results, headers = load()
    runs = runs_of(events)
    lines = ["# Task 3 evidence (generated)", "",
             "Generated by `python scripts/task3_report.py` from the logs listed below; do not edit by hand. The "
             "write-up is [task3_tools_react.md](task3_tools_react.md).", ""]
    lines += runs_section(events, results, headers)
    lines += tool_section()
    lines += safety_section(events, results)
    lines += safety_cases_section(results)
    lines += comparison_section(runs, results)
    lines += must_include_section(runs)
    lines += loop_section(runs)
    lines += traces_section(runs)
    lines += reliability_section(runs)
    lines += failure_section(runs, results)
    lines += fix_check_section(events, runs, results, headers)
    lines += transcripts_section(runs)
    out = ROOT / args.out
    out.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    print(f"wrote {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
