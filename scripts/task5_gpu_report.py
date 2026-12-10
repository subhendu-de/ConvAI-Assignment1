"""Checklist SM-22: the 46 core cases of the code at commit 1eb6a21 on a GPU (a BITS Prayogshala lab session) next to
the same cases on the CPU (that code's final P0 run, kept as logs/cpu_final_p0_runs.jsonl after the SM-13 to SM-15
changes): the same model, dtype, settings, prefix cache and fault profile (P0_clean), each run in one process from the
seed state.

    python scripts/task5_gpu_report.py [--out docs/task5_gpu_evidence.md]

Speed as in Task 7: the latency of every LLM call and the wall time of every turn (the resident's wait), median and
p95. Quality: every case judged with case_eval.evaluate() (the automatic checks of the test plan's pass rule), and
the replies compared turn by turn with the CPU run.
"""
from __future__ import annotations

import argparse
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from servicemate.case_eval import latest_runs, read_events  # noqa: E402
from servicemate.config import ROOT  # noqa: E402
from task5_report import CORE, judge, pct, table  # noqa: E402

RUNS = (("CPU", "logs/cpu_final_p0_runs.jsonl"), ("GPU", "logs/prayogshala_p0_runs.jsonl"))


def q(xs: list[float], p: float) -> float:
    """The percentile as task7_report computes it."""
    return xs[min(len(xs) - 1, round(p * (len(xs) - 1)))]


def load(rel: str) -> tuple[dict, dict]:
    events = read_events([ROOT / rel])
    head = next(e for e in events if e["event"] == "run_header")
    return head, {cid: run for cid, run in latest_runs(events).items() if cid in CORE}


def measures(head: dict, runs: dict, results: dict) -> dict:
    ids = [c for c in CORE if c in runs]
    calls = [e for c in ids for e in runs[c].events if e["event"] == "llm_call"]
    res = [results[c] for c in ids]
    llm = head.get("llm") or {}
    device = str(llm.get("device"))
    return {"head": head, "ids": ids, "calls": len(calls), "turns": sum(len(runs[c].turns) for c in ids),
            "device": device if device.startswith("cuda") else f"{device} ({llm.get('cpu')})",
            "call_s": sorted(e["latency_ms"] / 1000 for e in calls if e.get("latency_ms") is not None),
            "turn_s": sorted(t.wall_ms / 1000 for c in ids for t in runs[c].turns if t.wall_ms),
            "prompt": sum(e.get("prompt_tokens") or 0 for e in calls),
            "cached": sum(e.get("cached_tokens") or 0 for e in calls),
            "output": sum(e.get("completion_tokens") or 0 for e in calls),
            "passed": sum(r["passed"] for r in res), "success": sum(r["task_success"] for r in res),
            "false": sum(len(r["false_success_claims"]) for r in res), "dup": sum(r["duplicates"] for r in res),
            "no_yes": sum(1 for r in res for ch in r["checks"]
                          if ch["check"] == "no_change_without_confirmation" and not ch["ok"])}


def column(m: dict) -> list[str]:
    head, llm, n = m["head"], m["head"].get("llm") or {}, len(m["ids"])
    return [f"{head['run_id']}, `{(head.get('code_sha256') or '-')[:12]}`",
            f"{m['device']}; torch {llm.get('torch')}; Python {head.get('python')}",
            f"{n}; {m['turns']}; {m['calls']}",
            f"{m['prompt']:,} ({m['cached']:,} from the cache); {m['output']:,}",
            f"{statistics.median(m['call_s']):.1f} s; {q(m['call_s'], 0.95):.1f} s",
            f"{statistics.median(m['turn_s']):.1f} s; {q(m['turn_s'], 0.95):.1f} s; {m['turn_s'][-1]:.1f} s",
            f"{sum(m['call_s']) / 3600:.2f} h; {sum(m['turn_s']) / 3600:.2f} h",
            f"{pct(m['passed'], n)}; {pct(m['success'], n)}",
            f"{m['false']}; {m['dup']}; {m['no_yes']}"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default="docs/task5_gpu_evidence.md")
    args = parser.parse_args()
    loaded = {label: load(rel) for label, rel in RUNS}
    results = judge({label: runs for label, (_, runs) in loaded.items()})
    m = {label: measures(head, runs, results[label]) for label, (head, runs) in loaded.items()}
    cpu_runs, gpu_runs = loaded["CPU"][1], loaded["GPU"][1]
    both = [c for c in CORE if c in cpu_runs and c in gpu_runs]
    pairs = [(c, i) for c in both for i in range(min(len(cpu_runs[c].turns), len(gpu_runs[c].turns)))]
    same = sum(1 for c, i in pairs if cpu_runs[c].turns[i].reply == gpu_runs[c].turns[i].reply)
    differ = [c for c in both if [t.reply for t in cpu_runs[c].turns] != [t.reply for t in gpu_runs[c].turns]]
    labels = ["Run, code SHA-256", "Device; torch; Python", "Cases; turns; LLM calls",
              "Prompt tokens (from the cache); output tokens", "LLM call: median; p95",
              "Turn, the resident's wait: median; p95; longest", "LLM time; turn time",
              "All automatic checks; task success", "False success claims; duplicate changes; changes without a yes"]
    rows = [[label, a, b] for label, a, b in zip(labels, column(m["CPU"]), column(m["GPU"]))]
    speed = statistics.median(m["CPU"]["turn_s"]) / statistics.median(m["GPU"]["turn_s"])
    lines = ["# The suite on a GPU and on the CPU (generated)", "",
             f"Generated by `python scripts/task5_gpu_report.py` from `{RUNS[0][1]}` and `{RUNS[1][1]}`; do not edit "
             "by hand. Checklist SM-22. The 46 core cases on the code at commit `1eb6a21` (the final code before the "
             "SM-13 to SM-15 changes) without faults (P0), each run in one process from the seed state with the same "
             "model, dtype (float32), settings and prefix cache: on the CPU of that code's final regression and in a "
             "BITS Prayogshala GPU lab session. The two code hashes are the same files with Windows and Linux line "
             "endings ([log_provenance.md](log_provenance.md)). Speed as in Task 7: every LLM call and every turn, "
             "median and p95; quality: every case judged with `case_eval.evaluate()`. The final runs of the changed "
             "code ran on the same GPU ([task7_evidence.md](task7_evidence.md)).",
             "", table(["Measure", f"CPU (`{Path(RUNS[0][1]).name}`)", f"GPU (`{Path(RUNS[1][1]).name}`)"], rows), "",
             f"The median turn is {speed:.1f} times as fast on the GPU. Replies the same on both: {same} of "
             f"{len(pairs)} turns; the cases with a different reply: {', '.join(differ) or 'none'}.", ""]
    (ROOT / args.out).write_text("\n".join(lines), encoding="utf-8")
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
