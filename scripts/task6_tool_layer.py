"""Task 6, experiment E6.1 (test plan section 8.1): the reliability layer on its own, without the LLM.

    python scripts/task6_tool_layer.py --log logs/task6_e61_tool_layer.jsonl [--tasks 10000] [--seeds 121 122 123]

Each task is the three-call chain of MS-01 (check_dues -> check_availability -> book_amenity, the clubhouse on Sat 5 Dec
AFTERNOON for R005 on 1 Dec 10:00) run as one session: a fresh circuit breaker, profile P1_random (20% of attempts
fail; 40% timeouts, 40% server errors, 20% lost acknowledgements on writes). Like the agent, a task stops when a check
it needs fails ("fail closed"). The faults come from FaultInjector, hashed from (seed, task, tool, call, attempt) as in
every run, so every policy meets exactly the same faults:

  servicemate   3 attempts, waits of 0.3 s and 0.6 s (+ up to 0.1 s jitter), the same idempotency key on every
                attempt, and the read-back of an unacknowledged write: the final system (ToolExecutor)
  no_read_back  the same without the read-back: the system up to Task 5 (ToolExecutor)
  no_retries    1 attempt per call, read-back on: the "retries off" arm of E6.2 (ToolExecutor)
  naive         1 attempt per call, no read-back: a client without the reliability layer (ToolExecutor)
  new_key       3 attempts like servicemate but a new idempotency key on every attempt and no read-back: the ablation
                of the key. ToolExecutor always reuses the key, so this loop is written here (it is not ServiceMate code)

The back-end tools are the real ones (servicemate/tools.py) on an in-memory copy of the seed database. After each task
the bookings it left are counted against what the caller was told, then removed, so every task starts from the seed
state. Waiting is recorded, not slept: the simulated timeouts (0.2 s each) and the waits before retries.

The log gets a run header and, per policy and seed, one e61_summary event with every count the report uses; tasks
whose write ended in an unreported, misreported, unknown or duplicate result are listed by number with their faults,
so each can be replayed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import sqlite3
import sys
import tempfile
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from servicemate.config import Settings  # noqa: E402
from servicemate.conversation_manager import load_json, make_log, write_run_header  # noqa: E402
from servicemate.dates import FrozenClock  # noqa: E402
from servicemate.db import create_database  # noqa: E402
from servicemate.evaluation import percentile  # noqa: E402
from servicemate.reliability import SIMULATED_TIMEOUT_S, CircuitBreaker, FaultInjector, ToolExecutor  # noqa: E402
from servicemate.tools import ToolContext, ToolError, ToolRegistry  # noqa: E402

POLICIES = {
    "servicemate": {"attempts": 3, "read_back": True, "key": "same"},
    "no_read_back": {"attempts": 3, "read_back": False, "key": "same"},
    "no_retries": {"attempts": 1, "read_back": True, "key": "same"},
    "naive": {"attempts": 1, "read_back": False, "key": "same"},
    "new_key": {"attempts": 3, "read_back": False, "key": "new"},
}
RESIDENT, FLAT, NOW = "R005", "A-304", "2026-12-01T10:00"
SLOT = {"amenity": "CLUBHOUSE", "date": "2026-12-05", "slot": "AFTERNOON"}
CHAIN = [("check_dues", {}), ("check_availability", dict(SLOT)), ("book_amenity", dict(SLOT))]
PROFILE = "P1_random"


class Tally:
    """Stands in for the event log inside the experiment: counts tool attempts and read-backs instead of writing
    hundreds of thousands of lines (the summary events carry the counts)."""

    def __init__(self):
        self.attempts: Counter = Counter()
        self.faults: Counter = Counter()
        self.read_backs: Counter = Counter()
        self.trace: list[str] = []

    def write(self, event, **fields):
        if event == "tool_attempt":
            self.attempts[fields["tool"]] += 1
            self.faults[fields["injected_fault"] or "none"] += 1
            self.trace.append(f"{fields['tool']}:{fields['outcome']}:{fields['injected_fault'] or '-'}")
        elif event == "read_back":
            self.read_backs[fields["verdict"]] += 1
        return {}


def memory_db(settings: Settings, rules: dict) -> sqlite3.Connection:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "society.db"
        create_database(path, settings.data_dir / "seed_db.json", rules)
        disk = sqlite3.connect(path)
        conn = sqlite3.connect(":memory:")
        disk.backup(conn)
        disk.close()
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def new_key_call(registry, ctx, injector, breaker, tally, sleeps, policy, jitter_rng, tool, args, task_key):
    """The ablation: ToolExecutor.call()'s retry loop, but each attempt carries a new idempotency key."""
    spec = registry.get(tool)
    clean = registry.validate_args(tool, args)
    if breaker.is_open(tool):
        return {"status": "UNAVAILABLE", "error": "CIRCUIT_OPEN", "saved": None}
    retry = policy["retry"]
    for attempt in range(1, retry["max_attempts_per_call"] + 1):
        fault = injector.decide(tool, spec.kind, 1, attempt)
        try:
            if fault in ("TIMEOUT", "SERVER_ERROR"):
                if fault == "TIMEOUT":
                    sleeps.append(SIMULATED_TIMEOUT_S)
            else:
                key = f"{task_key}/attempt{attempt}" if spec.kind == "change" else None
                payload = registry.invoke(tool, ctx, clean, key)
                if fault != "LOST_ACK":
                    breaker.record_response(tool)
                    tally.write("tool_attempt", tool=tool, outcome="OK", injected_fault=fault)
                    return {"status": "OK", "data": payload, "saved": None}
        except ToolError as e:
            breaker.record_response(tool)
            tally.write("tool_attempt", tool=tool, outcome="BUSINESS_ERROR", injected_fault=fault)
            return {"status": "BUSINESS_ERROR", "error": e.code, "saved": None}
        breaker.record_transient_failure(tool)
        tally.write("tool_attempt", tool=tool, outcome="TRANSIENT_FAILURE", injected_fault=fault)
        if attempt == retry["max_attempts_per_call"] or breaker.is_open(tool):
            return {"status": "UNAVAILABLE", "error": fault, "saved": None}
        sleeps.append(round(retry["backoff_seconds"][attempt - 1] + jitter_rng.uniform(0, retry["jitter_seconds"]), 3))
    raise AssertionError("unreachable")


