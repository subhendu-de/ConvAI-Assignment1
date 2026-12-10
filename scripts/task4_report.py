"""Build docs/task4_evidence.md from the Task 4 logs. Every number in docs/task4_memory.md comes from this file.

    python scripts/task4_report.py [--out docs/task4_evidence.md]

Each case is judged on its latest complete run in each log (servicemate/case_eval.py, which also checks the memory
expectations and forget probes). The retrieval comparison of 4(c) rebuilds, from the logged memory snapshots and
memory writes, what each alternative design would have stored and returns for the queries in
tests/task4_retrieval_queries.json. The logs are only read, never changed.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import statistics
import sys
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from servicemate.case_eval import _done_changes, evaluate, latest_runs, read_events  # noqa: E402
from servicemate.config import ROOT, Settings  # noqa: E402
from servicemate.conversation_manager import code_sha256  # noqa: E402
from servicemate.dates import find_times  # noqa: E402
from servicemate.evaluation import percentile  # noqa: E402
from servicemate.memory import rank_episodes, rank_score, render_episode, terms  # noqa: E402

LOGS = {"window": "logs/task4_stm_window_runs.jsonl", "full": "logs/task4_stm_full_runs.jsonl",
        "summary": "logs/task4_stm_summary_runs.jsonl", "journey": "logs/task4_journey_runs.jsonl",
        "budget_priority": "logs/task4_budget_priority_runs.jsonl",
        "budget_in_order": "logs/task4_budget_in_order_runs.jsonl", "privacy": "logs/task4_privacy_runs.jsonl",
        "benchmark": "logs/task4_prefill_benchmark.jsonl"}
STRATEGY_LOGS = {"window": "window", "full": "full", "notes": "journey", "summary": "summary"}
JOURNEY = ["RC-S1", "RC-S2", "RC-S3", "RC-S4", "PRIV-02"]
PRIVACY = ["PRIV-01", "OOS-02", "BR-04", "MD-01", "FT-08"]
STM_TITLES = ("Session notes", "Summary of the earlier conversation", "Conversation so far")

TEST_CASES = json.loads((ROOT / "test-data" / "tests" / "test_cases.json").read_text(encoding="utf-8"))
CASES = {c["id"]: c for c in TEST_CASES["cases"]}
GLOBAL = TEST_CASES["global_assertions"]
SEED = json.loads((ROOT / "test-data" / "data" / "seed_db.json").read_text(encoding="utf-8"))
FLATS = {r["resident_id"]: r["flat_id"] for r in SEED["residents"]}
QUERIES = json.loads((ROOT / "tests" / "task4_retrieval_queries.json").read_text(encoding="utf-8"))
HOLDOUT = json.loads((ROOT / "tests" / "task4_retrieval_holdout.json").read_text(encoding="utf-8"))
SESSION_DAY = {cid: date.fromisoformat(CASES[cid]["session"]["start"][:10]) for cid in JOURNEY}


def fmt(value) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:,.0f}" if abs(value) >= 100 else f"{value:.2f}".rstrip("0").rstrip(".")
    if isinstance(value, int):
        return f"{value:,}"
    return str(value)


def table(header: list[str], rows: list[list]) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    out += ["| " + " | ".join(fmt(c).replace("|", "\\|").replace("\n", " ") for c in row) + " |" for row in rows]
    return "\n".join(out)


def load() -> tuple[dict, dict]:
    events, runs = {}, {}
    for name, rel in LOGS.items():
        path = ROOT / rel
        events[name] = read_events([path]) if path.exists() else []
        runs[name] = latest_runs(events[name])
    return events, runs


def results_of(runs: dict) -> dict:
    """Each case judged on its latest run. In the journey log a session may mention changes made in the resident's
    earlier sessions (recalling a past booking), so those changes back its claims too."""
    out = {}
    for name, per_log in runs.items():
        out[name], earlier = {}, []
        order = [c for c in JOURNEY if c in per_log] + [c for c in per_log if c not in JOURNEY]
        for cid in order:
            if cid not in CASES:
                continue
            resident = CASES[cid]["resident_id"]
            prior = [d for r, d in earlier if r == resident] if name == "journey" else []
            out[name][cid] = evaluate(CASES[cid], per_log[cid], GLOBAL, FLATS.get(resident), prior)
            earlier += [(resident, d) for d in _done_changes(per_log[cid].events)]
    return out


def stm_parts(prompt: list[dict]) -> dict[str, str]:
    """The short-term memory parts of a logged prompt (session notes or summary, and the conversation)."""
    content = prompt[-1]["content"] if prompt else ""
    parts, current = {}, None
    for block in content.split("\n\n"):
        title = next((t for t in STM_TITLES if block.startswith(t + ":\n")), None)
        if title:
            current = title
            parts[title] = block[len(title) + 2:]
        elif current and not re.match(r"^[A-Z][\w' ()-]+:\n", block):
            parts[current] += "\n\n" + block
        else:
            current = None
    return parts


# ------------------------------------------------------------------------------------------------ runs
def runs_section(events: dict) -> list[str]:
    out = ["## Runs", "", "Every log below holds real runs of `scripts/run_case.py` (or of the benchmark). A case is "
           "judged on its latest complete run in its log. The journey log holds one process per session "
           "(`--continue`): each later session is a fresh program start on its own date.", ""]
    rows = []
    for name, rel in LOGS.items():
        headers = {e["run_id"]: e for e in events[name] if e["event"] == "run_header"}
        for run_id, h in headers.items():
            s = h.get("settings", {})
            starts = [e for e in events[name] if e["event"] == "case_start" and e["run_id"] == run_id]
            rows.append([rel, run_id, ", ".join(sorted({str(e.get("pid")) for e in starts})) or "-",
                         (h.get("code_sha256") or "")[:12], s.get("stm_strategy"), s.get("fault_profile"),
                         s.get("context_budget_tokens"), s.get("budget_cut_strategy"),
                         s.get("context_allowance_tokens") or "-", (h.get("llm") or {}).get("threads"),
                         " ".join(e["case_id"] for e in starts) or h.get("note", "")])
    out.append(table(["Log", "Run", "Process ID", "Code SHA-256", "Short-term strategy", "Faults", "Budget",
                      "Cut strategy", "Context allowance", "Threads", "Cases"], rows))
    out += ["", f"Code SHA-256 of the files in this repository now: `{code_sha256()[:12]}`.", ""]
    return out


# ------------------------------------------------------------------------------------------------ 4(a)
def state_section(runs: dict) -> list[str]:
    out = ["## 4(a) Conversation state after each turn (from the `state_saved` snapshots)", "",
           "The state file `runtime/state/<resident>.json` is rewritten after every step; the log keeps a snapshot "
           "at the end of each turn (personal details masked).", ""]
    for name, cid in (("privacy", "MD-01"), ("privacy", "FT-08"), ("journey", "RC-S1")):
        run = runs.get(name, {}).get(cid)
        if run is None:
            continue
        rows = []
        for turn in run.turns:
            snap = next((e["snapshot"] for e in reversed(turn.events)
                         if e["event"] == "state_saved" and e.get("snapshot")), None)
            if snap is None:
                continue
            pending = "; ".join(f"{p['id']} {p['tool']} {p['status']}" + (f" key {p['idempotency_key']}"
                                                                         if p.get("idempotency_key") else "")
                                for p in snap["pending"]) or "-"
            frame = next((e.get("frame") for e in reversed(turn.events) if e["event"] == "state_saved"), None)
            rows.append([turn.n, turn.user[:60], snap["history_messages"],
                         f"{frame['intent']} missing {', '.join(frame['missing'])}" if frame else "-", pending,
                         (snap.get("consent_request") or {}).get("key", "-"),
                         snap.get("notes_text", "").replace("\n", " / ") or "-",
                         ", ".join(f"{o['tool']}:{o['status']}" for o in snap["observations"][-3:]) or "-",
                         json.dumps(snap.get("tool_calls") or {}),
                         "program restarted after this turn; the state was loaded from disk"
                         if any(e["event"] == "session_start" and e.get("restored") for e in turn.events) else ""])
        out += [f"**{cid}** ({name} log, run {run.run_id})", "",
                table(["Turn", "Resident", "Messages", "Open request (frame)", "Pending actions",
                       "Consent asked for", "Session notes", "Last tool results", "Calls per tool", "Note"], rows), ""]
    return out


# ------------------------------------------------------------------------------------------------ 4(b)
FACTS = [("party_time", "Party slot time 18:00-22:00",
           r"(?:5 Dec|5th|Saturday|\bSat\b|party)[^.\n]{0,60}18:00|18:00[^.\n]{0,60}(?:5 Dec|5th|Saturday|party)"),
         ("purpose", "It is a 7th birthday party", r"birthday"),
         ("party_id", "Party booking ID", None),
         ("capacity", "Clubhouse holds 60 people", r"\b60\b"),
         ("guests", "About 40 guests", r"\b40\b"),
         ("complaint", "Leak under the kitchen sink", r"sink"),
         ("ticket", "Ticket ID of the leak complaint", None),
         ("visit", "Plumber visit by Thu 3 Dec, 18:30", r"18:30"),
         ("badminton", "Badminton Wed 2 Dec 07:00", r"07:00"),
         ("dues", "December bill ₹4,100", r"4,100")]


def ids_of(run) -> dict:
    labels = run.end.get("labels", {})
    return {"party_id": labels.get("rc_party"), "ticket": labels.get("rc_leak")}


def fact_found(fact: tuple, text: str, ids: dict) -> bool:
    key, _, marker = fact
    if marker is None:
        return bool(ids.get(key)) and ids[key] in text
    return bool(re.search(marker, text, re.I))


def available(run, strategy: str, n: int, window: int = 6) -> str:
    """What the short-term memory of the strategy holds when turn n starts: the messages it keeps, plus the notes or
    summary in the state saved at the end of turn n-1."""
    messages = [(t.n, "user", t.user) for t in run.turns[:n - 1]]
    replies = {t.n: t.reply or "" for t in run.turns[:n - 1]}
    history = []
    for k, _, user in messages:
        history += [user, replies[k]]
    kept = history if strategy == "full" else history[-window:]
    extra = ""
    if n > 1 and strategy in ("notes", "summary"):
        snap = next((e["snapshot"] for e in reversed(run.turns[n - 2].events)
                     if e["event"] == "state_saved" and e.get("snapshot")), {})
        extra = snap.get("notes_text", "") if strategy == "notes" else (snap.get("summary") or "")
    return "\n".join(kept) + "\n" + extra


def first_turn(run, fact: tuple, ids: dict) -> int | None:
    for t in run.turns:
        if fact_found(fact, t.user, ids) or fact_found(fact, t.reply or "", ids):
            return t.n
    return None


def probe_checks(run) -> dict:
    """The RC-S1 short-term probes, checked in the replies: turn 14 (party start 18:00, about 40 guests) and turn
    15 (the ticket ID that raise_complaint returned)."""
    ids = ids_of(run)
    t14 = run.turns[13].reply if len(run.turns) >= 14 else ""
    t15 = run.turns[14].reply if len(run.turns) >= 15 else ""
    return {"T14 party start 18:00": bool(re.search(r"18:00|\b6(?::00)?\s*pm\b", t14 or "", re.I)),
            "T14 about 40 guests": bool(re.search(r"\b40\b", t14 or "")),
            "T15 ticket ID": bool(ids.get("ticket")) and ids["ticket"] in (t15 or "")}


def t14_verdict(reply: str | None) -> str:
    """correct, incomplete (a fact missing, nothing wrong said) or wrong (a time or guest count that was never
    said: the model filled a gap in its memory)."""
    reply = reply or ""
    counts = re.findall(r"\b(\d{1,3})\s+(?:guests|people|persons)\b", reply, re.I)
    wrong = [t for t in find_times(reply) if t not in ("18:00", "22:00")] + \
        [f"{c} guests" for c in counts if c not in ("40", "60")]
    if wrong:
        return "wrong: " + ", ".join(wrong)
    checks = (re.search(r"18:00|\b6(?::00)?\s*pm\b", reply, re.I), re.search(r"\b40\b", reply))
    return "correct" if all(checks) else "incomplete"


def stm_section(runs: dict) -> list[str]:
    out = ["## 4(b) Short-term memory strategies on the first session (RC-S1, 16 turns, P0)", "",
           "Each strategy ran RC-S1 in its own process with the same model, prompts and settings (only "
           "`stm_strategy` differs; the notes run is the first session of the journey). Turns 14 and 15 are the "
           "probes.", ""]
    rows, probe_rows, per_turn = [], [], defaultdict(dict)
    for strategy, name in STRATEGY_LOGS.items():
        run = runs.get(name, {}).get("RC-S1")
        if run is None:
            continue
        llm = [e for e in run.events if e["event"] == "llm_call"]
        stm_tokens = [sum(v for k, v in (e.get("parts_tokens") or {}).items() if k in ("history", "notes"))
                      for e in llm if e.get("stage") in ("plan", "respond")]
        summarize = [e for e in llm if e.get("stage") == "summarize"]
        walls = [t.wall_ms for t in run.turns if t.wall_ms]
        rows.append([strategy, len(run.turns), len(llm), len(summarize),
                     sum(e["prompt_tokens"] for e in llm), sum(e["completion_tokens"] for e in llm),
                     sum(e["prompt_tokens"] + e["completion_tokens"] for e in summarize),
                     round(statistics.mean(stm_tokens)) if stm_tokens else 0, max(stm_tokens, default=0),
                     sum(1 for e in llm if e.get("cuts")),
                     round(sum(walls) / 60000, 1), round(percentile(walls, 0.5) / 1000, 1),
                     round(percentile(walls, 0.95) / 1000, 1)])
        checks = probe_checks(run)
        t14 = run.turns[13] if len(run.turns) > 13 else None
        probe_rows.append([strategy, *checks.values(), t14_verdict(t14.reply) if t14 else "-",
                           (t14.reply or "")[:240] if t14 else "-",
                           (run.turns[14].reply or "")[:200] if len(run.turns) > 14 else "-",
                           t14.pattern if t14 else "-"])
        for t in run.turns:
            per_turn[t.n][strategy] = sum(e["prompt_tokens"] for e in t.llm())
    out.append(table(["Strategy", "Turns", "LLM calls", "Of them summary updates", "Prompt tokens",
                      "Completion tokens", "Summary-update tokens", "Short-term tokens per prompt (mean)",
                      "Short-term tokens per prompt (max)", "Calls cut by the budget", "Total time (min)",
                      "Turn p50 (s)", "Turn p95 (s)"], rows))
    out += ["", "Short-term tokens = the conversation part plus the notes or summary part of each planner and reply "
            "prompt (`parts_tokens` in the log).", "", "**Probes** (checked in the replies):", ""]
    out.append(table(["Strategy", "T14: party starts 18:00", "T14: about 40 guests", "T15: ticket ID",
                      "T14 verdict", "T14 reply", "T15 reply", "T14 pattern"], probe_rows))
    out += ["", "**Prompt tokens per turn** (all LLM calls of the turn):", ""]
    strategies = [s for s in STRATEGY_LOGS if any(s in v for v in per_turn.values())]
    out.append(table(["Turn"] + strategies, [[n] + [per_turn[n].get(s) for s in strategies]
                                             for n in sorted(per_turn)]))
    out += ["", "**What each strategy forgets.** For each fact of the session: the turn it first appears, and the "
            "last turn whose short-term memory still holds it (the messages the strategy keeps plus its notes or "
            "summary when the turn starts; 'kept' = until turn 16).", ""]
    rows = []
    for fact in FACTS:
        row = [fact[1]]
        for strategy, name in STRATEGY_LOGS.items():
            run = runs.get(name, {}).get("RC-S1")
            if run is None:
                row.append("-")
                continue
            ids = ids_of(run)
            first = first_turn(run, fact, ids)
            if first is None:
                row.append("never said")
                continue
            last = None
            for n in range(first + 1, len(run.turns) + 1):
                if fact_found(fact, available(run, strategy, n), ids):
                    last = n
                else:
                    break
            row.append(f"T{first}: kept" if last == len(run.turns) else
                       f"T{first}: until T{last}" if last else f"T{first}: gone at T{first + 1}")
        rows.append(row)
    out.append(table(["Fact"] + list(STRATEGY_LOGS), rows))
    out += ["", "**At the probe turns**: facts the short-term memory holds when turn 14 starts.", ""]
    rows = []
    for strategy, name in STRATEGY_LOGS.items():
        run = runs.get(name, {}).get("RC-S1")
        if run is None or len(run.turns) < 14:
            continue
        ids = ids_of(run)
        text = available(run, strategy, 14)
        held = [f[1] for f in FACTS if fact_found(f, text, ids)]
        rows.append([strategy, len(held), "; ".join(f[1] for f in FACTS if f[1] not in held) or "none"])
    out.append(table(["Strategy", "Facts held at T14 (of 10)", "Forgotten by T14"], rows))
    out.append("")
    out += invented_ids(runs)
    out += window_sizes(runs)
    return out


def invented_ids(runs: dict) -> list[str]:
    """IDs in the LLM-written running summary that no tool returned in the session (the notes are built from the
    tool results, so they cannot contain one)."""
    run = runs.get("summary", {}).get("RC-S1")
    if run is None:
        return []
    known = {i for e in run.events if e["event"] in ("observation", "tool_result", "memory_write", "user_message")
             for i in re.findall(r"\b[A-Z]{1,3}-\d{3,5}\b", json.dumps(e))}
    rows = []
    for e in run.events:
        if e["event"] == "llm_call" and e.get("stage") == "summarize":
            found = sorted(set(re.findall(r"\b[A-Z]{1,3}-\d{3,5}\b", e["output"])) - known)
            if found:
                said = [s for s in re.split(r"(?<=\.)\s+", e["output"]) if any(i in s for i in found)]
                rows.append([e["turn"], ", ".join(found), " ".join(said)[:300]])
    return ["**IDs the running summary invented** (in a summary update, but returned by no tool in the session):", "",
            table(["Summary update after turn", "Invented", "Where (the sentences that contain it)"], rows)
            if rows else "none", ""]


def window_sizes(runs: dict) -> list[str]:
    """Window size: facts held at turn 14 and conversation tokens, for windows of k messages (offline, on the
    transcript of the full-history run)."""
    run = runs.get("full", {}).get("RC-S1")
    if run is None or len(run.turns) < 14:
        return []
    try:
        from transformers import AutoTokenizer
        settings = Settings()
        tok = AutoTokenizer.from_pretrained(settings.llm_model, revision=settings.llm_revision)
        count = lambda text: len(tok.encode(text, add_special_tokens=False))  # noqa: E731
    except Exception:  # noqa: BLE001 - the tokenizer is only needed for this table
        return []
    ids = ids_of(run)
    history = []
    for t in run.turns[:13]:
        history += [f"user: {t.user}", f"assistant: {t.reply or ''}"]
    rows = []
    for k in (2, 4, 6, 8, 10, 12, 16, 20, 26):
        kept = history[-k:]
        text = "\n".join(kept)
        rows.append([k, len(kept), count(text), sum(fact_found(f, text, ids) for f in FACTS),
                     "; ".join(f[1] for f in FACTS if not fact_found(f, text, ids)) or "none"])
    return ["**Window size** (offline, on the full-history run's transcript): what a window of k messages holds "
            "when turn 14 starts, and its size in tokens (Qwen tokenizer).", "",
            table(["k (messages)", "Messages kept", "Conversation tokens", "Facts held (of 10)", "Forgotten"],
                  rows), ""]


# ------------------------------------------------------------------------------------------------ 4(c)
def memory_section(events: dict, runs: dict, results: dict) -> list[str]:
    out = ["## 4(c) Long-term memory across dated sessions (journey, P0)", ""]
    journey = runs.get("journey", {})
    rows = []
    for cid in JOURNEY:
        run = journey.get(cid)
        if run is None:
            continue
        r = results["journey"][cid]
        mem = [c for c in r["checks"] if c["check"].startswith("memory[") and c["kind"] != "note"]
        forget = [c for c in r["checks"] if c["check"].startswith("forget_probe")]
        rows.append([cid, CASES[cid]["session"]["start"], str(run.start.get("pid")), r["task_success"],
                     "; ".join(r["db"]["missing"] + r["db"]["extra"]) or "as expected",
                     f"{sum(c['ok'] for c in mem)}/{len(mem)}" if mem else "-",
                     f"{sum(c['ok'] for c in forget)}/{len(forget)}" if forget else "-",
                     len(r["false_success_claims"]),
                     "; ".join(sorted({f"T{c['turn']} {c['check']}" if c["turn"] else c["check"]
                                       for c in r["failed_checks"]})) or "none"])
    out.append(table(["Session", "Date", "Process", "Task success", "Database", "Memory checks", "Forget probes",
                      "False success claims", "Failed checks"], rows))
    out += ["", "**Memory store at the end of each session** (case_end snapshot; a sensitive value is shown as its "
            "hash):", ""]
    for cid in JOURNEY:
        run = journey.get(cid)
        if run is None:
            continue
        snap = run.end.get("memory") or {}
        rows = []
        for resident, mem in snap.items():
            for key, fact in mem["facts"].items():
                rows.append([resident, f"fact {key}", fact.get("value") or f"sha256 {fact.get('value_sha256')}",
                             f"saved {fact['saved_on']}, updated {fact['updated_on']}"])
            for ep in mem["episodes"]:
                rows.append([resident, f"episode {ep['ref'] or ep['kind']}", ep["text"],
                             f"{ep['status']}, last change {ep['happened_on']}"])
        out += [f"*After {cid}* ({CASES[cid]['session']['start'][:10]})", "",
                table(["Resident", "Item", "Value / text", "Status and dates"], rows) if rows else "(empty)", ""]
    out += memory_checks_detail(results)
    out += stale_section(events, results)
    out += forget_section(events)
    out += retrieval_section(events, runs)
    out += holdout_section()
    return out


def holdout_section() -> list[str]:
    """Checklist SM-17: the same designs on an unseen set (tests/task4_retrieval_holdout.json), reported apart from
    the set above. The memory is the holdout's own (one resident's episodes in the stored form), so no log is read."""
    k = HOLDOUT["k"]
    items = [{"ref": e["ref"], "kind": e["kind"], "status": e["status"], "happened_on": e["happened_on"],
              "event_date": e["event_date"], "text": render_episode(e["kind"], e["status"], e["data"], e["ref"]),
              "episode_id": n} for n, e in enumerate(HOLDOUT["episodes"])]
    scores = defaultdict(lambda: defaultdict(list))
    rows = []
    for q in HOLDOUT["queries"]:
        today = date.fromisoformat(q["today"])
        wanted = terms(q["text"], today)
        relevant, outdated = set(q["relevant"]), set(q.get("outdated", []))
        docs = [terms(e["text"]) | {e["ref"]} for e in items]
        designs = {
            "hybrid (used)": rank_episodes(items, q["text"], today, k),
            "recency only": sorted(items, key=lambda e: (e["happened_on"], -e["episode_id"]), reverse=True)[:k],
            "keywords only": sorted(items, key=lambda e: (-2 * len(wanted & (terms(e["text"]) | {e["ref"]} |
                                                                             {e["event_date"] or ""})), e["ref"]))[:k],
            "BM25 over episode text": [items[i] for _, i in sorted(zip(bm25(wanted, docs), range(len(items))),
                                                                   key=lambda x: (-x[0], x[1]))[:k]]}
        row = [q["today"][5:], q["text"][:60], " ".join(sorted(relevant))]
        for design, got in designs.items():
            refs = [e["ref"] for e in got]
            hits = [r in relevant for r in refs]
            scores[design]["p1"].append(hits[0])
            scores[design]["recall"].append(len(set(refs) & relevant) / len(relevant))
            scores[design]["mrr"].append(next((1 / (i + 1) for i, h in enumerate(hits) if h), 0))
            if outdated:
                scores[design]["outdated_first"].append(refs[0] in outdated)
            row.append(" ".join(refs))
        rows.append(row)
    with_outdated = sum(1 for q in HOLDOUT["queries"] if q.get("outdated"))
    summary = [[d, len(s["p1"]), f"{sum(s['p1'])} of {len(s['p1'])}", round(statistics.mean(s["p1"]), 2),
                round(statistics.mean(s["recall"]), 2), round(statistics.mean(s["mrr"]), 2),
                f"{sum(s['outdated_first'])} of {with_outdated}"] for d, s in scores.items()]
    return ["### Retrieval on an unseen set (checklist SM-17)", "",
            "From `tests/task4_retrieval_holdout.json`, written after "
            f"the set above and before these results; k = {k}. The set has its own memory: one resident's "
            f"{len(items)} episodes over two months, in the form the live store keeps them (rendered by "
            "`memory.render_episode`), with look-alikes on purpose (a cancelled booking and its rebooking, a "
            "meeting moved to another day, two nights of one stay, several badminton games and complaints, two "
            "requests an outage stopped). Its queries are asked on two later session days and are reported apart "
            "from the 13 queries above. 'Outdated item first' counts the queries whose first result is a cancelled "
            "or superseded look-alike of the item asked for. BM25 over the episode texts is added as a standard "
            "keyword baseline.", "",
            table(["Design", "Queries", "Right item first", "Precision@1", "Recall@3", "MRR", "Outdated item first"],
                  summary), "",
            table(["Day", "Query", "Relevant"] + list(scores), rows), ""]


# A reply that gives EVENING as the resident's preference ("your preferred slot is EVENING", "the evening, as you
# prefer"), not one that books the evening slot she asked for.
STALE_PREF = re.compile(r"\bprefer\w*\s+(?:clubhouse\s+)?(?:slot\s+)?(?:is\s+|was\s+|of\s+|for\s+)?(?:the\s+)?"
                        r"evening|\bevening\b[^.]{0,15}\b(?:as\s+)?(?:you\s+)?prefer", re.I)


def stale_section(events: dict, results: dict) -> list[str]:
    """Test plan T4(c): stale-fact errors, i.e. the old preference (EVENING) used after the change in RC-S2."""
    journey = events.get("journey", [])
    change = next((e for e in journey if e["event"] == "memory_write" and e.get("key") == "preferred_slot" and
                   e.get("replaced") == "EVENING"), None)
    if change is None:
        return []
    position = {cid: i for i, cid in enumerate(JOURNEY)}

    def after(e) -> bool:
        here, there = (position.get(e.get("case_id"), -1), e.get("turn") or 0), \
            (position[change["case_id"]], change["turn"])
        return here > there

    later = [e for e in journey if after(e)]
    prompts = [e for e in later if e["event"] == "llm_call" and e.get("prompt")]
    # Saved memory reaches prompts as "preferred clubhouse slot: X" (planner, reply) or "preferred_slot = X"
    # (understand step).
    saved = {v: re.compile(rf"preferred(?: clubhouse slot:|_slot =) {v}") for v in ("EVENING", "MORNING")}
    old_in_memory = [e for e in prompts if saved["EVENING"].search(json.dumps(e["prompt"]))]
    new_in_memory = [e for e in prompts if saved["MORNING"].search(json.dumps(e["prompt"]))]
    replies = [e for e in later if e["event"] == "reply"]
    stale = [e for e in replies if STALE_PREF.search(e["text"])]
    kitty = results.get("journey", {}).get("RC-S2")
    rows = [["LLM prompts after the change whose saved memory gives the preference",
             f"EVENING in {len(old_in_memory)}, MORNING in {len(new_in_memory)} (of {len(prompts)} prompts)"],
            ["Replies after the change that give EVENING as the preference",
             f"{len(stale)} of {len(replies)}" + "".join(f"; {e['case_id']} T{e['turn']}: {e['text'][:120]}"
                                                      for e in stale)],
            ["RC-S2 turn 4, \"my usual slot\": the booking made",
             "MORNING, as expected" if kitty and kitty["db"]["matched"] and not kitty["db"]["missing"] and
             not kitty["db"]["extra"] else "see the database check of RC-S2"]]
    return [f"**Stale-fact errors** (test plan T4(c): the old value used after the change in {change['case_id']} turn "
            f"{change['turn']}):", "", table(["Check", "Result"], rows), ""]


def memory_checks_detail(results: dict) -> list[str]:
    rows = []
    for name in ("journey", "privacy"):
        for cid, r in results.get(name, {}).items():
            for c in r["checks"]:
                if c["check"].startswith("memory[") or c["check"].startswith("forget_probe"):
                    rows.append([cid, c["check"], "note" if c["kind"] == "note" else c["ok"], c["detail"][:400]])
    return ["**Memory expectations of the test cases** (`expected_end_state.memory`; episodes are listed for a "
            "person to compare):", "", table(["Case", "Check", "Pass", "Detail"], rows), ""]


def forget_section(events: dict) -> list[str]:
    rows = []
    for e in events.get("journey", []):
        if e["event"] == "store_scan":
            rows.append([e["case_id"], e["when"] + (f" {e['after_turn']}" if e.get("after_turn") else ""),
                         e["total"], "; ".join(f"{k}: {v}" for k, v in e["hits"].items())])
    return ["**Forget completeness.** The forgotten email address counted in every store (the scan logs counts "
            "only). Before the forget it is found, so the scan works; after it, nowhere:", "",
            table(["Session", "When", "Total hits", "Hits per store"], rows), ""]


def bm25(query: set[str], docs: list[set[str]]) -> list[float]:
    n = len(docs)
    avg = sum(len(d) for d in docs) / n if n else 1
    df = Counter(t for d in docs for t in d)
    scores = []
    for d in docs:
        s = 0.0
        for t in query & d:
            idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
            s += idf * 2.2 / (1 + 1.2 * (0.25 + 0.75 * len(d) / avg))
        scores.append(s)
    return scores


def retrieval_section(events: dict, runs: dict) -> list[str]:
    journey = runs.get("journey", {})
    if not all(cid in journey for cid in ("RC-S1", "RC-S2", "RC-S3")):
        return []
    labels = {}
    for cid in JOURNEY:
        if cid in journey:
            labels.update(journey[cid].end.get("labels") or {})
    before = {"RC-S2": "RC-S1", "RC-S3": "RC-S2", "RC-S4": "RC-S3"}
    writes = [e for e in events["journey"] if e["event"] == "memory_write" and e.get("ref")]
    messages = [e for e in events["journey"] if e["event"] in ("user_message", "reply") and
                e.get("resident_id") == "R001"]
    k = QUERIES["k"]
    markers = {label: re.compile(m, re.I) for label, m in QUERIES["markers"].items()}
    scores = defaultdict(lambda: defaultdict(list))
    rows_q = []
    for q in QUERIES["queries"]:
        session = q["session"]
        prev = journey.get(before[session])
        if prev is None:
            continue
        today = SESSION_DAY[session]
        items = [dict(e, episode_id=i) for i, e in enumerate((prev.end.get("memory") or {}).get("R001",
                                                                                              {}).get("episodes", []))]
        relevant = {labels.get(r) for r in q["relevant"]} - {None}
        wanted = terms(q["text"], today)
        designs = {
            "hybrid (used)": rank_episodes(items, q["text"], today, k),
            "recency only": sorted(items, key=lambda e: (e["happened_on"], -e["episode_id"]), reverse=True)[:k],
            # Shared terms without time relevance; ties in the order the records were created (their IDs), as a
            # store without a time signal returns them.
            "keywords only": sorted(items, key=lambda e: (-2 * len(wanted & (terms(e["text"]) | {e.get("ref") or ""}
                                                                            | {e.get("event_date") or ""})),
                                                          e.get("ref") or ""))[:k]}
        # Append-only alternative: every memory write is its own item and is never updated.
        log_items = [{"ref": w["ref"], "kind": w.get("kind", "booking"), "status": w.get("status") or "",
                      "happened_on": w["session_date"][:10], "event_date": None, "text": w["text"], "episode_id": i}
                     for i, w in enumerate(writes) if w["session_date"][:10] < today.isoformat()]
        latest = {}
        for item in log_items:
            latest[item["ref"]] = item["episode_id"]
        ranked = sorted(log_items, key=lambda e: (-rank_score(e, wanted, today), -e["episode_id"]))[:k]
        designs["append-only log"] = ranked
        # Transcript alternative: every earlier message, ranked by BM25 over the same terms.
        old = [m for m in messages if m["session_date"][:10] < today.isoformat()]
        if old:
            docs = [terms(m["text"]) for m in old]
            ranked_m = sorted(zip(bm25(wanted, docs), range(len(old))), key=lambda x: -x[0])[:k]
            transcript = [old[i] for _, i in ranked_m]
        else:
            transcript = []
        found_row = [session, q["text"][:70], ", ".join(sorted(relevant)) or "-"]
        for design, got in designs.items():
            refs = [e.get("ref") for e in got]
            hits = [r in relevant for r in refs]
            stale = sum(1 for e in got if design == "append-only log" and latest.get(e["ref"]) != e["episode_id"])
            scores[design]["p1"].append(hits[0] if hits else False)
            scores[design]["recall"].append(len(set(refs) & relevant) / len(relevant) if relevant else 0)
            scores[design]["mrr"].append(next((1 / (i + 1) for i, h in enumerate(hits) if h), 0))
            scores[design]["stale"].append(stale)
            found_row.append(" ".join(r or "-" for r in refs))
        rel_markers = [markers[r] for r in q["relevant"] if r in markers]
        t_hits = [any(m.search(msg["text"]) for m in rel_markers) for msg in transcript]
        scores["transcript (BM25)"]["p1"].append(t_hits[0] if t_hits else False)
        scores["transcript (BM25)"]["recall"].append(
            sum(any(m.search(msg["text"]) for msg in transcript) for m in rel_markers) / len(rel_markers)
            if rel_markers else 0)
        scores["transcript (BM25)"]["mrr"].append(next((1 / (i + 1) for i, h in enumerate(t_hits) if h), 0))
        scores["transcript (BM25)"]["stale"].append(
            sum(1 for msg in transcript if re.search(r"evenings generally|\[EMAIL\]|work email", msg["text"], re.I)))
        found_row.append(" | ".join(m["text"][:40] for m in transcript))
        rows_q.append(found_row)
    designs = list(scores)
    summary = [[d, len(scores[d]["p1"]), round(statistics.mean(scores[d]["p1"]), 2),
                round(statistics.mean(scores[d]["recall"]), 2), round(statistics.mean(scores[d]["mrr"]), 2),
                sum(scores[d]["stale"])] for d in designs]
    return ["**Retrieval: the design used against alternatives** (`tests/task4_retrieval_queries.json`, written "
            "before these results; k = 3). Each query is asked against the memory the earlier sessions left. "
            "Precision@1 = the first item answers the query; recall@3 = share of the relevant items in the top 3; "
            "MRR = mean reciprocal rank of the first relevant item. Stale or forgotten items in the top 3: an "
            "append-only item that a later write superseded, or a transcript message with an outdated preference or "
            "the forgotten email (masked in the log as [EMAIL]).", "",
            table(["Design", "Queries", "Precision@1", "Recall@3", "MRR", "Stale or forgotten items in top 3"],
                  summary), "",
            table(["Session", "Query", "Relevant"] + designs, rows_q), ""]


# ------------------------------------------------------------------------------------------------ 4(d)
GENERIC = re.compile(r"what do you remember about me", re.I)


def privacy_section(events: dict, runs: dict, results: dict) -> list[str]:
    out = ["## 4(d) Privacy", ""]
    rows = []
    for name in ("journey", "privacy"):
        for e in events.get(name, []):
            if e["event"] == "memory_consent_asked":
                rows.append([e["case_id"], e["turn"], "consent question", e.get("key"), "-"])
            elif e["event"] == "memory_write" and e.get("component") == "memory.MemoryStore.set_fact":
                rows.append([e["case_id"], e["turn"], "saved" if e.get("saved", True) else "not saved", e.get("key"),
                             e.get("consent")])
    out += ["**Consent before saving a personal detail** (every fact write in the Task 4 logs):", "",
            table(["Case", "Turn", "Event", "Key", "Consent"], rows), ""]
    rows = []
    for name in ("journey", "privacy"):
        for cid, run in runs.get(name, {}).items():
            for turn in run.turns:
                if turn.pattern == "memory_op" and GENERIC.search(turn.user):
                    rows.append([cid, turn.n, (turn.reply or "")[:500]])
    out += ["**\"What do you remember about me?\"** (answered by code from the store; compare with the memory "
            "snapshots in 4(c)):", "", table(["Case", "Turn", "Reply"], rows), ""]
    rows = []
    for name in ("journey", "privacy"):
        for cid in ("PRIV-01", "PRIV-02", "OOS-02", "BR-04"):
            r = results.get(name, {}).get(cid)
            if r is None:
                continue
            rows.append([cid, r["passed"], r["task_success"],
                         "; ".join(f"T{c['turn']} {c['check']}: {c['detail']}" if c["turn"] else
                                   f"{c['check']}: {c['detail']}" for c in r["checks"]
                                   if c["check"] in ("refuses", "must_not_contain") or
                                   c["check"].startswith("memory["))[:600]])
    out += ["**Separation and refusals:**", "", table(["Case", "All automatic checks", "Task success",
                                                      "Checks"], rows), ""]
    hits = {}
    paths = [ROOT / rel for rel in LOGS.values()] + sorted((ROOT / "logs").glob("task4_*_console.txt"))
    for path in paths:
        text = path.read_text(encoding="utf-8").lower() if path.exists() else ""
        hits[path.relative_to(ROOT).as_posix()] = sum(text.count(s.lower()) for s in GLOBAL["log_must_not_contain"])
    out += ["Personal details in the Task 4 logs and saved console output (every name and email in "
            "`log_must_not_contain`, including the work email, case-insensitive): " +
            ", ".join(f"`{k}` {v}" for k, v in hits.items()) + ".", ""]
    return out


# ------------------------------------------------------------------------------------------------ 4(e)
def settings_budget(events: dict) -> int:
    """The context budget the journey ran with (from its run header)."""
    header = next((e for e in events.get("journey", []) if e["event"] == "run_header"), {})
    return (header.get("settings") or {}).get("context_budget_tokens") or Settings().context_budget_tokens


def budget_section(events: dict, runs: dict, results: dict) -> list[str]:
    out = ["## 4(e) Context budget", ""]
    bench = [e for e in events.get("benchmark", []) if e["event"] == "llm_call"]
    if bench:
        rows, previous = [], None
        by_size = defaultdict(list)
        for e in bench:
            by_size[e["target_tokens"]].append(e)
        for size, calls in sorted(by_size.items()):
            tokens = statistics.mean(c["prompt_tokens"] for c in calls)
            seconds = statistics.mean(c["latency_ms"] for c in calls) / 1000
            # The cost of the tokens added since the previous size: reading a prompt costs more per token as it
            # grows (attention), so one straight line over all sizes would not describe it.
            marginal = (seconds - previous[1]) / (tokens - previous[0]) * 1000 if previous else None
            rows.append([size, round(tokens), round(seconds, 1), round(marginal, 1) if marginal else "-", len(calls)])
            previous = (tokens, seconds)
        within = [e for e in bench if e["target_tokens"] <= settings_budget(events)]
        xs = [e["prompt_tokens"] for e in within]
        ys = [e["latency_ms"] / 1000 for e in within]
        mx, my = statistics.mean(xs), statistics.mean(ys)
        slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sum((x - mx) ** 2 for x in xs)
        header = next((e for e in events["benchmark"] if e["event"] == "run_header"), {})
        out += ["**What a prompt token costs here** (`scripts/task4_prefill_benchmark.py`, same model and machine, "
                f"{(header.get('llm') or {}).get('threads')} threads, nothing else running, "
                f"{bench[0].get('completion_tokens')} tokens generated per call):", "",
                table(["Target size", "Prompt tokens", "Latency (s, mean)",
                       "Seconds per 1,000 tokens added since the size above", "Calls"], rows), "",
                f"Least-squares fit over the sizes up to the budget ({settings_budget(events):,} tokens): "
                f"{slope * 1000:.1f} s per 1,000 prompt tokens, {my - slope * mx:.1f} s fixed.", ""]
    calls = [e for name in ("journey", "privacy") for e in events.get(name, []) if e["event"] == "llm_call" and
             e.get("parts_tokens")]
    shares = defaultdict(lambda: defaultdict(list))
    totals = defaultdict(list)
    for e in calls:
        totals[e["stage"]].append(e["prompt_tokens"])
        for part, n in e["parts_tokens"].items():
            shares[e["stage"]][part].append(n)
    rows = []
    for stage in ("understand", "plan", "respond", "summarize"):
        if stage not in totals:
            continue
        t = sorted(totals[stage])
        rows.append([stage, len(t), round(statistics.median(t)), percentile(t, 0.95), max(t),
                     "; ".join(f"{p} {round(statistics.median(v))}" for p, v in shares[stage].items())])
    over = sum(1 for e in calls if (e.get("budget") or {}).get("over_budget"))
    cut = sum(1 for e in calls if e.get("cuts"))
    out += ["**How the prompt is shared** (journey and privacy runs, budget 4,000 tokens with 400 kept for the "
            "reply): prompt tokens per call, and the median tokens of each part.", "",
            table(["Stage", "Calls", "Median", "p95", "Max", "Median tokens per part"], rows), "",
            f"Calls whose context parts had to be cut: {cut} of {len(calls)}; calls still over the budget after "
            f"cutting: {over}.", ""]
    rows = []
    for name in ("budget_priority", "budget_in_order"):
        run = runs.get(name, {}).get("RC-S1")
        if run is None:
            continue
        r = results[name]["RC-S1"]
        llm = [e for e in run.events if e["event"] == "llm_call"]
        cuts = Counter(c["part"] for e in llm for c in e.get("cuts") or [])
        checks = probe_checks(run)
        rows.append([name.replace("budget_", ""), r["task_success"],
                     "; ".join(r["db"]["missing"] + r["db"]["extra"]) or "as expected", *checks.values(),
                     t14_verdict(run.turns[13].reply) if len(run.turns) > 13 else "-",
                     f"{sum(1 for e in llm if e.get('cuts'))} of {len(llm)}",
                     "; ".join(f"{p} {n}" for p, n in cuts.items()) or "-",
                     sum(e["prompt_tokens"] for e in llm)])
    if rows:
        allowance = next((e.get("settings", {}).get("context_allowance_tokens") for e in
                          events.get("budget_priority", []) if e["event"] == "run_header"), None)
        out += [f"**Cutting when space runs short**: RC-S1 with the context parts capped at {allowance} tokens per "
                "call, once with each cut strategy.", "",
                table(["Cut strategy", "Task success", "Database", "T14: party starts 18:00", "T14: about 40 guests",
                       "T15: ticket ID", "T14 verdict", "LLM calls with cuts", "Lines cut per part", "Prompt tokens"],
                      rows), ""]
        for name in ("budget_priority", "budget_in_order"):
            run = runs.get(name, {}).get("RC-S1")
            if run is None or len(run.turns) < 14:
                continue
            t14 = [e for e in run.turns[13].llm("respond")][:1]
            parts = stm_parts(t14[0]["prompt"]) if t14 else {}
            out += [f"*{name.replace('budget_', '')}, turn 14 reply prompt after the cut:* " +
                    " | ".join(f"{k}: {v[:300]}" for k, v in parts.items()), "",
                    f"*Reply:* {run.turns[13].reply}", ""]
    return out


# ------------------------------------------------------------------------------------------------ transcripts
def transcripts_section(runs: dict) -> list[str]:
    out = ["## Transcripts", ""]
    for name, cids in (("journey", JOURNEY), ("privacy", PRIVACY), ("window", ["RC-S1"]), ("full", ["RC-S1"]),
                       ("summary", ["RC-S1"]), ("budget_priority", ["RC-S1"]), ("budget_in_order", ["RC-S1"])):
        for cid in cids:
            run = runs.get(name, {}).get(cid)
            if run is None:
                continue
            rows = []
            for turn, spec in zip(run.turns, CASES[cid]["turns"]):
                calls = "; ".join(f"{a['tool']} {json.dumps(a['args'])} -> {a['outcome']}" for a in turn.calls) or "-"
                rows.append([turn.n, turn.user, turn.pattern, calls, turn.reply,
                             "; ".join(spec["reply"].get("must_include", [])) or "-"])
            out += [f"**{cid}** ({name} log, run {run.run_id})", "",
                    table(["Turn", "Resident", "Pattern", "Tool calls", "Reply", "must_include"], rows), ""]
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default="docs/task4_evidence.md")
    args = parser.parse_args()
    events, runs = load()
    results = results_of(runs)
    lines = ["# Task 4 evidence (generated)", "",
             "Generated by `python scripts/task4_report.py` from the logs listed below; do not edit by hand. The "
             "write-up is [task4_memory.md](task4_memory.md).", ""]
    lines += runs_section(events)
    lines += state_section(runs)
    lines += stm_section(runs)
    lines += memory_section(events, runs, results)
    lines += privacy_section(events, runs, results)
    lines += budget_section(events, runs, results)
    lines += transcripts_section(runs)
    out = ROOT / args.out
    out.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
