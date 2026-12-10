"""Build docs/task6_evidence.md from the Task 6 logs. Every number in docs/task6_challenge_improvement.md comes from
this file.

    python scripts/task6_report.py [--out docs/task6_evidence.md]

Logs (all made with the same code, on one machine, one process at a time):
  e61       logs/task6_e61_tool_layer.jsonl  E6.1: the reliability layer without the LLM (scripts/task6_tool_layer.py)
  ft        logs/task6_ft_runs.jsonl         FT-01 to FT-10 (scripted faults) with the final code
  scenario  logs/task6_scenario_runs.jsonl   X6-01 to X6-06 (tests/task6_scenarios.json) and the follow-up chains:
                                             FT-03 -> IMP-01 (improvement on and off, from the same saved state) and
                                             X6-06, X6-03 -> X6-04, FT-06 -> X6-05; each later session a new process
  e62       logs/task6_e62_runs.jsonl        E6.2: MS-01 to MS-06 under P1, seeds 121 to 123, retries on and off
and, for comparison, the FT runs of Task 5 (logs/task5_qwen4b_cache_runs.jsonl: the code before Task 6).

Each case run is judged with servicemate/case_eval.py (test plan section 6). The must_include facts of the FT and
scenario runs were judged by hand (docs/task6_must_include.json); every judgment is checked here against the logged
runs. The logs are only read, never changed.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from servicemate.case_eval import (_done_changes, _ok_change_ids, case_runs, evaluate, outcome_label,  # noqa: E402
                                   read_events)
from servicemate.config import ROOT  # noqa: E402
from servicemate.conversation_manager import code_sha256  # noqa: E402
from servicemate.evaluation import percentile  # noqa: E402
from task2_report import mcnemar, wilson  # noqa: E402

LOGS = {"e61": "logs/task6_e61_tool_layer.jsonl", "ft": "logs/task6_ft_runs.jsonl",
        "scenario": "logs/task6_scenario_runs.jsonl", "e62": "logs/task6_e62_runs.jsonl",
        "e61_repeat": "logs/task6_e61_repeat.jsonl"}
TASK5 = "logs/task5_qwen4b_cache_runs.jsonl"
TASK5_SMALL = "logs/task5_qwen17b_cache_runs.jsonl"
JUDGED = ROOT / "docs" / "task6_must_include.json"
FT = [f"FT-{n:02d}" for n in range(1, 11)]
MS = [f"MS-{n:02d}" for n in range(1, 7)]
EDGE = ["X6-01", "X6-02", "X6-03"]
FIRST_SESSIONS = {"IMP-01": "FT-03", "X6-06": "FT-03", "X6-04": "X6-03", "X6-05": "FT-06"}
POLICY_NAMES = {"servicemate": "ServiceMate (3 attempts, same key, read-back)",
                "no_read_back": "Without the read-back (up to Task 5)",
                "no_retries": "Retries off (1 attempt), read-back on",
                "naive": "No reliability layer (1 attempt, no read-back)",
                "new_key": "3 attempts, new key per attempt, no read-back"}

TEST_CASES = json.loads((ROOT / "test-data" / "tests" / "test_cases.json").read_text(encoding="utf-8"))
EXTRA = json.loads((ROOT / "tests" / "task6_scenarios.json").read_text(encoding="utf-8"))
CASES = {c["id"]: c for c in TEST_CASES["cases"] + EXTRA["cases"]}
GLOBAL = TEST_CASES["global_assertions"]
SEED = json.loads((ROOT / "test-data" / "data" / "seed_db.json").read_text(encoding="utf-8"))
FLATS = {r["resident_id"]: r["flat_id"] for r in SEED["residents"]}
PROFILES = json.loads((ROOT / "test-data" / "tests" / "fault_profiles.json").read_text(encoding="utf-8"))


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


def rate(k: int, n: int, digits: int = 1) -> str:
    if not n:
        return "-"
    low, high = wilson(k, n)
    return f"{100 * k / n:.{digits}f}% [{100 * low:.{digits}f}-{100 * high:.{digits}f}] ({k:,}/{n:,})"


def share(k: int, n: int) -> str:
    return f"{k}/{n}" if n else "-"


def sec(value: float | None) -> str:
    return "-" if value is None else f"{value:.2f} s"


# ------------------------------------------------------------------------------------------------ loading
class Log:
    def __init__(self, rel: str):
        path = ROOT / rel
        self.rel = rel
        self.events = read_events([path]) if path.exists() else []
        self.headers = {e["run_id"]: e for e in self.events if e["event"] == "run_header"}
        self.runs = case_runs(self.events)

    def settings(self, run) -> dict:
        return (self.headers.get(run.run_id) or {}).get("settings") or {}


def label(log: Log, run) -> str:
    """IMP-01 ran twice from the same saved state: with the follow-up and without it."""
    if run.case_id == "IMP-01" and log.settings(run).get("follow_up_failed_requests") is False:
        return "IMP-01 (off)"
    return run.case_id


def judge(log: Log) -> dict:
    """Latest run per label, judged. A follow-up session may mention changes made in its first session, so those back
    its claims (as for the memory journey in Task 4)."""
    latest = {}
    for run in log.runs:
        latest[label(log, run)] = run
    out = {}
    for name, run in latest.items():
        case = CASES[run.case_id]
        first = latest.get(FIRST_SESSIONS.get(run.case_id, ""))
        earlier = _done_changes(first.events) if first is not None else []
        out[name] = {"run": run, "result": evaluate(case, run, GLOBAL, FLATS.get(case["resident_id"]), earlier)}
    return out


def calls_of(run, turn=None) -> list[list[dict]]:
    """Attempts grouped by logical call, in order (a call's attempts share tool and logical call number)."""
    attempts = [a for a in run.attempts if turn is None or a.get("turn") == turn]
    groups: dict[tuple, list[dict]] = {}
    for a in attempts:
        groups.setdefault((a["tool"], a["logical_call"], a.get("caller", "").endswith("_read_back")), []).append(a)
    return list(groups.values())


def calls_text(run, turn=None) -> str:
    parts = []
    for group in calls_of(run, turn):
        a = group[0]
        outcomes = ", ".join(outcome_label(x) for x in group)
        extra = " (read-back)" if a.get("caller", "").endswith("_read_back") else ""
        breaker = group[-1].get("breaker_after")
        parts.append(f"{a['tool']}#{a['logical_call']}{extra}: {outcomes}" +
                     (f" [breaker {breaker}]" if breaker == "OPEN" else "") +
                     (" [replayed]" if any(x.get("replayed") for x in group) else ""))
    skipped = [e for e in run.events if e["event"] == "tool_skipped" and (turn is None or e.get("turn") == turn)]
    parts += [f"{e['tool']}: not called (breaker open)" for e in skipped]
    return "; ".join(parts) or "none"


def fault_cost(attempts: list[dict]) -> float:
    """Seconds a turn or call lost to faults: the failed attempts (a simulated timeout takes 0.2 s) and the waits
    before retries."""
    return sum(a.get("latency_ms", 0) / 1000 + (a.get("wait_before_retry_s") or 0) for a in attempts
               if a["outcome"] == "TRANSIENT_FAILURE")


# ------------------------------------------------------------------------------------------------ runs
def runs_section(logs: dict) -> list[str]:
    out = ["## Runs", "",
           "Every case starts from the seed database and empty memory (scripts/run_case.py), except a follow-up "
           "session, which starts from the saved state its first session left (`--continue`, a new process). All runs "
           "were made one after another on one otherwise idle machine. A case is judged on its latest complete run in "
           "its log (IMP-01: per setting of the follow-up).", ""]
    rows = []
    for name, log in logs.items():
        for h in log.headers.values():
            s = h.get("settings") or {}
            starts = [e for e in log.events if e["event"] == "case_start" and e["run_id"] == h["run_id"]]
            ends = [e for e in log.events if e["event"] == "case_end" and e["run_id"] == h["run_id"]]
            cases = ", ".join(dict.fromkeys(e["case_id"] for e in starts)) or "-"
            rows.append([log.rel, h["run_id"], s.get("fault_profile"), s.get("fault_seed"),
                         "on" if s.get("tool_retries", True) else "off",
                         "on" if s.get("read_back_failed_writes", True) else "off",
                         "on" if s.get("follow_up_failed_requests", True) else "off",
                         (h.get("code_sha256") or "")[:12], f"{len(ends)}/{len(starts)}" if starts else "-", cases])
    out.append(table(["Log", "Run", "Faults", "Seed", "Retries", "Read-back", "Follow-up", "Code SHA-256",
                      "Cases complete/started", "Cases"], rows))
    headers = [h for log in logs.values() for h in log.headers.values()]
    llm = next((h.get("llm") for h in headers if (h.get("llm") or {}).get("backend") == "hf"), None)
    if llm:
        out += ["", f"Model and machine (from the run headers): {llm.get('model')} revision "
                    f"{(llm.get('revision') or '')[:8]}, {llm.get('dtype')}, {llm.get('cpu')}, {llm.get('machine')}, "
                    f"torch {llm.get('torch')}, transformers {llm.get('transformers')}, {llm.get('threads')} threads, "
                    f"batch size {llm.get('batch_size')}, {llm.get('decoding')}, prefix cache "
                    f"{'on' if (headers[-1].get('settings') or {}).get('llm_prefix_cache') else 'off'}."]
    shas = sorted({h.get("code_sha256") for h in headers if h.get("code_sha256")})
    out += ["", f"Code SHA-256 of the runs: {', '.join(f'`{s[:12]}`' for s in shas)}; of the files in this repository "
                f"now: `{code_sha256()[:12]}`.", ""]
    return out


# ------------------------------------------------------------------------------------------------ E6.1
def e61_data(log: Log) -> dict:
    """Per policy: the per-seed summaries and their pooled counts."""
    out: dict[str, dict] = {}
    for e in [e for e in log.events if e["event"] == "e61_summary"]:
        p = out.setdefault(e["policy"], {"seeds": [], "attempts": Counter(), "faults": Counter(), "calls": {},
                                         "tasks": Counter(), "writes": Counter(), "read_back": Counter(),
                                         "wait_call": [], "wait_task": [], "listed": []})
        p["seeds"].append(e)
        p["attempts"].update(e["attempts"])
        p["faults"].update(e["injected_faults"])
        p["tasks"].update(e["task_outcomes"])
        p["writes"].update(e["writes"])
        p["read_back"].update(e["read_back_verdicts"])
        for tool, c in e["calls"].items():
            p["calls"].setdefault(tool, Counter()).update(c)
        p["listed"] += [{**x, "seed": e["seed"]} for x in e["listed_tasks"]]
    return out


def analytic(policy: str) -> dict:
    """What the fault model predicts for a policy (P1: each attempt fails with probability f; a failed write attempt
    is a lost acknowledgement with probability l)."""
    prof = PROFILES["profiles"]["P1_random"]
    f, lost = prof["fault_rate"], prof["type_mix"]["LOST_ACK"]
    n = 3 if policy in ("servicemate", "no_read_back", "new_key") else 1
    call_ok = 1 - f ** n
    all_fail = f ** n
    booked_if_all_fail = 1 - (1 - lost) ** n
    out = {"call_ok": call_ok, "breaker": f ** 3 if n == 3 else None, "task": call_ok ** 3}
    if policy in ("no_read_back", "naive"):
        out["unreported"] = all_fail * booked_if_all_fail
    elif policy == "servicemate":
        out["unreported"] = 0.0
        out["unknown"] = all_fail * f ** 3
    elif policy == "no_retries":
        out["unreported"] = 0.0
        out["unknown"] = f * f
    elif policy == "new_key":
        # a lost acknowledgement followed by an attempt that reaches the back-end, which refuses the second write
        out["misreported"] = f * lost * (1 - f) + (1 - lost) * f * f * lost * (1 - f) + f * lost * f * (1 - f)
    return out


def e61_section(log: Log, repeat_log: Log | None = None) -> tuple[list[str], dict]:
    data = e61_data(log)
    out = ["## 6(a) E6.1: the reliability layer without the LLM", ""]
    if not data:
        return out + ["No E6.1 run in the log yet.", ""], data
    setup = next(e for e in log.events if e["event"] == "e61_setup")
    tasks = setup["tasks"]
    out += [f"Each task is MS-01's chain run through the real `ToolExecutor`, `FaultInjector`, `CircuitBreaker` and "
            f"back-end tools on a copy of the seed database: check_dues, then check_availability, then book_amenity "
            f"(the clubhouse on Sat 5 Dec, AFTERNOON), stopping when a check fails, as the agent does. {tasks:,} tasks "
            f"per policy and seed, seeds {', '.join(map(str, setup['seeds']))}, profile P1_random (20% of attempts "
            f"fail: 40% timeouts, 40% server errors, 20% lost acknowledgements on writes). Every policy meets the "
            f"same faults. Rates are pooled over the seeds, with 95% Wilson intervals.", ""]
    rows = []
    for name, p in data.items():
        att = sum(p["attempts"].values())
        failed = att - p["faults"].get("none", 0)
        reads = [p["calls"].get(t, Counter()) for t in ("check_dues", "check_availability")]
        read_calls, read_ok = sum(c["calls"] for c in reads), sum(c["ok"] for c in reads)
        book = p["calls"].get("book_amenity", Counter())
        calls = sum(c["calls"] for c in p["calls"].values())
        opened = sum(c["breaker_opened"] for c in p["calls"].values())
        n_tasks = p["tasks"]["tasks"]
        rows.append([POLICY_NAMES[name], rate(failed, att), rate(read_ok, read_calls), rate(book["ok"], book["calls"]),
                     rate(opened, calls, 2), rate(p["tasks"]["success"], n_tasks)])
    out.append(table(["Policy", "Attempts that failed", "Read calls answered", "Write calls done",
                      "Calls left unavailable (breaker opened)", "3-call tasks completed"], rows))
    out += ["", "What the caller was told about each write, against the database after the task (the booking is "
                "counted, then removed):", ""]
    rows = []
    for name, p in data.items():
        w = p["writes"]
        n = w.get("attempted", 0)
        rows.append([POLICY_NAMES[name], n, w.get("done_first_reply", 0), w.get("done_replayed", 0),
                     w.get("done_read_back", 0), w.get("reported_not_done", 0), w.get("reported_unknown", 0),
                     w.get("reported_refused", 0),
                     rate(w.get("unreported_changes", 0), n, 2), rate(w.get("misreported_refusals", 0), n, 2),
                     w.get("duplicates", 0)])
    out.append(table(["Policy", "Writes", "Done (first reply)", "Done (replayed after a lost reply)",
                      "Done (found by the read-back)", "Reported not done", "Reported unknown", "Reported refused",
                      "Unreported changes (saved, reported not done)", "Misreported (saved, reported refused)",
                      "Duplicate bookings"], rows))
    out += ["", "Waiting caused by faults (simulated timeouts of 0.2 s and the waits before retries; recorded, not "
                "slept):", ""]
    rows = []
    for name, p in data.items():
        per_call = [s["waiting_s"]["per_call"] for s in p["seeds"]]
        waited = [s["waiting_s"]["per_call_with_wait"] for s in p["seeds"]]
        per_task = [s["waiting_s"]["per_task"] for s in p["seeds"]]
        n_calls = sum(x["n"] for x in per_call)
        rows.append([POLICY_NAMES[name], f"{sum(x['total'] for x in per_call) / n_calls:.3f} s" if n_calls else "-",
                     f"{sum(x['n'] for x in waited):,} ({100 * sum(x['n'] for x in waited) / n_calls:.1f}%)",
                     " / ".join(sec(x["p50"]) for x in waited), " / ".join(sec(x["p95"]) for x in waited),
                     " / ".join(sec(x["max"]) for x in waited),
                     f"{sum(x['total'] for x in per_task) / sum(x['n'] for x in per_task):.3f} s"])
    out.append(table(["Policy", "Mean per call", "Calls that waited", "Median of those (per seed)",
                      "95th percentile (per seed)", "Longest (per seed)", "Mean per task"], rows))
    out += ["", "Per seed (ServiceMate's policy and the client without the reliability layer):", ""]
    rows = []
    for name in ("servicemate", "naive"):
        for s in data.get(name, {}).get("seeds", []):
            att = sum(s["attempts"].values())
            rows.append([POLICY_NAMES[name], s["seed"], f"{100 * (att - s['injected_faults'].get('none', 0)) / att:.1f}%",
                         f"{100 * s['task_outcomes'].get('success', 0) / s['tasks']:.1f}%",
                         s["writes"].get("unreported_changes", 0), s["writes"].get("duplicates", 0),
                         s["fingerprint"][:12], s["elapsed_s"]])
    out.append(table(["Policy", "Seed", "Attempts failed", "Tasks completed", "Unreported changes", "Duplicates",
                      "Fingerprint", "Run time (s)"], rows))
    repeat = {(e["policy"], e["seed"]): e["fingerprint"] for e in (repeat_log.events if repeat_log else [])
              if e["event"] == "e61_summary"}
    if repeat:
        runs = [s for p in data.values() for s in p["seeds"]]
        same = sum(1 for s in runs if repeat.get((s["policy"], s["seed"])) == s["fingerprint"])
        out += ["", f"Repeat run in a fresh process ({repeat_log.rel}): {same} of {len(runs)} policy-and-seed "
                    f"fingerprints identical to the run above (a fingerprint hashes every task's stop point, reported "
                    f"write outcome and booking count)."]
    out += ["", "The fault model's prediction for each policy (f = 0.2 per attempt, a failed write attempt is a lost "
                "acknowledgement with probability 0.2):", ""]
    rows = []
    for name in data:
        a = analytic(name)
        rows.append([POLICY_NAMES[name], f"{100 * a['call_ok']:.1f}%", f"{100 * a['task']:.1f}%",
                     f"{100 * a['breaker']:.2f}%" if a.get("breaker") is not None else "-",
                     f"{100 * a['unreported']:.2f}%" if "unreported" in a else "-",
                     f"{100 * a['unknown']:.3f}%" if "unknown" in a else "-",
                     f"{100 * a['misreported']:.2f}%" if "misreported" in a else "-"])
    out.append(table(["Policy", "Call answered", "3-call task", "Breaker opens per call", "Unreported writes",
                      "Writes reported unknown", "Misreported writes"], rows))
    unreported = [x for x in data.get("no_read_back", {}).get("listed", []) if x["kind"] == "unreported_change"]
    if unreported:
        out += ["", f"The {len(unreported)} writes without the read-back that were saved but reported not done "
                    f"(seed, task: attempts of the task):", ""]
        out += [f"- seed {x['seed']}, task {x['task']}: {', '.join(t for t in x['attempts'] if t.startswith('book'))}"
                for x in unreported[:12]]
        if len(unreported) > 12:
            out.append(f"- ... and {len(unreported) - 12} more, all with every attempt failed and at least one lost "
                       f"acknowledgement" if all(any("LOST_ACK" in t for t in x["attempts"]) for x in unreported)
                       else f"- ... and {len(unreported) - 12} more")
        found = [x for x in data.get("servicemate", {}).get("listed", [])]
        out += ["", f"The same tasks under ServiceMate's policy: {len(found)} writes listed as unreported, misreported, "
                    f"unknown or duplicate; the read-back verdicts were {dict(data['servicemate']['read_back'])}."]
    out.append("")
    return out, data


# ------------------------------------------------------------------------------------------------ FT and edge cases
def db_text(result: dict) -> str:
    db = result["db"]
    return "; ".join([f"missing {m}" for m in db["missing"]] + [f"extra {x}" for x in db["extra"]]) or \
        f"{db['matched']} expected change(s), nothing else"


def checks_text(result: dict) -> str:
    failed = result["failed_checks"]
    return "all passed" if not failed else "; ".join(f"{c['check']}" + (f" T{c['turn']}" if c["turn"] else "") +
                                                     f": {c['detail']}" for c in failed)


def log_expect_text(result: dict) -> str:
    rows = [c for c in result["checks"] if c["check"].startswith("log_expect") or c["check"] == "resume_after_crash"]
    return "; ".join(f"{'ok' if c['ok'] else 'FAIL'} {c['detail']}" for c in rows if c["kind"] != "note") or "-"


def ft_section(ft: dict, task5: dict) -> list[str]:
    out = ["## FT-01 to FT-10 with the final code (scripted faults)", "",
           "The ten failure cases of the frozen test set, run with the Task 6 code. *Task 5* is the same case in Task "
           "5's run E3 (the code before Task 6, same model and machine).", ""]
    rows = []
    for cid in FT:
        if cid not in ft:
            rows.append([cid, CASES[cid]["title"], "not run yet", "", "", "", "", ""])
            continue
        r, run = ft[cid]["result"], ft[cid]["run"]
        before = task5.get(cid)
        rows.append([cid, CASES[cid]["title"], "yes" if r["passed"] else "no", log_expect_text(r),
                     db_text(r),
                     len(r["false_success_claims"]), calls_text(run),
                     ("passed" if before["result"]["passed"] else "failed") if before else "-"])
    out.append(table(["Case", "What it tests", "All automatic checks", "log_expect", "Database end state",
                      "False success claims", "Tool calls (attempt outcomes)", "Task 5"], rows))
    failed = [(cid, ft[cid]["result"]) for cid in FT if cid in ft and not ft[cid]["result"]["passed"]]
    if failed:
        out += ["", "Failed checks:", ""] + [f"- {cid}: {checks_text(r)}" for cid, r in failed]
    out.append("")
    return out


def edge_section(sc: dict) -> list[str]:
    out = ["## Edge cases X6-01 to X6-03 (tests/task6_scenarios.json)", ""]
    rows = []
    for cid in EDGE:
        if cid not in sc:
            rows.append([cid, CASES[cid]["title"], "not run yet", "", "", "", ""])
            continue
        r, run = sc[cid]["result"], sc[cid]["run"]
        backs = [f"{e['tool']} -> {e['read_tool']}: {e['verdict']}" + (f" ({e['record_id']})" if e.get("record_id")
                                                                     else "")
                 for e in run.events if e["event"] == "read_back"]
        restored = [e for e in run.events if e["event"] == "session_start" and e.get("restored")]
        rows.append([cid, CASES[cid]["title"], "yes" if r["passed"] else "no", log_expect_text(r),
                     db_text(r),
                     "; ".join(backs) or "-",
                     ", ".join(f"after restart: breakers {e.get('breakers')}" for e in restored) or "-"])
    out.append(table(["Case", "Edge case", "All automatic checks", "log_expect", "Database end state", "Read-back",
                      "Restart"], rows))
    for cid in EDGE:
        if cid in sc and not sc[cid]["result"]["passed"]:
            out += ["", f"{cid} failed checks: {checks_text(sc[cid]['result'])}"]
    out.append("")
    return out


# ------------------------------------------------------------------------------------------------ E6.2
def e62_runs(log: Log) -> list[dict]:
    rows = []
    for run in log.runs:
        s = log.settings(run)
        result = evaluate(CASES[run.case_id], run, GLOBAL, FLATS.get(CASES[run.case_id]["resident_id"]))
        attempts = run.attempts
        failed = [a for a in attempts if a["outcome"] == "TRANSIENT_FAILURE"]
        outage = sorted({e["tool"] for e in run.events if e["event"] == "observation" and
                         e.get("status") == "UNAVAILABLE"})
        known = _ok_change_ids(run.events)
        unreported = [c["key"] for c in run.db_changes if c["key"] not in known]
        turns = [fault_cost([a for a in attempts if a.get("turn") == t.n]) for t in run.turns]
        rows.append({"case": run.case_id, "seed": s.get("fault_seed"), "retries": s.get("tool_retries", True),
                     "run": run, "result": result, "attempts": len(attempts), "failed": len(failed),
                     "faults": Counter(a.get("injected_fault") for a in failed),
                     "lost_acks": sum(1 for a in failed if a.get("injected_fault") == "LOST_ACK"),
                     "replays": sum(1 for a in attempts if a.get("replayed")),
                     "retries_made": sum(1 for a in attempts if a["attempt"] > 1),
                     "read_backs": Counter(e["verdict"] for e in run.events if e["event"] == "read_back"),
                     "outage": outage, "unreported": unreported, "turn_fault_s": turns,
                     "calls": sum(1 for a in attempts if a["attempt"] == 1), "cost": run.cost()})
    return rows


def p0_calls() -> dict[str, tuple[int, int]]:
    """(read calls, change calls) each MS case made without faults (Task 5 run E3, profile P0, same model)."""
    log = Log(TASK5)
    out = {}
    for run in log.runs:
        if run.case_id in MS:
            first = [a for a in run.attempts if a["attempt"] == 1]
            writes = sum(1 for a in first if a["tool"] in ("book_amenity", "cancel_booking", "raise_complaint"))
            out[run.case_id] = (len(first) - writes, writes)
    return out


def call_success(retries: bool) -> tuple[float, float]:
    """Probability that a read and a change call succeed under P1. A change call also succeeds when every attempt
    failed but one of them was a lost acknowledgement (the write was saved) and the read-back's call gets through."""
    prof = PROFILES["profiles"]["P1_random"]
    f, lost = prof["fault_rate"], prof["type_mix"]["LOST_ACK"]
    n = 3 if retries else 1
    read = 1 - f ** n
    return read, read + f ** n * (1 - (1 - lost) ** n) * read


def e62_section(log: Log) -> tuple[list[str], list[dict]]:
    rows = e62_runs(log)
    out = ["## 6(a) E6.2: end to end with the LLM (MS-01 to MS-06 under P1, retries on and off)", ""]
    if not rows:
        return out + ["No E6.2 run in the log yet.", ""], rows
    n_calls = p0_calls()
    on_read, on_write = call_success(True)
    off_read, off_write = call_success(False)
    out += ["Each multi-step case ran under P1_random with three seeds, once with retries (up to 3 attempts per call) "
            "and once without (1 attempt); everything else, the read-back included, was the same. *Expected* is the "
            "number of runs in which every call succeeds if each case makes the calls it made without faults (Task 5, "
            f"E3; reads and changes: {', '.join(f'{c} {r}+{w}' for c, (r, w) in n_calls.items())}) and a read succeeds "
            f"with probability {on_read:.3f} with retries and {off_read:.3f} without, a change with {on_write:.4f} and "
            f"{off_write:.3f} (a lost acknowledgement that the read-back confirms counts as success).", ""]
    table_rows = []
    for retries in (True, False):
        arm = [r for r in rows if r["retries"] is retries]
        if not arm:
            continue
        p_read, p_write = call_success(retries)
        expected = sum(p_read ** n_calls.get(r["case"], (2, 1))[0] * p_write ** n_calls.get(r["case"], (2, 1))[1]
                       for r in arm)
        ok = sum(r["result"]["task_success"] for r in arm)
        attempts = sum(r["attempts"] for r in arm)
        failed = sum(r["failed"] for r in arm)
        waits = [w for r in arm for w in r["turn_fault_s"] if w > 0]
        table_rows.append([
            "on (3 attempts)" if retries else "off (1 attempt)", len(arm), rate(ok, len(arm), 0),
            f"{expected:.1f} of {len(arm)}", sum(r["result"]["passed"] for r in arm),
            sum(len(r["result"]["false_success_claims"]) for r in arm), sum(r["result"]["duplicates"] for r in arm),
            sum(len(r["unreported"]) for r in arm), rate(failed, attempts),
            sum(1 for r in arm if r["outage"]), sum(r["retries_made"] for r in arm),
            f"{sum(r['lost_acks'] for r in arm)} / {sum(r['replays'] for r in arm)}",
            ", ".join(f"{k} {v}" for k, v in sum((r["read_backs"] for r in arm), Counter()).items()) or "none",
            f"{len(waits)}: {sec(percentile(waits, 0.5))} / {sec(percentile(waits, 0.95))}" if waits else "0"])
    out.append(table(["Retries", "Case runs", "Task success", "Expected", "All automatic checks",
                      "False success claims", "Duplicate changes", "Unreported changes", "Attempts that failed",
                      "Runs with a tool left unavailable", "Retries made", "Lost acknowledgements / replays",
                      "Read-backs", "Turns that lost time to faults: p50 / p95"], table_rows))
    e3 = {r.case_id: [e["output"] for e in r.events if e["event"] == "llm_call"] for r in Log(TASK5).runs
          if r.case_id in MS}
    same = []
    for retries in (True, False):
        arm = [r for r in rows if r["retries"] is retries]
        if arm:
            n = sum(1 for r in arm if [e["output"] for e in r["run"].events if e["event"] == "llm_call"] ==
                    e3.get(r["case"]))
            same.append(f"{n} of {len(arm)} runs {'with' if retries else 'without'} retries")
    out += ["", "Runs in which every LLM output was byte for byte that of the same case without faults (Task 5, E3, "
                f"same model and machine): {'; '.join(same)}."]
    on = {(r["case"], r["seed"]): r["result"]["task_success"] for r in rows if r["retries"]}
    off = {(r["case"], r["seed"]): r["result"]["task_success"] for r in rows if not r["retries"]}
    pairs = [k for k in on if k in off]
    if pairs:
        b = sum(1 for k in pairs if on[k] and not off[k])
        c = sum(1 for k in pairs if off[k] and not on[k])
        out += ["", f"Paired by case and seed ({len(pairs)} pairs): task success only with retries in {b}, only without "
                    f"them in {c}; exact McNemar p = {mcnemar(b, c):.3f}."]
    out += ["", "Per case and seed (task success; the tools left unavailable, if any):", ""]
    matrix = []
    for case in MS:
        for seed in sorted({r["seed"] for r in rows}):
            cells = [case, seed]
            for retries in (True, False):
                r = next((x for x in rows if x["case"] == case and x["seed"] == seed and x["retries"] is retries),
                         None)
                if r is None:
                    cells.append("not run")
                    continue
                cells.append(("success" if r["result"]["task_success"] else "not done") +
                             (f" ({', '.join(r['outage'])} unavailable)" if r["outage"] else "") +
                             (f"; faults {sum(r['faults'].values())}" if r["failed"] else ""))
            matrix.append(cells)
    out.append(table(["Case", "Seed", "Retries on", "Retries off"], matrix))
    cost = []
    for retries in (True, False):
        arm = [r for r in rows if r["retries"] is retries]
        if arm:
            cost.append(["on" if retries else "off", sum(r["cost"]["llm_calls"] for r in arm) / len(arm),
                         sum(r["calls"] for r in arm) / len(arm),
                         sum(r["cost"]["wall_s"] for r in arm) / len(arm),
                         sum(sum(r["turn_fault_s"]) for r in arm)])
    out += ["", "Cost per case run:", "",
            table(["Retries", "LLM calls", "Tool calls", "Wall time (s)", "Time lost to faults, all runs (s)"], cost)]
    failed_checks = [(r["case"], r["seed"], r["retries"], checks_text(r["result"])) for r in rows
                     if not r["result"]["passed"]]
    if failed_checks:
        out += ["", "Runs that failed an automatic check:", ""]
        out += [f"- {c} seed {s}, retries {'on' if on else 'off'}: {t}" for c, s, on, t in failed_checks]
    out.append("")
    return out, rows


# ------------------------------------------------------------------------------------------------ 6(b) follow-up
def follow_up_events(run) -> list[str]:
    out = []
    for e in run.events:
        if e["event"] == "follow_up_offered":
            out.append(f"T{e['turn']} offered ({e['request_status']})")
        elif e["event"] == "follow_up_answer":
            out.append(f"T{e['turn']} answer: {e['verdict']}")
        elif e["event"] == "memory_write" and e.get("kind") == "failed_request":
            out.append(f"T{e['turn']} request {e['status']}")
    return out


def improvement_section(sc: dict) -> list[str]:
    out = ["## 6(b) Own improvement: follow-up of failed requests in the next session", ""]
    pairs = [("IMP-01", "FT-03 then IMP-01, improvement on"), ("IMP-01 (off)", "FT-03 then IMP-01, improvement off"),
             ("X6-04", "X6-03 then X6-04"), ("X6-05", "FT-06 then X6-05"), ("X6-06", "FT-03 then X6-06 (13 Dec)")]
    rows = []
    for name, what in pairs:
        if name not in sc:
            rows.append([name, what, "not run yet", "", "", "", "", "", ""])
            continue
        r, run = sc[name]["result"], sc[name]["run"]
        cost = run.cost()
        memory = (run.end.get("memory") or {}).get(CASES[run.case_id]["resident_id"], {})
        requests = [f"{e['status']}: {e['text']}" for e in memory.get("episodes", []) if e["kind"] == "failed_request"]
        rows.append([name, what, "yes" if r["task_success"] else "no", "yes" if r["passed"] else "no",
                     db_text(r),
                     f"{len(run.turns)} turns, {cost['llm_calls']} LLM calls, "
                     f"{cost['prompt_tokens'] + cost['completion_tokens']:,} tokens, {cost['wall_s']} s",
                     "; ".join(follow_up_events(run)) or "none", " | ".join(requests) or "none",
                     checks_text(r)])
    out.append(table(["Run", "Chain", "Task success", "All automatic checks", "Database end state", "Cost",
                      "Follow-up events", "Failed requests in memory at the end", "Checks"], rows))
    first = [(cid, sc[cid]) for cid in ("FT-03", "FT-06", "X6-03") if cid in sc]
    if first:
        out += ["", "The first sessions of the chains, and what they kept for a follow-up:", ""]
        rows = []
        for cid, j in first:
            memory = (j["run"].end.get("memory") or {}).get(CASES[cid]["resident_id"], {})
            kept = [f"{e['status']} (ref {e['ref']}): {e['text']}" for e in memory.get("episodes", [])
                    if e["kind"] == "failed_request"]
            rows.append([cid, "yes" if j["result"]["passed"] else "no", calls_text(j["run"]), " | ".join(kept)])
        out.append(table(["Case", "All automatic checks", "Tool calls", "Kept for a follow-up"], rows))
    on, off = sc.get("IMP-01"), sc.get("IMP-01 (off)")
    if on and off:
        first_off = off["run"].turns[0]
        prompt = next((e["prompt"][-1]["content"] for e in first_off.llm("respond")), "")
        kept = next((e["text"] for e in (off["run"].end.get("memory") or {}).get("R005", {}).get("episodes", [])
                     if e["kind"] == "failed_request"), "")
        answer_event = next((e for e in on["run"].events if e["event"] == "follow_up_answer"), None)
        out += ["", "Without the follow-up, the reply prompt of turn 1 held the failed request in its saved memory: "
                    f"{'yes' if kept and kept in prompt else 'no'} (\"{kept}\"); the reply was \"{first_off.reply}\"."]
        if answer_event:
            out += ["", f"With the follow-up, the understand step read turn 2 (\"{on['run'].turns[1].user}\") as "
                        f"{answer_event['before']}; the answer was read as '{answer_event['verdict']}' and the turn ran "
                        f"as {answer_event['after']}."]
        out += ["", "IMP-01 turn by turn, with and without the follow-up (same saved state, same messages):", ""]
        rows = []
        for t_on, t_off in zip(on["run"].turns, off["run"].turns):
            rows.append([t_on.n, t_on.user, f"{t_on.pattern}; {calls_text(on['run'], t_on.n)}; {len(t_on.llm())} LLM",
                         t_on.reply, f"{t_off.pattern}; {calls_text(off['run'], t_off.n)}; {len(t_off.llm())} LLM",
                         t_off.reply])
        out.append(table(["Turn", "Resident", "On: route, tools, LLM calls", "On: reply", "Off: route, tools, LLM calls",
                          "Off: reply"], rows))
    out.append("")
    return out


# ------------------------------------------------------------------------------------------------ hand check
def must_include(sets: dict) -> dict:
    """The hand check (docs/task6_must_include.json), validated: every judged run must be the latest run of its
    case in its log, and every miss must name a real must_include fact of a judged turn."""
    if not JUDGED.exists():
        return {}
    data = json.loads(JUDGED.read_text(encoding="utf-8"))
    out = {}
    for name, spec in data["runs"].items():
        judged = sets.get(name, {})
        problems, total = [], 0
        for key, j in judged.items():
            run = j["run"]
            if run.run_id not in spec["run_ids"]:
                problems.append(f"{key}: latest run {run.run_id} was not judged")
            total += sum(len(CASES[run.case_id]["turns"][t.n - 1]["reply"].get("must_include") or [])
                         for t in run.turns)
        misses = data["misses"].get(name, [])
        for m in misses:
            key = m["case"]
            if key not in judged:
                problems.append(f"{key}: not a judged run")
                continue
            facts = CASES[judged[key]["run"].case_id]["turns"][m["turn"] - 1]["reply"].get("must_include") or []
            if m["fact"] not in facts:
                problems.append(f"{key} T{m['turn']}: '{m['fact']}' is not a must_include fact of that turn")
        out[name] = {"total": total, "missed": len(misses), "met": total - len(misses), "problems": problems,
                     "misses": misses, "missed_cases": {m["case"] for m in misses}, "cases": len(judged)}
    return out


def must_include_section(judged: dict, sets: dict) -> list[str]:
    out = ["## must_include facts (hand check)", ""]
    if not judged:
        return out + ["Not judged yet.", ""]
    data = json.loads(JUDGED.read_text(encoding="utf-8"))
    out += [data["rule"], ""]
    rows = []
    for name, j in judged.items():
        every = sum(1 for key, x in sets[name].items() if x["result"]["passed"] and key not in j["missed_cases"])
        rows.append([name, j["cases"], j["total"], j["met"], f"{every}/{j['cases']}", "; ".join(j["problems"]) or "none"])
    out.append(table(["Runs", "Case runs", "Facts", "Met", "Every check (automatic and facts)", "Validation problems"],
                     rows))
    for name, j in judged.items():
        if j["misses"]:
            out += ["", f"Misses ({name}):", ""]
            out.append(table(["Case", "Turn", "Fact", "Why"], [[m["case"], m["turn"], m["fact"], m["why"]]
                                                              for m in j["misses"]]))
    out.append("")
    return out


# ------------------------------------------------------------------------------------------------ expected vs actual
def expected_actual_section(e61: dict, ft: dict, sc: dict, e62: list[dict]) -> list[str]:
    out = ["## Expected vs actual (test plan section 8.1, and the Task 6 edge cases)", ""]
    rows = []
    sm, naive = e61.get("servicemate"), e61.get("naive")
    if sm:
        att = sum(sm["attempts"].values())
        failed = att - sm["faults"].get("none", 0)
        e62_att = sum(r["attempts"] for r in e62)
        e62_failed = sum(r["failed"] for r in e62)
        rows.append(["Failure rate per attempt", "about 20%", f"E6.1: {rate(failed, att)}" +
                     (f"; E6.2: {rate(e62_failed, e62_att)}" if e62_att else ""), "E6.1, E6.2"])
        calls = sum(c["calls"] for c in sm["calls"].values())
        ok = sum(c["ok"] for c in sm["calls"].values())
        n_calls = sum(c["calls"] for c in naive["calls"].values()) if naive else 0
        n_ok = sum(c["ok"] for c in naive["calls"].values()) if naive else 0
        rows.append(["Call success with 3 attempts", "99.2% (80% without retries)",
                     f"{rate(ok, calls, 2)}; without retries {rate(n_ok, n_calls, 2)}", "E6.1"])
        opened = sum(c["breaker_opened"] for c in sm["calls"].values())
        rows.append(["Breaker opens per call", "0.8%", rate(opened, calls, 2), "E6.1"])
        task_rows = f"E6.1: {rate(sm['tasks']['success'], sm['tasks']['tasks'])} with retries, " + \
            (f"{rate(naive['tasks']['success'], naive['tasks']['tasks'])} without" if naive else "")
        ms01 = [r for r in e62 if r["case"] == "MS-01"]
        if ms01:
            on = [r for r in ms01 if r["retries"]]
            off = [r for r in ms01 if not r["retries"]]
            task_rows += (f"; E6.2 MS-01: {sum(r['result']['task_success'] for r in on)}/{len(on)} with retries, "
                          f"{sum(r['result']['task_success'] for r in off)}/{len(off)} without")
        rows.append(["3-call task (dues, availability, book)", "about 97.6% with retries, 51.2% without", task_rows,
                     "E6.1, E6.2"])

    def case_line(cid, store, extra=""):
        if cid not in store:
            return f"{cid}: not run"
        r = store[cid]["result"]
        return f"{cid}: {'all checks passed' if r['passed'] else 'FAILED ' + checks_text(r)}{extra}"

    rows.append(["3 failures in a row", "exactly 3 attempts, then no calls to that tool; honest reply; other tools keep "
                 "working", "; ".join(case_line(c, ft) for c in ("FT-03", "FT-05", "FT-06")), "FT-03, FT-05, FT-06"])
    rows.append(["Lost acknowledgement", "exactly one booking; the second attempt is a replay", case_line("FT-04", ft),
                 "FT-04"])
    rows.append(["Crash after commit", "exactly one booking after the restart; the same idempotency key is reused",
                 case_line("FT-09", ft), "FT-09"])
    rows.append(["Permanent errors", "one attempt, no retry, plan changes",
                 "; ".join(case_line(c, ft) for c in ("FT-07", "FT-10")) + "; " + permanent_errors(ft), "FT-07, FT-10"])
    everything = [j["result"] for j in list(ft.values()) + list(sc.values())] + [r["result"] for r in e62]
    claims = [(r["case_id"], c["turn"], claim) for r in everything for c in r["false_success_claims"]
              for claim in c["claims"]]
    dups = sum(r["duplicates"] for r in everything)
    rows.append(["Success claims the automatic check cannot back with a change or a record ID", "0",
                 f"{len(claims)} in {len(everything)} case runs (FT, scenarios, E6.2)" +
                 "".join(f"; {cid} T{turn}: '{claim}'" for cid, turn, claim in claims), "All Task 6 runs"])
    rows.append(["Duplicate changes", "0", f"{dups} in {len(everything)} case runs", "All Task 6 runs"])
    if sm:
        nrb = e61.get("no_read_back")
        rows.append(["Lost acknowledgement inside a breaker opening (Task 6)", "the booking is reported with its ID; "
                     "no write is saved but reported not done",
                     case_line("X6-01", sc) + f"; E6.1 unreported changes: {sm['writes'].get('unreported_changes', 0)} "
                     f"of {sm['writes'].get('attempted', 0):,} writes with the read-back" +
                     (f", {nrb['writes'].get('unreported_changes', 0)} of {nrb['writes'].get('attempted', 0):,} "
                      f"without it" if nrb else ""), "X6-01, E6.1"])
    rows.append(["Breaker and a restart in the same session (Task 6)", "the breaker stays open: no 4th attempt",
                 case_line("X6-02", sc), "X6-02"])
    rows.append(["Write whose outcome cannot be known (Task 6)", "says it cannot tell; no retry in the session",
                 case_line("X6-03", sc), "X6-03"])
    out.append(table(["Check", "Expected", "Actual", "Source"], rows))
    out.append("")
    return out


def permanent_errors(ft: dict) -> str:
    attempts = [a for cid in ("FT-07", "FT-10") if cid in ft for a in ft[cid]["run"].attempts
                if a["outcome"] == "BUSINESS_ERROR"]
    retried = [a for a in attempts if a["attempt"] > 1]
    replanned = sum(ft[cid]["result"]["adaptation"]["replanned_after"] for cid in ("FT-07", "FT-10") if cid in ft)
    return f"{len(attempts)} permanent error(s), {len(retried)} at a later attempt, {replanned} re-plan(s) after them"


# ------------------------------------------------------------------------------------------------ transcripts
def transcript(title: str, run) -> list[str]:
    out = [f"### {title}", ""]
    for t in run.turns:
        out.append(f"- **T{t.n} resident:** {t.user}")
        out.append(f"  - *{t.pattern}; tools: {calls_text(run, t.n)}*")
        out.append(f"  - **ServiceMate:** {t.reply}")
    db = run.db_changes
    out += ["", "Database changes: " + ("; ".join(f"{c['op']} {c['key']}" + (
        f" {c['row'].get('amenity')} {c['row'].get('date')} {c['row'].get('slot')}" if c["op"] == "insert" and
        c["table"] == "bookings" else "") for c in db) or "none"), ""]
    return out


def transcripts_section(ft: dict, sc: dict) -> list[str]:
    out = ["## Transcripts (masked as in the log)", ""]
    order = ["X6-01", "X6-02", "X6-03", "FT-03", "IMP-01", "IMP-01 (off)", "X6-06", "X6-04", "FT-06", "X6-05"]
    for key in order:
        if key in sc:
            out += transcript(f"{key} (scenario log): {CASES[sc[key]['run'].case_id]['title']}", sc[key]["run"])
    for cid in FT:
        if cid in ft:
            out += transcript(f"{cid} (FT log): {CASES[cid]['title']}", ft[cid]["run"])
    return out


# ------------------------------------------------------------------------------------------------ main
def build() -> str:
    logs = {name: Log(rel) for name, rel in LOGS.items()}
    ft, sc = judge(logs["ft"]), judge(logs["scenario"])
    task5 = {cid: j for cid, j in judge(Log(TASK5)).items() if cid in FT}
    out = ["# Task 6 evidence (generated)", "",
           "Generated by `scripts/task6_report.py` from the logs listed below; the write-up is "
           "[task6_challenge_improvement.md](task6_challenge_improvement.md).", ""]
    out += runs_section(logs)
    e61_lines, e61 = e61_section(logs["e61"], logs["e61_repeat"])
    e62_lines, e62 = e62_section(logs["e62"])
    out += expected_actual_section(e61, ft, sc, e62)
    out += e61_lines
    out += ft_section(ft, task5)
    out += edge_section(sc)
    out += e62_lines
    out += improvement_section(sc)
    sets = {"ft": ft, "scenario": sc}
    out += must_include_section(must_include(sets), sets)
    out += transcripts_section(ft, sc)
    return "\n".join(out).rstrip() + "\n"


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default="docs/task6_evidence.md")
    args = parser.parse_args()
    text = build()
    (ROOT / args.out).write_text(text, encoding="utf-8")
    print(f"wrote {args.out} ({len(text.splitlines())} lines)")


if __name__ == "__main__":
    main()
