"""Build Task 1 evidence tables from a ServiceMate JSONL log.

    python scripts/lifecycle_report.py --log logs/task1_runs.jsonl --lifecycle FAQ-01 MS-01 \
        --patterns FAQ-01 OOS-01 MA-01 MD-02 MS-01 PRIV-01 --out docs/task1_evidence.md

* Lifecycle tables (Task 1(d)): every step of each turn (understand -> plan -> act -> observe -> respond) with
  the component that ran it, the real output and the tokens and time it used.
* Pattern table (Task 1(c)): the pattern the router chose for each turn and what it cost.
Each case is taken from the latest run in the log that contains it.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path


def short(value, limit: int = 160) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 3] + "..."


def cell(text: str) -> str:
    return text.replace("|", "\\|")


def tokens_in(e: dict) -> str:
    """Prompt tokens, with the part the prefix cache reused when the log records it (runs since Task 5)."""
    cached = e.get("cached_tokens")
    return f"{e['prompt_tokens']} ({cached} cached)" if cached else str(e["prompt_tokens"])


def load(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def latest_run_events(events: list[dict], case_id: str) -> list[dict]:
    runs = [e["run_id"] for e in events if e.get("case_id") == case_id]
    if not runs:
        return []
    run = runs[-1]
    return [e for e in events if e["run_id"] == run and e.get("case_id") == case_id]


def step_row(e: dict) -> tuple | None:
    ev, comp = e["event"], e.get("component", "")
    if ev == "user_message":
        return ("Input", "resident", f'"{short(e["text"], 200)}"', "", "", "")
    if ev == "llm_call":
        label = {"understand": "Understand (LLM)", "plan": f"Plan: think (LLM, step {e.get('step')})",
                 "respond": "Respond (LLM)"}[e["stage"]]
        return (label, comp, short(e["output"], 220), tokens_in(e), e["completion_tokens"],
                f"{e['latency_ms'] / 1000:.1f} s")
    if ev == "nlu_result":
        issues = "; ".join(f"{i['code']}" + (f" {i.get('llm')} -> {i.get('code_value')}" if "code_value" in i else "")
                           for i in e["issues"]) or "no issues"
        intents = ", ".join(f"{i['name']} {json.dumps(i.get('slots', {}), ensure_ascii=False)}"
                            for i in e["output"]["intents"]) or "no intents"
        extra = f", confirmation={e['output']['confirmation']}" if e["output"].get("confirmation") else ""
        return ("Understand (code checks)", comp, f"checks: {issues}. Result: {short(intents, 150)}{extra}", 0, 0, "")
    if ev == "route":
        return ("Understand: route", comp, f"pattern **{e['pattern']}** ({e['reason']})", 0, 0, "")
    if ev == "plan":
        detail = e.get("plan", e.get("issue")) or (f"tool {e['tool']}" if e.get("tool") else "") \
            or (", ".join(e["missing"]) if e.get("missing") else "")
        note = e.get("note", "")
        return ("Plan (code)", comp, f"{note}: {short(detail, 150)}" if detail else note, 0, 0, "")
    if ev == "tool_attempt":
        fault = f", injected fault {e['injected_fault']}" if e.get("injected_fault") else ""
        wait = f", retry after {e['wait_before_retry_s']} s" if e.get("wait_before_retry_s") else ""
        key = ", idempotency key saved" if e.get("idempotency_key") else ""
        replay = ", replayed saved result" if e.get("replayed") else ""
        return ("Act: tool call", comp, f"{e['tool']}({short(e['args'], 90)}) call {e['logical_call']}, attempt "
                                        f"{e['attempt']}: {e['outcome']}{fault}{wait}{key}{replay}; breaker "
                                        f"{e['breaker_after']}", 0, 0, f"{e['latency_ms']:.0f} ms")
    if ev == "tool_skipped":
        return ("Act: tool call", comp, f"{e['tool']} not called: circuit breaker OPEN", 0, 0, "")
    if ev == "observation":
        obs = e["observation"]
        summary = obs.get("result", {}).get("summary") if isinstance(obs.get("result"), dict) else None
        if summary is None and obs.get("status") in ("ERROR", "UNAVAILABLE"):
            summary = f"{obs.get('error')}: {obs.get('message')}"
        shown = summary or short({k: v for k, v in obs.items() if k not in ("tool", "status")}, 170)
        return ("Observe", comp, f"{e['tool']} {e['status']}: {short(shown, 260)}",
                f"+{e['observation_tokens']} to next prompt" if e.get("observation_tokens") else "", "", "")
    if ev == "proposal_rejected":
        return ("Plan: code check", comp, f"proposal rejected: {short(e['problems'], 150)}", 0, 0, "")
    if ev == "pending_created":
        return ("Plan: change needs confirmation", comp,
                "; ".join(a["summary"] for a in e["actions"]) + " (saved as pending action, not executed)", 0, 0, "")
    if ev in ("memory_write", "memory_forget", "memory_consent_asked"):
        return ("Memory", comp, short({k: v for k, v in e.items() if k in ("kind", "key", "text", "consent", "removed",
                                                                            "saved", "replaced")}, 160), 0, 0, "")
    if ev == "resume":
        return ("Plan: resume after restart", comp, f"in-flight actions {e['actions']}", 0, 0, "")
    if ev == "reply":
        problems = f"; guard problems {e['guard_problems']} -> template used" if e.get("guard_problems") else ""
        removed = f"; guard removed: {short(e['removed_questions'], 120)}" if e.get("removed_questions") else ""
        tokens = (0, 0) if e.get("source") == "template" else ("", "")
        return ("Respond: reply sent" + (" (template)" if e.get("source") == "template" else " (after guards)"),
                comp, f'"{short(e["text"], 700)}"{problems}{removed}', *tokens, "")
    if ev == "crash":
        return ("Crash (injected)", comp, short(e.get("reason", ""), 120), "", "", "")
    if ev == "restart":
        return ("Restart", comp, f"new process after turn {e.get('after_turn')}; conversation state loaded from disk",
                "", "", "")
    return None


def lifecycle_markdown(events: list[dict], case_spec: str) -> str:
    """case_spec is a case ID, optionally with turns: 'MS-01', 'FT-04:2' or 'FT-03:2-3'."""
    case_id, _, turn_part = case_spec.partition(":")
    wanted = None
    if turn_part:
        first, _, last = turn_part.partition("-")
        wanted = set(range(int(first), int(last or first) + 1))
    rows = latest_run_events(events, case_id)
    if not rows:
        return f"_No log entries for {case_id}._\n"
    out = [f"Case {case_id}: run `{rows[0]['run_id']}`, session {rows[0].get('session_date')}, resident "
           f"{rows[0].get('resident_id')}.\n"]
    by_turn = defaultdict(list)
    for e in rows:
        by_turn[e.get("turn", 0)].append(e)
    for turn in sorted(t for t in by_turn if t and (wanted is None or t in wanted)):
        out.append(f"\n**Turn {turn}**\n")
        out.append("| # | Lifecycle step | Component (file.function) | Real output (abridged) | Tokens in | Tokens out "
                   "| Time |")
        out.append("|---|---|---|---|---|---|---|")
        n = 0
        summary = None
        for e in by_turn[turn]:
            if e["event"] == "turn_summary":
                summary = e
                continue
            row = step_row(e)
            if row:
                n += 1
                out.append("| " + " | ".join([str(n)] + [cell(str(c)) for c in row]) + " |")
        if summary:
            cached = f" ({summary['cached_tokens']} cached)" if summary.get("cached_tokens") else ""
            out.append(f"| | **Turn total** | pattern `{summary['pattern']}` | {summary['llm_calls']} LLM calls, "
                       f"{summary['logical_tool_calls']} tool calls ({summary['tool_attempts']} attempts) | "
                       f"**{summary['prompt_tokens']}**{cached} | **{summary['completion_tokens']}** | "
                       f"{summary['wall_ms'] / 1000:.1f} s |")
    return "\n".join(out) + "\n"


def pattern_markdown(events: list[dict], case_ids: list[str]) -> str:
    out = ["| Case | Turn | Resident says | Pattern chosen by `router.route` | Why | LLM calls | Tokens in / out "
           "| Tool calls | Time |", "|---|---|---|---|---|---|---|---|---|"]
    for case_id in case_ids:
        rows = latest_run_events(events, case_id)
        messages = {e["turn"]: e["text"] for e in rows if e["event"] == "user_message"}
        routes = {e["turn"]: e for e in rows if e["event"] == "route"}
        for e in rows:
            if e["event"] != "turn_summary":
                continue
            r = routes.get(e["turn"], {})
            out.append(f"| {case_id} | {e['turn']} | {cell(short(messages.get(e['turn'], ''), 70))} | "
                       f"`{e['pattern']}` | {cell(short(r.get('reason', ''), 90))} | {e['llm_calls']} | "
                       f"{tokens_in(e)} / {e['completion_tokens']} | {e['logical_tool_calls']} | "
                       f"{e['wall_ms'] / 1000:.1f} s |")
    return "\n".join(out) + "\n"


def costs_markdown(events: list[dict], case_ids: list[str]) -> str:
    """Average cost per pattern and token share per lifecycle stage over the given cases (latest run of each).
    For runs that log the prefix cache's reuse (since Task 5), a column shows how many prompt tokens it reused."""
    rows = [e for c in case_ids for e in latest_run_events(events, c)]
    turns = [e for e in rows if e["event"] == "turn_summary"]
    cache = any("cached_tokens" in e for e in rows if e["event"] == "llm_call")
    by_pattern: dict[str, list] = {}
    for e in turns:
        p = by_pattern.setdefault(e["pattern"], [0, 0, 0, 0, 0.0, 0])
        p[0] += 1
        p[1] += e["llm_calls"]
        p[2] += e["prompt_tokens"]
        p[3] += e["completion_tokens"]
        p[4] += e["wall_ms"]
        p[5] += e.get("cached_tokens") or 0
    cached_head, cached_rule = (" of which cached |", "---|") if cache else ("", "")
    out = [f"| Pattern | Turns | LLM calls per turn | Tokens in per turn |{cached_head} Tokens out per turn "
           f"| Time per turn |", f"|---|---|---|---|{cached_rule}---|---|"]
    for name, (n, calls, tin, tout, wall, cached) in sorted(by_pattern.items(), key=lambda x: x[1][2] / x[1][0]):
        cached_cell = f" {cached / n:,.0f} |" if cache else ""
        out.append(f"| `{name}` | {n} | {calls / n:.1f} | {tin / n:,.0f} |{cached_cell} {tout / n:,.0f} | "
                   f"{wall / n / 1000:.1f} s |")
    stages: dict[str, list] = {}
    for e in rows:
        if e["event"] == "llm_call":
            s = stages.setdefault(e["stage"], [0, 0, 0, 0])
            s[0] += 1
            s[1] += e["prompt_tokens"]
            s[2] += e["completion_tokens"]
            s[3] += e.get("cached_tokens") or 0
    total_in = sum(s[1] for s in stages.values()) or 1
    total_out = sum(s[2] for s in stages.values()) or 1
    total_cached = sum(s[3] for s in stages.values())
    out += ["", f"| Lifecycle stage | LLM calls | Tokens in (share) |{cached_head} Tokens out (share) |",
            f"|---|---|---|{cached_rule}---|"]
    for name in ("understand", "plan", "respond"):
        if name in stages:
            c, tin, tout, cached = stages[name]
            cached_cell = f" {cached:,} ({cached / tin:.0%}) |" if cache else ""
            out.append(f"| {name} | {c} | {tin:,} ({tin / total_in:.0%}) |{cached_cell} "
                       f"{tout:,} ({tout / total_out:.0%}) |")
    cached_cell = f" **{total_cached:,} ({total_cached / total_in:.0%})** |" if cache else ""
    out.append(f"| **all** | {sum(s[0] for s in stages.values())} | **{total_in:,}** |{cached_cell} "
               f"**{total_out:,}** |")
    return "\n".join(out) + "\n"


