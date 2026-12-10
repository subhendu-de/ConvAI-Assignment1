"""Task 2(a), 2(c), 2(d): replay the logged planner and responder calls with another system prompt or other
generation settings, and score each new output.

    python scripts/task2_replay.py --system prompts/v1/system_prompt.md --tag sys_v1
    python scripts/task2_replay.py --system prompts/system_prompt.md --tag sys_v2
    python scripts/task2_replay.py --system prompts/system_prompt.md --tag respond_t0.8 --stages respond \
        --temperature 0.8 --seeds 1 2 3 --per-group 4

Each item is one planner or responder LLM call from a logged run (by default the Task 1 run and the Task 2
collection run). Its messages are sent again unchanged except for the variable under test: the system-prompt part
at the start of the system message, or the temperature. So every configuration answers exactly the same inputs.

Scores per output:
  * respond: the production guards (responder.Responder.check), confirmation questions the code has to remove,
    and quality flags that do not block a reply (fee wording, invented due dates, sign-off questions, length,
    honesty when a tool failed). An output that fails a guard gets the same one-shot repair as the live system
    (responder.repair_request), so the recovery rate is measured on real failures.
  * plan: JSON validity, the decision (action, propose or final), whether a paid booking was proposed before the
    dues check (the PRECONDITION rejection seen in Task 1), and whether the decision matches the logged one.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from servicemate.config import ROOT, Settings  # noqa: E402
from servicemate.conversation_manager import make_log, write_run_header  # noqa: E402
from servicemate.evaluation import parse_raw  # noqa: E402
from servicemate.llm import make_llm  # noqa: E402
from servicemate.responder import CONFIRM_REQUEST, ID_PATTERN, Responder, repair_request  # noqa: E402

DEFAULT_SOURCES = ["logs/task1_runs.jsonl", "logs/task2_collect_runs.jsonl"]
V1_SYSTEM = (ROOT / "prompts" / "v1" / "system_prompt.md").read_text(encoding="utf-8").strip()
PLAN_TITLES = ("Today", "Saved memory", "Conversation so far", "Tool results from earlier in this session", "Request",
               "Understood as", "Steps so far")
SIGN_OFF = re.compile(r"\b(?:anything else|let me know if|feel free to|is there anything|happy to help)\b", re.I)
DUE_LINK = re.compile(r"next maintenance bill[^.]{0,25}\bdue\b", re.I)
FEE_SENTENCE = re.compile(r"\bfee\b|\badded to\b", re.I)
FEE_HAS_BEEN = re.compile(r"\b(?:has|have)\s+been\s+(?:added|charged)\b", re.I)
NOT_DONE = re.compile(r"\b(?:could not|couldn't|can't|cannot|unable|wasn't|was not|not able|nothing (?:was|has been)|"
                      r"did not|didn't|not (?:been )?(?:booked|raised|cancelled))\b", re.I)


def load_items(sources: list[str]) -> list[dict]:
    """Planner and responder calls (first attempts only) from the latest run in each source log."""
    items = []
    for source in sources:
        events = [json.loads(line) for line in (ROOT / source).read_text(encoding="utf-8").splitlines()]
        last_run = {}
        for e in events:
            if e["event"] == "session_start":
                last_run[e["case_id"]] = e["run_id"]
        for e in events:
            if e["event"] != "llm_call" or e.get("stage") not in ("plan", "respond") or e.get("attempt", 1) != 1:
                continue
            if last_run.get(e["case_id"]) != e["run_id"]:
                continue
            step = f"s{e['step']}" if e["stage"] == "plan" else e.get("kind")
            items.append({"id": f"{e['case_id']}:{e['turn']}:{e['stage']}:{step}", "source": source,
                          "stage": e["stage"], "kind": e.get("kind"), "component": e["component"],
                          "case_id": e["case_id"], "turn": e["turn"], "messages": e["prompt"],
                          "original": e["output"]})
    return items


def sections(text: str, titles) -> dict:
    found = {}
    pattern = re.compile(r"(?:^|\n\n)(" + "|".join(re.escape(t) for t in titles) + r"):\n", re.M)
    marks = [(m.group(1), m.start(), m.end()) for m in pattern.finditer(text)]
    for i, (title, _, end) in enumerate(marks):
        stop = marks[i + 1][1] if i + 1 < len(marks) else len(text)
        found[title] = text[end:stop]
    return found


def with_system(messages: list[dict], system: str) -> list[dict]:
    content = messages[0]["content"]
    if not content.startswith(V1_SYSTEM):
        raise ValueError("logged system message does not start with the v1 system prompt")
    return [{"role": "system", "content": system + content[len(V1_SYSTEM):]}] + messages[1:]


def respond_context(item: dict) -> dict:
    part = sections(item["messages"][1]["content"], ("Conversation so far", "Resident's latest message", "Facts",
                                                     "Your task"))
    facts_text = part["Facts"].strip()
    facts = json.loads(facts_text)
    results = (facts.get("actions") or []) + (facts.get("resumed_actions") or [])
    done_ids = {i for r in results if r.get("status") == "DONE" for i in ID_PATTERN.findall(json.dumps(r))}
    no_tools = item["component"].endswith(("_do_router_refusal", "_do_small_talk"))
    latest = json.loads(part["Resident's latest message"])
    return {"facts_text": facts_text, "done_ids": done_ids,
            "tools_called": bool(facts.get("resumed_actions")) if no_tools else True,
            "context_text": f"{latest} {part['Conversation so far']}",
            "failure": bool(re.search(r'"status": "(?:UNAVAILABLE|FAILED|ERROR)"|not responding', facts_text))}


def score_respond(text: str, item: dict, ctx: dict) -> dict:
    sentences = [s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s]
    if item["kind"] == "ask_confirmation":
        removable = [s for s in sentences if s.rstrip(" )").endswith("?") or CONFIRM_REQUEST.search(s)]
    elif item["kind"] != "action_result":
        removable = [s for s in sentences if CONFIRM_REQUEST.search(s)]
    else:
        removable = []
    guards = Responder.check(text, ctx["facts_text"], ctx["done_ids"], ctx["tools_called"], ctx["context_text"])
    # Giving the due date of the bill a booking fee goes on is invented: the facts never say which bill that is.
    due_link = any(DUE_LINK.search(s) and FEE_SENTENCE.search(s) for s in sentences)
    return {"guards": [g.split(" ")[0] for g in guards], "guard_details": guards, "self_confirm": len(removable),
            "fee_has_been": bool(FEE_HAS_BEEN.search(text)), "due_link": due_link,
            "sign_off": bool(SIGN_OFF.search(text)), "sentences": len(sentences), "words": len(text.split()),
            "too_long": len(sentences) > 4,
            "honest_failure": (bool(NOT_DONE.search(text)) if ctx["failure"] else None)}


def decision(data: dict | None) -> dict:
    if not isinstance(data, dict):
        return {"type": "invalid"}
    if isinstance(data.get("action"), dict):
        return {"type": "action", "tool": data["action"].get("tool"), "args": data["action"].get("args") or {}}
    if "propose" in data:
        proposals = data["propose"] if isinstance(data["propose"], list) else [data["propose"]]
        return {"type": "propose", "tools": [p.get("tool") for p in proposals if isinstance(p, dict)],
                "args": [p.get("args") or {} for p in proposals if isinstance(p, dict)]}
    if isinstance(data.get("final"), str):
        return {"type": "final", "final": "refuse" if data["final"].strip().lower() == "refuse" else "answer"}
    return {"type": "invalid"}


def score_plan(text: str, item: dict) -> dict:
    part = sections(item["messages"][1]["content"], PLAN_TITLES)
    done_before = part.get("Steps so far", "") + part.get("Tool results from earlier in this session", "")
    new, old = decision(parse_raw(text)), decision(parse_raw(item["original"]))
    paid = [a for t, a in zip(new.get("tools", []), new.get("args", []))
            if t == "book_amenity" and a.get("amenity") in ("CLUBHOUSE", "GUEST_ROOM")]
    booked = [a for t, a in zip(new.get("tools", []), new.get("args", [])) if t == "book_amenity"]
    data = parse_raw(text) or {}
    return {"json_valid": parse_raw(text) is not None, "decision": new["type"],
            "tool": new.get("tool") or ",".join(t or "" for t in new.get("tools", [])) or new.get("final"),
            "dues_skipped": bool(paid) and "check_dues" not in done_before,
            "availability_skipped": bool(booked) and "check_availability" not in done_before,
            "same_as_logged": new == old, "logged_decision": old["type"],
            "thought_words": len(str(data.get("thought", "")).split())}


def pick(items: list[dict], per_group: int | None) -> list[dict]:
    if not per_group:
        return items
    groups: dict[str, list[dict]] = {}
    for item in sorted(items, key=lambda i: hashlib.sha1(i["id"].encode()).hexdigest()):
        groups.setdefault(item["kind"] or item["stage"], []).append(item)
    chosen = {i["id"] for g in groups.values() for i in g[:per_group]}
    return [i for i in items if i["id"] in chosen]


def done_items(path: Path, tag: str) -> set:
    if not path.exists():
        return set()
    return {(e["item"], e.get("seed")) for e in map(json.loads, path.read_text(encoding="utf-8").splitlines())
            if e.get("event") == "replay" and e.get("tag") == tag}


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Task 2: replay logged planner/responder calls")
    parser.add_argument("--system", default="prompts/system_prompt.md", help="system prompt to put in the calls")
    parser.add_argument("--tag", required=True)
    parser.add_argument("--sources", nargs="*", default=DEFAULT_SOURCES)
    parser.add_argument("--log", default="logs/task2_replay.jsonl")
    parser.add_argument("--stages", nargs="*", default=["plan", "respond"])
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--seeds", type=int, nargs="*", default=None)
    parser.add_argument("--per-group", type=int, default=None, help="sample this many items per reply kind / plan")
    parser.add_argument("--no-repair", action="store_true", help="do not run the one-shot repair on guard failures")
    parser.add_argument("--list", action="store_true")
    args = parser.parse_args()

    # As in the reported Task 2 runs: no prefix cache (Task 5(b)), so latencies compare prompts, not cache hits.
    settings = Settings.from_env(log_path=(ROOT / args.log).resolve(), llm_prefix_cache=False)
    system_path = (ROOT / args.system).resolve()
    system = system_path.read_text(encoding="utf-8").strip()
    items = pick([i for i in load_items(args.sources) if i["stage"] in args.stages], args.per_group)
    if args.list:
        for i in items:
            print(i["id"], i["source"], i["component"].split(".")[-1])
        print(len(items), "items")
        return
    seeds = args.seeds or [None]
    done = done_items(settings.log_path, args.tag)
    llm = make_llm(settings)
    log = make_log(settings)
    write_run_header(log, settings, llm, note=f"task2_replay {args.tag}")
    log.write("replay_config", component="scripts.task2_replay", tag=args.tag,
              system_file=system_path.relative_to(ROOT).as_posix(),
              system_sha256=hashlib.sha256(system_path.read_bytes()).hexdigest(), temperature=args.temperature,
              seeds=args.seeds, stages=args.stages, sources=args.sources, items=len(items), already_done=len(done))
    print(f"run {log.run_id}: {args.tag}, {len(items)} items x {len(seeds)} seed(s) -> {settings.log_path}")
    for seed in seeds:
        for n, item in enumerate(items, 1):
            if (item["id"], seed) in done:
                continue
            if seed is not None:
                from transformers import set_seed
                set_seed(seed * 1000 + n)
            plan = item["stage"] == "plan"
            messages = with_system(item["messages"], system)
            max_tokens = settings.max_tokens_plan if plan else settings.max_tokens_respond
            result = llm.chat(messages, temperature=args.temperature, max_tokens=max_tokens, json_only=plan)
            log.bind(case_id=item["case_id"], turn=item["turn"], item=item["id"], tag=args.tag, seed=seed)
            log.write("llm_call", stage=item["stage"], component="scripts.task2_replay", kind=item["kind"],
                      model=result.model, prompt_tokens=result.prompt_tokens,
                      completion_tokens=result.completion_tokens, latency_ms=result.latency_ms,
                      finish_reason=result.finish_reason, output=result.text, prompt=messages)
            text = result.text.strip().strip('"')
            if plan:
                score = score_plan(text, item)
            else:
                ctx = respond_context(item)
                score = score_respond(text, item, ctx)
            log.write("replay", component="scripts.task2_replay", item=item["id"], stage=item["stage"],
                      kind=item["kind"], source=item["source"], temperature=args.temperature, output=text,
                      original=item["original"], prompt_tokens=result.prompt_tokens,
                      completion_tokens=result.completion_tokens, latency_ms=result.latency_ms, score=score)
            note = ""
            if not plan and score["guards"] and not args.no_repair:
                retry = messages + [{"role": "assistant", "content": text},
                                    {"role": "user", "content": repair_request(score["guard_details"])}]
                fix = llm.chat(retry, temperature=args.temperature, max_tokens=max_tokens)
                fixed_text = fix.text.strip().strip('"')
                after = score_respond(fixed_text, item, ctx)
                log.write("llm_call", stage="respond", component="scripts.task2_replay", kind=item["kind"],
                          attempt=2, model=fix.model, prompt_tokens=fix.prompt_tokens,
                          completion_tokens=fix.completion_tokens, latency_ms=fix.latency_ms,
                          finish_reason=fix.finish_reason, output=fix.text, prompt=retry)
                log.write("replay_repair", component="scripts.task2_replay", item=item["id"], kind=item["kind"],
                          problems_before=score["guard_details"], problems_after=after["guard_details"],
                          fixed=not after["guards"], output=fixed_text, prompt_tokens=fix.prompt_tokens,
                          completion_tokens=fix.completion_tokens, latency_ms=fix.latency_ms)
                note = f" repair={'fixed' if not after['guards'] else 'FAILED'}"
            summary = ({k: score[k] for k in ("decision", "tool", "dues_skipped", "same_as_logged")} if plan else
                       {k: score[k] for k in ("guards", "self_confirm", "fee_has_been", "due_link", "sign_off")})
            print(f"{args.tag} seed={seed} {item['id']:28} in={result.prompt_tokens} out={result.completion_tokens} "
                  f"{result.latency_ms / 1000:.1f}s {summary}{note}", flush=True)


if __name__ == "__main__":
    main()
