"""Task 5: run the core test suite (or some of its cases) in one process and log every step, resuming a stopped run.

    SM_LLM_DTYPE=float32 SM_LLM_PREFIX_CACHE=0 python scripts/task5_suite.py --log logs/task5_qwen4b_runs.jsonl
    python scripts/task5_suite.py --cases FAQ-01 MS-01 OOS-01 --log logs/task5_repeat_qwen4b_cache_1.jsonl
    python scripts/task5_suite.py --profile P1_random --log logs/task5_p1_runs.jsonl

* The suite is the 46 core cases of test-data/tests/test_cases.json (the optional IMP-01 is left out), in file order.
  A case starts from the seed database and empty memory, as in run_case.py. The returning-resident journey is one
  chain, run where its first session is: RC-S1, RC-S2, RC-S3, RC-S4 and PRIV-02, each session a new
  ConversationManager on its own date that knows only what it loads from disk (run_case.py without --continue).
* One process runs every case with one model instance, so every configuration meets the same cases in the same order
  and a prefix cache stays warm from case to case, as in a long-running server.
* A case already complete in the log (it has a case_end) is skipped, so the same command resumes a stopped run;
  a chain that did not finish is run again from its first session. --fresh runs the cases again anyway (repeated
  measurements: each repeat is its own process and run_id in the same log).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from run_case import reset_runtime, run_case  # noqa: E402

from servicemate.config import Settings  # noqa: E402
from servicemate.conversation_manager import make_log, write_run_header  # noqa: E402
from servicemate.llm import make_llm  # noqa: E402


def units(cases: list[dict]) -> list[list[dict]]:
    """The core cases as run units in file order: a single case, or a chain of sessions that depend on each other."""
    core = [c for c in cases if not c.get("optional")]
    by_id = {c["id"]: c for c in core}
    after = {c["depends_on"]: c for c in core if c["depends_on"]}
    out = []
    for case in core:
        if case["depends_on"] in by_id:
            continue
        chain = [case]
        while chain[-1]["id"] in after:
            chain.append(after[chain[-1]["id"]])
        out.append(chain)
    return out


def finished(path: Path) -> set[str]:
    if not path.exists():
        return set()
    with path.open(encoding="utf-8") as f:
        return {e["case_id"] for e in map(json.loads, filter(str.strip, f)) if e["event"] == "case_end"}


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Task 5: run the core suite in one process")
    parser.add_argument("--log", required=True, help="JSONL log file (one per configuration)")
    parser.add_argument("--cases", nargs="*", default=None,
                        help="only these case IDs (a chain runs whole if any of its sessions is asked for)")
    parser.add_argument("--profile", default=None, help="fault profile (default P0_clean)")
    parser.add_argument("--fresh", action="store_true", help="run the cases even if the log already has them")
    parser.add_argument("--note", default="", help="note stored in the run header")
    args = parser.parse_args()

    settings = Settings.from_env(fault_profile=args.profile, log_path=Path(args.log).resolve())
    test_cases = json.loads((settings.tests_dir / "test_cases.json").read_text(encoding="utf-8"))
    todo = units(test_cases["cases"])
    if args.cases:
        todo = [chain for chain in todo if any(c["id"] in args.cases for c in chain)]
    done = set() if args.fresh else finished(settings.log_path)
    todo = [chain for chain in todo if chain[-1]["id"] not in done]
    print(f"{sum(len(c) for c in todo)} case(s) to run, {len(done)} already in {settings.log_path}", flush=True)
    if not todo:
        return
    llm = make_llm(settings)
    log = make_log(settings)
    write_run_header(log, settings, llm, note=args.note or "task5_suite " + " ".join(c[0]["id"] for c in todo))
    print(f"run {log.run_id} -> {settings.log_path}", flush=True)
    for chain in todo:
        reset_runtime(settings)
        label_specs: dict = {}
        for case in chain:
            run_case(case, settings, llm, log, label_specs, None)


if __name__ == "__main__":
    main()
