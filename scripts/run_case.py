"""Run test cases from test-data/tests/test_cases.json through ServiceMate and log every step.

    python scripts/run_case.py FAQ-01 MS-01 --log logs/task1_runs.jsonl [--profile P0_clean] [--turns 1]
        [--agent react|baseline] [--cases-file tests/task3_scenarios.json] [--continue]

Each requested case starts from the seed database and empty memory. If a case depends on another, the chain
runs first in the same runtime, each session as a new ConversationManager on its own date (everything it knows is
loaded from disk). With --continue, only the requested case runs, in the runtime an earlier run left behind: each
later session of a journey is then its own program run (a new process). Scripted faults, restarts and mid-session
fixtures from the test case are applied. The script prints the replies (personal details masked, as in the log) and
the database changes; everything else is in the JSONL log, including the memory store at the end of each case and,
for a forget probe, how often the forgotten value occurs in each store.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from servicemate.config import Settings  # noqa: E402
from servicemate.conversation_manager import ConversationManager, make_log, write_run_header  # noqa: E402
from servicemate.db import next_id  # noqa: E402
from servicemate.llm import make_llm  # noqa: E402
from servicemate.memory import MemoryStore  # noqa: E402
from servicemate.privacy import scan_stores  # noqa: E402
from servicemate.reliability import SimulatedCrash  # noqa: E402


def reset_runtime(settings: Settings) -> None:
    for name in ("society.db", "memory.db"):
        (settings.runtime_dir / name).unlink(missing_ok=True)
    shutil.rmtree(settings.runtime_dir / "state", ignore_errors=True)


def snapshot(conn) -> dict:
    rows = {}
    for table, key in (("bookings", "booking_id"), ("complaints", "complaint_id")):
        for r in conn.execute(f"SELECT * FROM {table}"):
            rows[(table, r[key])] = dict(r)
    return rows


def describe_changes(before: dict, after: dict) -> list[str]:
    lines = []
    for key, row in after.items():
        old = before.get(key)
        if old is None:
            fields = ("amenity", "date", "slot", "status") if key[0] == "bookings" else ("category", "status", "visit_by")
            lines.append(f"+ {key[1]} " + " ".join(str(row[f]) for f in fields))
        elif old != row:
            changed = {k: v for k, v in row.items() if old.get(k) != v}
            lines.append(f"~ {key[1]} {changed}")
    return lines or ["(no changes)"]


def db_changes(before: dict, after: dict) -> list[dict]:
    """The same diff as describe_changes(), as data for the log: inserted rows in full, updated rows as the changed
    columns. Resident names never appear in these tables (only IDs), so the rows can be logged as they are."""
    changes = []
    for (table, key), row in after.items():
        old = before.get((table, key))
        if old is None:
            changes.append({"op": "insert", "table": table, "key": key, "row": row})
        elif old != row:
            changes.append({"op": "update", "table": table, "key": key,
                            "set": {k: v for k, v in row.items() if old.get(k) != v}})
    return changes


def resolve_label(conn, label_specs: dict, ref: str) -> str | None:
    table, row = label_specs[ref]
    if table == "bookings":
        found = conn.execute("SELECT booking_id FROM bookings WHERE resident_id = ? AND amenity = ? AND date = ? AND "
                             "slot = ? ORDER BY booking_id DESC", (row["resident_id"], row["amenity"], row["date"],
                                                                     row["slot"])).fetchone()
    else:
        found = conn.execute("SELECT complaint_id FROM complaints WHERE resident_id = ? AND category = ? ORDER BY "
                             "complaint_id DESC", (row["resident_id"], row["category"])).fetchone()
    return found[0] if found else None


def apply_fixture(conn, op: dict, label_specs: dict, at: str) -> None:
    table = op["table"]
    with conn:
        if op["op"] == "insert" and table == "bookings":
            row = op["row"]
            fee = conn.execute("SELECT fee_inr FROM amenities WHERE amenity_id = ?", (row["amenity"],)).fetchone()[0]
            conn.execute("INSERT INTO bookings VALUES (?,?,?,?,?,?,?,?,?,NULL)",
                         (next_id(conn, "bookings", "booking_id", "BK-"), row["resident_id"], row["flat_id"],
                          row["amenity"], row["date"], row["slot"], row.get("status", "CONFIRMED"), fee,
                          op.get("at", at)))
        elif op["op"] == "update":
            key = op.get("key") or resolve_label(conn, label_specs, op["ref"])
            if key is None:
                print(f"  ! fixture ref {op.get('ref')} not found; skipped")
                return
            id_col = "booking_id" if table == "bookings" else "complaint_id"
            sets = op["set"]
            conn.execute(f"UPDATE {table} SET {', '.join(f'{k} = ?' for k in sets)} WHERE {id_col} = ?",
                         (*sets.values(), key))
        else:
            raise NotImplementedError(f"fixture {op['op']} on {table}")


def resolve_labels(conn, label_specs: dict) -> dict:
    """The record IDs behind the test case labels known so far ("rc_kitty" -> "BK-0010"), for the log."""
    return {label: resolve_label(conn, label_specs, label) for label in sorted(label_specs)}


def scan_probes(case: dict, settings: Settings, log, when: str, turn: int | None = None) -> None:
    """For each forget probe of the case: how often the forgotten value occurs in every store (counts only)."""
    for i, probe in enumerate(case.get("probes", [])):
        if probe.get("type") != "forget" or (turn is not None and probe.get("turn") != turn):
            continue
        hits = scan_stores(settings.runtime_dir, probe["search_string"], [settings.log_path])
        log.write("store_scan", component="servicemate.privacy.scan_stores", probe=i, when=when, after_turn=turn,
                  expect_hits_after=probe.get("expect_hits_after"), hits=hits, total=sum(hits.values()))


def run_case(case: dict, settings: Settings, llm, log, label_specs: dict, max_turns: int | None,
             continued: bool = False) -> None:
    start = datetime.fromisoformat(case["session"]["start"])
    plan = case.get("fault_plan")
    restart_after = (plan or {}).get("restart_after_turn")
    say = lambda text: print(log.redactor.text(text))  # noqa: E731 - the console is masked like the log

    def start_manager():
        return ConversationManager(settings, case["resident_id"], start, case_id=case["id"], fault_plan=plan, llm=llm,
                                   log=log)

    manager = start_manager()
    for op in case.get("pre_fixtures", []):
        apply_fixture(manager.conn, op, label_specs, case["session"]["start"])
    before = snapshot(manager.conn)
    log.write("case_start", component="scripts.run_case", case_id=case["id"], agent=settings.agent,
              fault_profile=settings.fault_profile, fault_plan=plan, turns=len(case["turns"]),
              labels=resolve_labels(manager.conn, label_specs), continued=continued, pid=os.getpid())
    scan_probes(case, settings, log, "case_start")
    say(f"\n=== {case['id']}: {case['title']} | resident {case['resident_id']} | {case['session']['start']}")
    turns = case["turns"][:max_turns] if max_turns else case["turns"]
    for n, turn in enumerate(turns, 1):
        say(f"[T{n}] resident> {turn['user']}")
        try:
            result = manager.handle_turn(turn["user"])
            s = result.stats
            say(f"[T{n}] servicemate> {result.reply}")
            say(f"      pattern={result.pattern} llm_calls={s['llm_calls']} tokens={s['prompt_tokens']}+"
                f"{s['completion_tokens']} cached={s['cached_tokens']} tool_calls={s['logical_tool_calls']} "
                f"attempts={s['tool_attempts']} time={s['wall_ms'] / 1000:.1f}s")
        except SimulatedCrash as crash:
            say(f"[T{n}] !! process crashed: {crash}")
            log.write("crash", component="scripts.run_case", reason=str(crash))
            restart_after = n
        scan_probes(case, settings, log, "after_turn", turn=n)
        for op in case.get("mid_fixtures", []):
            if op.get("after_turn") == n:
                ahead = snapshot(manager.conn)
                apply_fixture(manager.conn, op, label_specs, op.get("at", case["session"]["start"]))
                # What a fixture changes belongs to the starting state, not to ServiceMate's changes.
                before.update({k: v for k, v in snapshot(manager.conn).items() if ahead.get(k) != v})
                log.write("fixture", component="scripts.run_case", after_turn=n, op=op)
        if restart_after == n or turn.get("event_after") in ("RESTART", "CRASH_AND_RESTART"):
            manager.close()
            log.write("restart", component="scripts.run_case", after_turn=n)
            say(f"      -- restart after turn {n}: the conversation manager is rebuilt from the state on disk --")
            manager = start_manager()
    after = snapshot(manager.conn)
    say("  database changes: " + "; ".join(describe_changes(before, after)))
    for op in case["expected_end_state"]["db_changes"]:
        if op["op"] == "insert" and op.get("as"):
            label_specs[op["as"]] = (op["table"], op["row"])
    labels = resolve_labels(manager.conn, label_specs)
    manager.close()
    scan_probes(case, settings, log, "case_end")
    memory = MemoryStore(settings.runtime_dir / "memory.db")
    log.write("case_end", component="scripts.run_case", case_id=case["id"], agent=settings.agent,
              turns_run=len(turns), db_changes=db_changes(before, after), labels=labels, memory=memory.snapshot())
    memory.conn.close()


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Run ServiceMate test cases")
    parser.add_argument("cases", nargs="+", help="case IDs, e.g. FAQ-01 MS-01")
    parser.add_argument("--log", default=None, help="JSONL log file")
    parser.add_argument("--profile", default=None, help="fault profile (P0_clean, P1_random)")
    parser.add_argument("--turns", type=int, default=None, help="run only the first N turns of each case")
    parser.add_argument("--note", default="", help="note stored in the run header")
    parser.add_argument("--agent", choices=("react", "baseline"), default=None,
                        help="planner for tool tasks: the ReAct loop (default) or the plan-once baseline")
    parser.add_argument("--cases-file", default=None,
                        help="extra cases in the test_cases.json format (e.g. tests/task3_scenarios.json)")
    parser.add_argument("--continue", dest="continue_", action="store_true",
                        help="run only the requested case, in the runtime an earlier run left (its dependency must "
                             "have run there): each session of a journey is then a fresh program run")
    args = parser.parse_args()

    settings = Settings.from_env(fault_profile=args.profile, agent=args.agent,
                                 log_path=Path(args.log).resolve() if args.log else None)
    cases = {c["id"]: c for c in json.loads((settings.tests_dir / "test_cases.json").read_text(encoding="utf-8"))["cases"]}
    if args.cases_file:
        cases.update({c["id"]: c for c in json.loads(Path(args.cases_file).read_text(encoding="utf-8"))["cases"]})
    if args.continue_ and not (settings.runtime_dir / "society.db").exists():
        sys.exit(f"--continue needs the runtime of an earlier run in {settings.runtime_dir}")
    llm = make_llm(settings)
    log = make_log(settings)
    write_run_header(log, settings, llm, note=args.note or f"run_case {' '.join(args.cases)}")
    print(f"run {log.run_id} -> {settings.log_path}")
    for case_id in args.cases:
        chain, current = [], cases[case_id]
        while current:
            chain.insert(0, current)
            current = cases.get(current["depends_on"]) if current["depends_on"] else None
        label_specs: dict = {}
        if args.continue_:
            # The earlier sessions ran in earlier processes; only their labels are needed (from the test cases).
            for case in chain[:-1]:
                for op in case["expected_end_state"]["db_changes"]:
                    if op["op"] == "insert" and op.get("as"):
                        label_specs[op["as"]] = (op["table"], op["row"])
            run_case(chain[-1], settings, llm, log, label_specs, args.turns, continued=True)
            continue
        reset_runtime(settings)
        for case in chain:
            run_case(case, settings, llm, log, label_specs, args.turns if case["id"] == case_id else None)


if __name__ == "__main__":
    main()