def run_policy(name: str, seed: int, tasks: int, settings: Settings, profiles: dict, rules: dict) -> dict:
    policy = {**POLICIES[name], "retry": {**profiles["retry_policy"],
                                          "max_attempts_per_call": POLICIES[name]["attempts"]}}
    conn = memory_db(settings, rules)
    seed_bookings = {r[0] for r in conn.execute("SELECT booking_id FROM bookings")}
    registry = ToolRegistry(rules)
    ctx = ToolContext(conn, RESIDENT, FLAT, FrozenClock(datetime.fromisoformat(NOW)), rules, [])
    tally = Tally()
    calls = {tool: Counter() for tool, _ in CHAIN}
    tasks_out, writes = Counter(), Counter()
    per_call_wait, per_task_wait, faulted_call_wait = [], [], []
    listed: list[dict] = []
    fingerprint = hashlib.sha256()
    for task in range(1, tasks + 1):
        case_id = f"E6.1-{task}"
        injector = FaultInjector(profiles, PROFILE, seed, case_id)
        breaker = CircuitBreaker(profiles["circuit_breaker"]["open_after_consecutive_transient_failures"])
        sleeps: list[float] = []
        jitter_rng = random.Random(seed * 1_000_003 + task)
        executor = ToolExecutor(registry, ctx, injector, breaker, tally, policy["retry"], {}, sleep=sleeps.append,
                                seed=seed * 1_000_003 + task, read_back=policy["read_back"])
        task_key = f"E6.1/{seed}/{name}/{task}"
        first_trace = len(tally.trace)
        stopped, write = None, None
        for tool, args in CHAIN:
            before_sleeps = len(sleeps)
            if policy["key"] == "new":
                outcome = new_key_call(registry, ctx, injector, breaker, tally, sleeps, policy, jitter_rng, tool,
                                       args, task_key)
                status, saved, error = outcome["status"], outcome["saved"], outcome.get("error")
                data = outcome.get("data") or {}
            else:
                o = executor.call(tool, args, idempotency_key=task_key if tool == "book_amenity" else None,
                                  caller="scripts.task6_tool_layer")
                status, saved, error, data = o.status, o.saved, o.error_code, o.data or {}
            waited = sum(sleeps[before_sleeps:])
            per_call_wait.append(waited)
            c = calls[tool]
            c["calls"] += 1
            c[status.lower()] += 1
            if breaker.is_open(tool):
                c["breaker_opened"] += 1
            if waited > 0:
                faulted_call_wait.append(waited)
            if tool == "book_amenity":
                write = {"status": status, "saved": saved, "error": error, "replayed": bool(data.get("replayed")),
                         "read_back": data.get("acknowledged") is False}
            if status != "OK":
                stopped = tool
                break
        per_task_wait.append(sum(sleeps))
        booked = conn.execute("SELECT COUNT(*) FROM bookings WHERE resident_id = ? AND amenity = ? AND date = ? AND "
                              "slot = ? AND status <> 'CANCELLED'", (RESIDENT, SLOT["amenity"], SLOT["date"],
                                                                     SLOT["slot"])).fetchone()[0]
        with conn:
            conn.execute(f"DELETE FROM bookings WHERE booking_id NOT IN ({','.join('?' * len(seed_bookings))})",
                         sorted(seed_bookings))
            conn.execute("DELETE FROM idempotency")
        tasks_out["tasks"] += 1
        tasks_out["success" if stopped is None else f"stopped_at_{stopped}"] += 1
        kind = None
        if write is not None:
            writes["attempted"] += 1
            writes["booked_rows"] += booked
            if booked > 1:
                writes["duplicates"] += booked - 1
            if write["status"] == "OK":
                writes["reported_done"] += 1
                writes["done_replayed" if write["replayed"] else "done_read_back" if write["read_back"] else
                       "done_first_reply"] += 1
                kind = None if booked == 1 else "reported_done_but_rows_%d" % booked
            elif write["saved"] == "UNKNOWN":
                writes["reported_unknown"] += 1
                writes["unknown_booked" if booked else "unknown_not_booked"] += 1
                kind = "unknown"
            elif write["status"] == "UNAVAILABLE":
                writes["reported_not_done"] += 1
                if booked:
                    writes["unreported_changes"] += 1
                    kind = "unreported_change"
            else:
                writes["reported_refused"] += 1
                if booked:
                    writes["misreported_refusals"] += 1
                    kind = f"misreported_refusal_{write['error']}"
            if booked > 1:
                kind = "duplicate"
        fingerprint.update(f"{task}|{stopped}|{json.dumps(write, sort_keys=True)}|{booked};".encode())
        if kind and len(listed) < 400:
            listed.append({"task": task, "kind": kind, "attempts": tally.trace[first_trace:], "booked": booked})
    conn.close()

    def dist(values):
        return {"n": len(values), "mean": round(sum(values) / len(values), 4) if values else None,
                "p50": percentile(values, 0.5), "p95": percentile(values, 0.95), "max": max(values, default=None),
                "total": round(sum(values), 3)}

    return {"policy": name, "seed": seed, "tasks": tasks, "attempts_per_call": policy["attempts"],
            "read_back": policy["read_back"], "idempotency_key": policy["key"],
            "attempts": dict(tally.attempts), "injected_faults": dict(tally.faults),
            "read_back_verdicts": dict(tally.read_backs),
            "calls": {tool: dict(c) for tool, c in calls.items()}, "task_outcomes": dict(tasks_out),
            "writes": dict(writes),
            "waiting_s": {"per_call": dist(per_call_wait), "per_call_with_wait": dist(faulted_call_wait),
                          "per_task": dist(per_task_wait)},
            "listed_tasks": listed, "fingerprint": fingerprint.hexdigest()}


