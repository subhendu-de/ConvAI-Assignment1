"""Command-line chat UI for ServiceMate.

    python -m servicemate --resident R005 --date 2026-12-01T10:00 [--profile P1_random] [--trace]

Type 'restart' to stop and restart the program from its saved state, 'quit' to exit.
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

from .config import Settings
from .conversation_manager import ConversationManager, make_log, write_run_header
from .llm import make_llm


def main(argv: list[str] | None = None) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Chat with ServiceMate")
    parser.add_argument("--resident", default="R005", help="logged-in resident ID (R001-R006)")
    parser.add_argument("--date", default="2026-12-01T10:00", help="session date-time; the clock is frozen at it")
    parser.add_argument("--profile", default=None, help="fault profile: P0_clean (default) or P1_random")
    parser.add_argument("--log", default=None, help="JSONL log file (default logs/servicemate.jsonl)")
    parser.add_argument("--trace", action="store_true", help="show pattern, LLM calls and tokens after each reply")
    args = parser.parse_args(argv)

    settings = Settings.from_env(fault_profile=args.profile, log_path=Path(args.log).resolve() if args.log else None)
    llm = make_llm(settings)
    log = make_log(settings)
    write_run_header(log, settings, llm, note="interactive CLI session")
    start = datetime.fromisoformat(args.date)
    manager = ConversationManager(settings, args.resident, start, case_id="cli", llm=llm, log=log)
    print(f"ServiceMate | resident {args.resident}, flat {manager.flat_id} | session {args.date} | "
          f"faults {settings.fault_profile}. Type 'restart' or 'quit'.")
    while True:
        try:
            text = input("you> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not text:
            continue
        if text.lower() in ("quit", "exit"):
            break
        if text.lower() == "restart":
            manager.close()
            log.write("restart", component="cli.main", reason="requested by the user")
            manager = ConversationManager(settings, args.resident, start, case_id="cli", llm=llm, log=log)
            print("[restarted from saved state]")
            continue
        result = manager.handle_turn(text)
        print(f"servicemate> {result.reply}")
        if args.trace:
            s = result.stats
            print(f"  [{result.pattern}] LLM calls {s['llm_calls']}, tokens {s['prompt_tokens']} in / "
                  f"{s['completion_tokens']} out, tool calls {s['logical_tool_calls']} "
                  f"({s['tool_attempts']} attempts), {s['wall_ms'] / 1000:.1f} s")
    manager.close()


if __name__ == "__main__":
    main()
