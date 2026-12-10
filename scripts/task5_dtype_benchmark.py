"""Task 5: which number format to run the model in on this machine. Replays logged calls in each dtype and logs them.

    python scripts/task5_dtype_benchmark.py --log logs/task5_dtype_benchmark.jsonl [--dtypes bfloat16 float32]

The weights of Qwen3-4B-Instruct-2507 are stored in bfloat16. On a CPU without bfloat16 instructions (the
i9-11900K of the Task 5 runs) bfloat16 arithmetic is emulated, so it can be slower than float32, which holds the same
weights exactly. The script takes the first call of each step (understand, plan, respond) of a source log, runs the
same prompts with the same settings in each dtype (a fresh model per dtype, no prefix cache) and logs every call as an
llm_call event with its dtype and whether its output equals the output in the source log.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from servicemate.config import ROOT, Settings  # noqa: E402
from servicemate.conversation_manager import make_log, write_run_header  # noqa: E402
from servicemate.llm import HFLocalLLM  # noqa: E402

MAX_TOKENS = {"understand": "max_tokens_nlu", "plan": "max_tokens_plan", "respond": "max_tokens_respond"}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--log", default="logs/task5_dtype_benchmark.jsonl")
    parser.add_argument("--source", default="logs/task4_privacy_runs.jsonl", help="log to take the calls from")
    parser.add_argument("--dtypes", nargs="+", default=["bfloat16", "float32"])
    args = parser.parse_args()
    with open(ROOT / args.source, encoding="utf-8") as f:
        source = [e for e in map(json.loads, f) if e["event"] == "llm_call" and e.get("prompt")]
    picked = {}
    for e in source:
        picked.setdefault(e["stage"], e)
    for dtype in args.dtypes:
        settings = Settings.from_env(log_path=Path(args.log).resolve(), llm_prefix_cache=False, llm_dtype=dtype)
        llm = HFLocalLLM(settings.llm_model, settings.llm_revision or None, dtype, settings.llm_threads,
                         settings.llm_seed, prefix_cache=False, thinking=settings.llm_thinking)
        log = make_log(settings)
        write_run_header(log, settings, llm, note=f"Task 5: dtype benchmark, {dtype}")
        for stage, e in picked.items():
            result = llm.chat(e["prompt"], temperature=0.0, max_tokens=getattr(settings, MAX_TOKENS[stage]),
                              json_only=stage != "respond")
            same = result.text.strip() == e["output"].strip()
            log.write("llm_call", stage=stage, component="scripts.task5_dtype_benchmark", dtype=dtype,
                      source_log=Path(args.source).name, source_run=e["run_id"], source_seq=e["seq"],
                      model=result.model, prompt_tokens=result.prompt_tokens, cached_tokens=result.cached_tokens,
                      completion_tokens=result.completion_tokens, latency_ms=result.latency_ms,
                      finish_reason=result.finish_reason, same_output_as_source=same, output=result.text)
            print(f"{dtype:9} {stage:10} prompt={result.prompt_tokens} out={result.completion_tokens} "
                  f"{result.latency_ms / 1000:6.1f} s  same output as the source log: {same}", flush=True)
        del llm


if __name__ == "__main__":
    main()