class NoLLM:
    def describe(self) -> dict:
        return {"backend": "none", "note": "E6.1 calls the reliability layer and the tools directly; no LLM"}


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--log", default="logs/task6_e61_tool_layer.jsonl")
    parser.add_argument("--tasks", type=int, default=10_000)
    parser.add_argument("--seeds", type=int, nargs="+", default=[121, 122, 123])
    parser.add_argument("--policies", nargs="+", default=list(POLICIES), choices=list(POLICIES))
    args = parser.parse_args()
    settings = Settings.from_env(log_path=Path(args.log).resolve(), fault_profile=PROFILE)
    profiles = load_json(settings.tests_dir / "fault_profiles.json")
    rules = load_json(settings.data_dir / "business_rules.json")
    log = make_log(settings)
    write_run_header(log, settings, NoLLM(), note=f"Task 6 E6.1: tool layer without the LLM, {args.tasks} tasks "
                                                  f"(check_dues -> check_availability -> book_amenity) per policy "
                                                  f"and seed, profile {PROFILE}")
    log.write("e61_setup", component="scripts.task6_tool_layer", resident_id=RESIDENT, chain=CHAIN, now=NOW,
              policies=POLICIES, seeds=args.seeds, tasks=args.tasks, profile=profiles["profiles"][PROFILE],
              retry_policy=profiles["retry_policy"], circuit_breaker=profiles["circuit_breaker"],
              expected=profiles["experiments"]["E6.1_tool_layer_monte_carlo"]["expected"])
    print(f"run {log.run_id} -> {settings.log_path}")
    for seed in args.seeds:
        for name in args.policies:
            started = time.perf_counter()
            summary = run_policy(name, seed, args.tasks, settings, profiles, rules)
            log.write("e61_summary", component="scripts.task6_tool_layer.run_policy",
                      elapsed_s=round(time.perf_counter() - started, 1), **summary)
            t, w = summary["task_outcomes"], summary["writes"]
            print(f"seed {seed} {name:12} tasks ok {t.get('success', 0):5}/{t['tasks']}  writes {w.get('attempted', 0)}"
                  f"  unreported {w.get('unreported_changes', 0)}  misreported {w.get('misreported_refusals', 0)}"
                  f"  unknown {w.get('reported_unknown', 0)}  duplicates {w.get('duplicates', 0)}"
                  f"  ({time.perf_counter() - started:.1f} s)", flush=True)


if __name__ == "__main__":
    main()
