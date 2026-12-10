"""Checklist SM-23: the prefix cache under three workloads - a cold start, a warm session and two residents whose
turns interleave - and whether it changes any output or lets one resident's context reach another.

    python scripts/task5_cache_workload.py --order sequential --cache on --log logs/task5_cache_workload.jsonl
    python scripts/task5_cache_workload.py --order interleaved --cache on --log logs/task5_cache_workload.jsonl
    python scripts/task5_cache_workload.py --order sequential --cache off --log logs/task5_cache_workload.jsonl
    python scripts/task5_cache_workload.py --order interleaved --cache off --log logs/task5_cache_workload.jsonl
    python scripts/task5_cache_workload.py --report        # docs/task5_cache_workload.md from the log

Each run is its own process, so its first LLM call meets an empty cache (the cold start). Two residents of the test
data talk to one model instance in one process, as two users of one server would: resident A (R005) books the
clubhouse (MS-01, two turns), resident B (R006) asks about a complaint and then tries to cancel another flat's
booking (MA-04 and BR-04, one turn each). 'sequential' runs A's turns, then B's (each session stays warm);
'interleaved' alternates A and B, so every call follows a call for the other resident. The same turns run with the
prefix cache on and off. If the cache let one resident's context into another's prompt, or changed what the model
computes, a reply or an LLM output would differ between the runs; the report compares them all.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from run_case import reset_runtime  # noqa: E402

from servicemate.config import ROOT, Settings  # noqa: E402
from servicemate.conversation_manager import ConversationManager, make_log, write_run_header  # noqa: E402
from servicemate.llm import make_llm  # noqa: E402

CASES = json.loads((ROOT / "test-data" / "tests" / "test_cases.json").read_text(encoding="utf-8"))["cases"]
BY_ID = {c["id"]: c for c in CASES}
RESIDENTS = {"A": ("R005", ["MS-01"]), "B": ("R006", ["MA-04", "BR-04"])}
TURNS = {who: [t["user"] for cid in cids for t in BY_ID[cid]["turns"]] for who, (_, cids) in RESIDENTS.items()}
ORDERS = {"sequential": ["A", "A", "B", "B"], "interleaved": ["A", "B", "A", "B"]}
START = datetime(2026, 12, 1, 10, 0)


def run(order: str, cache: str, log_path: str) -> None:
    settings = Settings.from_env(log_path=(ROOT / log_path).resolve(), llm_prefix_cache=cache == "on",
                                 runtime_dir=ROOT / "runtime" / f"cache_workload_{order}_{cache}")
    reset_runtime(settings)
    llm = make_llm(settings)
    first = make_log(settings)
    write_run_header(first, settings, llm, note=f"SM-23 cache workload: {order}, prefix cache {cache}")
    managers = {}
    for who, (resident, _) in RESIDENTS.items():
        log = first if who == "A" else make_log(settings, run_id=first.run_id)
        managers[who] = ConversationManager(settings, resident, START, case_id=f"CW-{who}", llm=llm, log=log)
    seen = defaultdict(int)
    for who in ORDERS[order]:
        text = TURNS[who][seen[who]]
        seen[who] += 1
        started = time.perf_counter()
        result = managers[who].handle_turn(text)
        seconds = round(time.perf_counter() - started, 1)
        managers[who].log.write("workload_turn", component="scripts.task5_cache_workload", who=who, order=order,
                                cache=cache, n=seen[who], text=text, reply=result.reply, seconds=seconds)
        print(f"[{who}{seen[who]}] {seconds:6.1f}s {result.reply[:120]}", flush=True)
    for manager in managers.values():
        manager.close()


def report(log_path: str, out: str) -> None:
    runs: dict[str, dict] = {}
    with (ROOT / log_path).open(encoding="utf-8") as f:
        for e in map(json.loads, f):
            if e["event"] == "run_header":
                order, cache = e["note"].split(": ", 1)[1].split(", prefix cache ")
                runs[e["run_id"]] = {"order": order, "cache": cache, "calls": [], "turns": []}
            elif e["run_id"] in runs and e["event"] == "llm_call":
                runs[e["run_id"]]["calls"].append(e)
            elif e["run_id"] in runs and e["event"] == "workload_turn":
                runs[e["run_id"]]["turns"].append(e)
    latest = {}
    for run_id, r in runs.items():
        if len(r["turns"]) == 4:
            latest[(r["order"], r["cache"])] = r
    rows = []
    for (order, cache), r in sorted(latest.items(), key=lambda x: (x[0][1] == "off", x[0][0])):
        calls = r["calls"]
        prompt = sum(c["prompt_tokens"] for c in calls)
        cached = sum(c.get("cached_tokens") or 0 for c in calls)
        lat = [c["latency_ms"] / 1000 for c in calls]
        rows.append([order, cache, len(calls), f"{prompt:,}", f"{cached:,} ({cached / prompt:.0%})",
                     f"{lat[0]:.1f}", f"{statistics.median(lat[1:]):.1f}", f"{sum(lat):.0f}",
                     f"{sum(t['seconds'] for t in r['turns']):.0f}"])
    reference = latest.get(("sequential", "off"))
    same = []
    if reference:
        def by_resident(r):
            return {w: [t["reply"] for t in r["turns"] if t["who"] == w] for w in RESIDENTS}

        def outputs(r):
            return {w: [c["output"] for c in r["calls"] if c.get("case_id") == f"CW-{w}"] for w in RESIDENTS}
        for key, r in sorted(latest.items()):
            replies = by_resident(r) == by_resident(reference)
            llm_out = outputs(r) == outputs(reference)
            same.append([f"{key[0]}, cache {key[1]}", "yes" if replies else "**no**", "yes" if llm_out else "**no**",
                         sum(len(v) for v in outputs(r).values())])
    lines = ["# Prefix cache under three workloads (generated)", "",
             f"Generated by `python scripts/task5_cache_workload.py --report` from `{log_path}`; do not edit by hand. "
             "Checklist SM-23. Each row is one process: its first LLM call meets an empty cache (cold start). "
             "Resident A (R005) books the clubhouse (MS-01, two turns); resident B (R006) asks about a complaint "
             "and then to cancel another flat's booking (MA-04, BR-04). 'Sequential': A's turns, then B's, so each "
             "session stays warm. 'Interleaved': A, B, A, B, so every call follows the other resident's call. "
             "Cached tokens: prompt tokens whose key/value states came from the cache.", "",
             "| Order | Prefix cache | LLM calls | Prompt tokens | Cached tokens | First call (cold), s | "
             "Later calls, median s | LLM time, s | Turn time, s |", "|---|---|---|---|---|---|---|---|---|"]
    lines += ["| " + " | ".join(map(str, row)) + " |" for row in rows]
    lines += ["", "**Same outputs?** Each run against the sequential run without the cache: the replies of each "
              "resident, and every LLM output of each resident in order.", "",
              "| Run | Replies identical | LLM outputs identical | LLM outputs compared |", "|---|---|---|---|"]
    lines += ["| " + " | ".join(map(str, row)) + " |" for row in same]
    (ROOT / out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--order", choices=list(ORDERS), default="sequential")
    parser.add_argument("--cache", choices=("on", "off"), default="on")
    parser.add_argument("--log", default="logs/task5_cache_workload.jsonl")
    parser.add_argument("--report", action="store_true")
    parser.add_argument("--out", default="docs/task5_cache_workload.md")
    args = parser.parse_args()
    if args.report:
        report(args.log, args.out)
    else:
        run(args.order, args.cache, args.log)


if __name__ == "__main__":
    main()
