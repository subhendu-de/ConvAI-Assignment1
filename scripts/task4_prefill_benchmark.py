"""Task 4(e): what a prompt token costs on this machine, to set the context budget from evidence.

    python scripts/task4_prefill_benchmark.py --log logs/task4_prefill_benchmark.jsonl [--sizes 500 1000 2000 4000 8000]

Each call sends a prompt of about the given size (society FAQ text repeated) and generates a few tokens with greedy
decoding; its prompt tokens, completion tokens and latency are logged as an llm_call event (stage "benchmark"), so
the cost per 1,000 prompt tokens comes from the log like every other number.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from servicemate.config import Settings  # noqa: E402
from servicemate.conversation_manager import make_log, write_run_header  # noqa: E402
from servicemate.llm import make_llm  # noqa: E402


def filler(llm, faq: list[dict], tokens: int) -> str:
    text, i = "", 0
    while llm.count_tokens(text) < tokens:
        entry = faq[i % len(faq)]
        text += f"{entry['id']}: {entry['answer']}\n"
        i += 1
    return text


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--log", default="logs/task4_prefill_benchmark.jsonl")
    parser.add_argument("--sizes", type=int, nargs="+", default=[500, 1000, 2000, 3000, 4000, 6000, 8000])
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--max-tokens", type=int, default=16)
    args = parser.parse_args()
    # Every call must compute its whole prompt: the prefix cache (Task 5(b)) would hide what a prompt token costs.
    settings = Settings.from_env(log_path=Path(args.log).resolve(), llm_prefix_cache=False)
    llm = make_llm(settings)
    log = make_log(settings)
    write_run_header(log, settings, llm, note="Task 4(e): prompt-size benchmark")
    faq = json.loads((settings.data_dir / "faq.json").read_text(encoding="utf-8"))["entries"]
    for size in args.sizes:
        body = filler(llm, faq, size)
        messages = [{"role": "system", "content": "You are ServiceMate, a housing-society helpdesk assistant."},
                    {"role": "user", "content": body + "\nIn one sentence, what is this text about?"}]
        for repeat in range(1, args.repeats + 1):
            result = llm.chat(messages, temperature=0.0, max_tokens=args.max_tokens)
            log.write("llm_call", stage="benchmark", component="scripts.task4_prefill_benchmark", target_tokens=size,
                      repeat=repeat, model=result.model, prompt_tokens=result.prompt_tokens,
                      completion_tokens=result.completion_tokens, latency_ms=result.latency_ms,
                      finish_reason=result.finish_reason)
            print(f"{size:>6} target | {result.prompt_tokens:>6} prompt tokens | {result.completion_tokens:>3} out | "
                  f"{result.latency_ms / 1000:6.1f} s")


if __name__ == "__main__":
    main()