def header_markdown(events: list[dict]) -> str:
    headers = [e for e in events if e["event"] == "run_header"]
    if not headers:
        return ""
    h = headers[-1]
    llm = h["llm"]
    cpu = f" ({llm['cpu']})" if llm.get("cpu") else ""
    cache = ", prefix cache on" if str(llm.get("prefix_cache", "")).startswith("on") else ""
    code = f", code SHA-256 `{h['code_sha256'][:12]}`" if h.get("code_sha256") else ""
    return (f"Run `{h['run_id']}`: model `{llm.get('model')}` (revision `{str(llm.get('revision'))[:10]}`), "
            f"{llm.get('backend')}, dtype {llm.get('dtype')}, device {llm.get('device')}{cpu}, "
            f"torch {llm.get('torch')}, transformers {llm.get('transformers')}, {llm.get('threads')} threads, "
            f"batch size 1, greedy decoding{cache}; fault profile `{h['settings']['fault_profile']}`; "
            f"git `{h.get('git_commit')}`{code}.\n")


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Task 1 evidence tables from the JSONL log")
    parser.add_argument("--log", required=True)
    parser.add_argument("--lifecycle", nargs="*", default=[],
                        help="cases to show step by step, optionally with turns: MS-01 FT-04:2 FT-03:2-3")
    parser.add_argument("--patterns", nargs="*", default=[], help="cases for the pattern table")
    parser.add_argument("--out", help="write markdown here instead of printing it")
    args = parser.parse_args()
    events = load(Path(args.log))
    parts = [header_markdown(events)]
    if args.patterns:
        parts += ["### Pattern chosen per turn\n", pattern_markdown(events, args.patterns),
                  "### Cost per pattern and per lifecycle stage\n", costs_markdown(events, args.patterns)]
    for case_spec in args.lifecycle:
        parts += [f"### Lifecycle trace: {case_spec}\n", lifecycle_markdown(events, case_spec)]
    text = "\n".join(parts)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"wrote {args.out}")
    else:
        print(text)


if __name__ == "__main__":
    main()
