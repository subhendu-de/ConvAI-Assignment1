"""Task 2 evidence tables, computed only from the logs of the reported runs.

    python scripts/task2_report.py --out docs/task2_evidence.md

Inputs (all unedited JSONL logs):
  * logs/task2_nlu_*.jsonl     - one "nlu_eval" event per labelled turn and configuration (task2_nlu_eval.py);
  * logs/task2_replay.jsonl    - one "replay" event per replayed planner/responder call (task2_replay.py), and a
                                 "replay_repair" event for every one-shot repair;
  * logs/task1_runs.jsonl, logs/task2_collect_runs.jsonl - the live runs whose calls were replayed; their logged
                                 outputs are the system prompt v1 side of 2(a).
The checked output of the understand step is recomputed from the logged model replies with the final code checks
(nlu.Understander.interpret), and all NLU scores are recomputed from the logged gold labels
(servicemate/evaluation.py).
"""
from __future__ import annotations

import argparse
import functools
import json
import math
import re
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from servicemate.config import ROOT  # noqa: E402
from servicemate.evaluation import aggregate, percentile, score_turn  # noqa: E402

sys.path.insert(0, str(ROOT / "scripts"))
from task2_replay import load_items, respond_context, score_plan, score_respond  # noqa: E402

SEED = json.loads((ROOT / "test-data" / "data" / "seed_db.json").read_text(encoding="utf-8"))
SOURCES = ["logs/task1_runs.jsonl", "logs/task2_collect_runs.jsonl"]
SUBSETS = ["all", "missing_details", "multi_ask", "out_of_scope", "confirmation", "standard"]
NLU_ORDER = ["v1_few_shot", "zero_shot", "few_shot", "step_by_step"]
NLU_NAMES = {"v1_few_shot": "Task 1 prompt (v1, few-shot)", "zero_shot": "v2 zero-shot", "few_shot": "v2 few-shot",
             "step_by_step": "v2 few-shot + step-by-step"}
PAIRS = [("v1_few_shot", "few_shot"), ("zero_shot", "few_shot"), ("few_shot", "step_by_step")]
HARDER = ("missing_details", "multi_ask")  # "harder" in the paired tests = both subsets together (33 turns)
EXAMPLE_IDS = sorted({i for p in [ROOT / "prompts" / "v1" / "nlu_prompt.md", *sorted((ROOT / "prompts" / "variants")
                                                                                     .glob("nlu_*.md"))]
                      for i in re.findall(r"\b(?:BK|C)-\d{4}\b", p.read_text(encoding="utf-8"))})


def read(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def task2_logs(pattern: str) -> list[Path]:
    """The Task 2 logs matching a pattern, without the runs of the final, selective understand step made after Task 7
    (logs/task2_nlu_selective*.jsonl, on a GPU), which docs/task2_selective.md reports."""
    return [p for p in sorted((ROOT / "logs").glob(pattern)) if not p.name.startswith("task2_nlu_selective")]


def fmt(value, digits: int = 3) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        if abs(value) >= 100:
            return f"{value:,.0f}"
        if abs(value) >= 10:
            return f"{value:.1f}"
        return f"{value:.{digits}f}"
    return str(value)


def pct(num: int, den: int) -> str:
    return f"{num}/{den} ({100 * num / den:.0f}%)" if den else "-"


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson score interval for a proportion k/n."""
    if not n:
        return 0.0, 0.0
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / (1 + z * z / n)
    return max(0.0, centre - half), min(1.0, centre + half)


def mcnemar(b: int, c: int) -> float:
    """Exact two-sided McNemar test on the discordant pairs (b: only A right, c: only B right)."""
    n = b + c
    if not n:
        return 1.0
    tail = sum(math.comb(n, i) for i in range(0, min(b, c) + 1)) / 2 ** n
    return min(1.0, 2 * tail)


def fmt_p(p: float) -> str:
    return "<0.001" if p < 0.001 else f"{p:.3f}"


def table(header: list[str], rows: list[list]) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    out += ["| " + " | ".join(fmt(c) if not isinstance(c, str) else c for c in row) + " |" for row in rows]
    return "\n".join(out)


# ---------------------------------------------------------------------------------------------- NLU (2(b), 2(c), 2(d))
class _NullLog:
    def write(self, *args, **kwargs):
        pass


def _offline_understander(final: bool = False):
    """The understand step's code checks without a model: those submitted for Tasks 2 to 7 (task2_checks.py, a frozen
    copy of servicemate/nlu.py at 6a7a42b), which the Task 2 write-up describes, or with final=True the final checks
    (servicemate/nlu.py, checklist SM-13 to SM-15)."""
    from servicemate.config import Settings
    from servicemate.context import ContextBuilder
    from servicemate.llm import ScriptedLLM

    if final:
        from servicemate.nlu import Understander
    else:
        from task2_checks import Understander

    settings = Settings()
    rules = json.loads((settings.data_dir / "business_rules.json").read_text(encoding="utf-8"))
    faq = json.loads((settings.data_dir / "faq.json").read_text(encoding="utf-8"))["entries"]
    llm = ScriptedLLM([])
    return Understander(llm, {"nlu_prompt": ""}, settings, _NullLog(), ContextBuilder(llm, 6000, 400), rules, faq)


@functools.lru_cache(maxsize=None)
def nlu_items() -> dict:
    from task2_nlu_eval import build_items

    return {i.item_id: i for i in build_items(json.loads((ROOT / "test-data" / "tests" / "test_cases.json")
                                                          .read_text(encoding="utf-8")))}


def gold_through_checks(items: dict, understander) -> dict[str, dict]:
    """Each gold label sent through the same checks as a model reply. A correct output should come out unchanged
    (anything else is a false positive of the checks); its route is the route a correct understanding leads to."""
    from task2_nlu_eval import checked_label
    from servicemate.router import route

    out = {}
    for item_id, item in items.items():
        result = understander.interpret([json.dumps(item.gold)], item.text, item.state(), item.now, item.facts)
        score = score_turn(item.gold, checked_label(result, result.issues), item.bookings())
        out[item_id] = {"unchanged": score["turn_correct"], "issues": [x["code"] for x in result.issues],
                        "route": route(result, item.state()).pattern}
    return out


def nlu_rows(final: bool = False) -> dict[tuple[str, int | None], dict[str, dict]]:
    """(tag, seed) -> item -> latest nlu_eval event. The checked output is recomputed from the logged model replies
    with one set of code checks (Understander.interpret), so every configuration is judged by the same checks even
    though some runs started before the last checks were added: the checks submitted for Tasks 2 to 7, or with
    final=True the final checks (_offline_understander()). The Task 2 tables use the former and leave out the runs of
    the final, selective understand step (logs/task2_nlu_selective.jsonl), which docs/task2_selective.md reports."""
    from task2_nlu_eval import checked_label
    from servicemate.event_log import Redactor
    from servicemate.router import route

    items = nlu_items()
    understander = _offline_understander(final)
    gold = gold_through_checks(items, understander)
    redact = Redactor([r["name"] for r in SEED["residents"]]).obj
    runs: dict[tuple, dict] = defaultdict(dict)
    RECHECKED.clear()
    for path in task2_logs("task2_nlu_*.jsonl") if not final else sorted((ROOT / "logs").glob("task2_nlu_*.jsonl")):
        replies: dict[tuple, list[str]] = defaultdict(list)
        for e in read(path):
            key = (e.get("tag"), e.get("item"), e.get("seed"))
            if e.get("event") == "llm_call" and e.get("stage") == "understand":
                replies[key].append(e["output"])
            if e.get("event") != "nlu_eval":
                continue
            item = items[e["item"]]
            outputs = replies[key][-e["attempts"]:]
            emails = re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", item.text)
            if len(emails) == 1:  # the log masks emails; put back the one the resident typed in this turn
                outputs = [o.replace("[EMAIL]", emails[0]) for o in outputs]
            result = understander.interpret(outputs, item.text, item.state(), item.now, item.facts)
            checked = redact(checked_label(result, result.issues))
            RECHECKED[(e["tag"], checked != e["checked"])] += 1
            runs[(e["tag"], e.get("seed"))][e["item"]] = {
                **e, "checked": checked, "issues": [x["code"] for x in result.issues], "parse_ok": result.parse_ok,
                "raw_s": score_turn(e["gold"], e["raw"], item.bookings()),
                "checked_s": score_turn(e["gold"], checked, item.bookings()),
                "route": route(result, item.state()).pattern, "gold_route": gold[e["item"]]["route"]}
    changed = sum(n for (_, diff), n in RECHECKED.items() if diff)
    if changed:
        print(f"note: {changed} of {sum(RECHECKED.values())} checked outputs differ from the run-time ones "
              f"(checks added after those runs started)", file=sys.stderr)
    return runs


# (tag, recomputed output differs from the one logged at run time) -> turns; filled by nlu_rows()
RECHECKED: Counter = Counter()


def nlu_metrics(events: list[dict], which: str) -> dict:
    rows = [{**e[f"{which}_s"], "json_valid": e["json_valid"], "prompt_tokens": e["prompt_tokens"],
             "completion_tokens": e["completion_tokens"], "latency_ms": e["latency_ms"]} for e in events]
    return aggregate(rows)


def subset_events(run: dict[str, dict], subset: str) -> list[dict]:
    if subset == "all":  # only runs over every labelled turn get an "all" row; partial runs are reported per subset
        return list(run.values()) if len(run) >= len(nlu_items()) else []
    return [e for e in run.values() if e["subset"] == subset]


def nlu_section(runs) -> list[str]:
    out = ["## 2(b) Prompting approaches for the understand step", ""]
    tags = [t for t in NLU_ORDER if (t, None) in runs]
    if not tags:
        return out + ["No NLU runs found.", ""]
    out.append("Checked outputs (what the router uses), scored against the gold labels. Slot P/R/F1 is micro-"
               "averaged over structured slots. *Guessed* = slots filled that the gold lists as missing (invented "
               "details), out of all gold missing details. Latency is per turn, including any re-ask.")
    out.append("")
    differ = {t: n for (t, diff), n in RECHECKED.items() if diff}
    totals = Counter()
    for (t, _), n in RECHECKED.items():
        totals[t] += n
    out.append("Every checked output is recomputed from the logged model replies with the final checks "
               "(`Understander.interpret()`). Outputs that differ from the ones logged at run time (because checks "
               "were added after that run started): " +
               (", ".join(f"{NLU_NAMES.get(t, t)} {n} of {totals[t]}" for t, n in sorted(differ.items()))
                or "none") + f"; all other runs: 0 of {sum(n for t, n in totals.items() if t not in differ)}.")
    out.append("")
    for subset in SUBSETS:
        rows = []
        for tag in tags:
            events = subset_events(runs[(tag, None)], subset)
            if not events:
                continue
            m = nlu_metrics(events, "checked")
            correct = sum(e["checked_s"]["turn_correct"] for e in events)
            low, high = wilson(correct, len(events))
            same_route = sum(e["route"] == e["gold_route"] for e in events)
            rows.append([NLU_NAMES.get(tag, tag), m["n"], m["json_valid"], m["intent_match"],
                         f"{same_route / len(events):.3f}", m["slot_precision"],
                         m["slot_recall"], m["slot_f1"], m["missing_precision"], m["missing_recall"],
                         f"{m['guessed']}/{m['missing_gold']}", m["oos_precision"], m["oos_recall"],
                         m["confirmation_acc"], f"{fmt(m['dependency_acc'])} (n={m['dependency_n']})",
                         f"{m['turn_acc']:.3f} [{low:.2f}-{high:.2f}]", m.get("prompt_tokens_mean"),
                         m.get("completion_tokens_mean"),
                         f"{m.get('latency_ms_p50', 0) / 1000:.1f} / {m.get('latency_ms_p95', 0) / 1000:.1f}"])
        if rows:
            out.append(f"**Subset: {subset}**")
            out.append("")
            out.append(table(["Approach", "Turns", "JSON valid", "Intent match", "Route match", "Slot P", "Slot R",
                              "Slot F1", "Missing P", "Missing R", "Guessed", "OOS P", "OOS R", "Confirm. acc",
                              "Dependency acc", "Turn acc [95% CI]", "Prompt tok", "Output tok",
                              "Latency p50/p95 (s)"], rows))
            out.append("")
    out.append("**Free-text slots** (description, location, purpose, hint, request, items; not scored by exact match)")
    out.append("")
    rows = []
    for tag in tags:
        events = list(runs[(tag, None)].values())
        m = nlu_metrics(events, "checked")
        rows.append([NLU_NAMES.get(tag, tag), len(events), sum(e["checked_s"]["ft_gold"] for e in events),
                     m["free_text_present"], m["free_text_overlap"], m["free_text_extra"]])
    out.append(table(["Approach", "Turns", "Gold free-text slots (in intents the output also has)",
                      "Present in the output", "Present and share a word with the gold",
                      "Extra free-text slots (not in the gold)"], rows))
    out.append("")
    out.append(f"**IDs copied from the prompts' own examples** ({', '.join(EXAMPLE_IDS)}): turns whose first reply "
               f"contains one of them although neither the message nor the conversation does")
    out.append("")
    items = nlu_items()
    rows = []
    for tag in tags:
        copied = []
        for i, e in runs[(tag, None)].items():
            context = items[i].text + " " + " ".join(m["text"] for m in items[i].history)
            found = sorted(x for x in EXAMPLE_IDS if x in json.dumps(e["raw"]) and x not in context)
            if found:
                copied.append(f"{i} ({', '.join(found)})")
        rows.append([NLU_NAMES.get(tag, tag), len(copied), "; ".join(copied) or "-"])
    out.append(table(["Approach", "Turns", "Which"], rows))
    out.append("")
    out.append("**Paired comparison of turn accuracy on the same turns (exact McNemar test)**")
    out.append("")
    out.append("*Raw* compares the models' first replies (not affected by how the checks were developed); "
               "*checked* compares what the router receives.")
    out.append("")
    rows = []
    for a, b in PAIRS:
        if (a, None) not in runs or (b, None) not in runs:
            continue
        for which in ("raw", "checked"):
            for subset in ("all", "missing_details", "multi_ask", "harder"):
                ra, rb = runs[(a, None)], runs[(b, None)]
                ids = [k for k in ra if k in rb and (subset == "all" or ra[k]["subset"] == subset or
                                                     (subset == "harder" and ra[k]["subset"] in HARDER))]
                if not ids:
                    continue
                only_a = sum(ra[k][f"{which}_s"]["turn_correct"] and not rb[k][f"{which}_s"]["turn_correct"]
                             for k in ids)
                only_b = sum(rb[k][f"{which}_s"]["turn_correct"] and not ra[k][f"{which}_s"]["turn_correct"]
                             for k in ids)
                rows.append([f"{NLU_NAMES.get(a, a)} vs {NLU_NAMES.get(b, b)}", which, subset, len(ids), only_a,
                             only_b, fmt_p(mcnemar(only_a, only_b))])
    out.append(table(["Comparison", "Output", "Subset", "Turns", "Only the first right", "Only the second right",
                      "p (two-sided)"], rows))
    out.append("")
    out.append("**Turns each approach got wrong (checked output)**")
    out.append("")
    out.append("Wrong fields in brackets; *route gold -> checked* marks the turns where the error changes how the "
               "router handles the turn.")
    out.append("")
    for tag in tags:
        wrong = []
        for i, e in runs[(tag, None)].items():
            if e["checked_s"]["turn_correct"]:
                continue
            fields = ", ".join(e["checked_s"]["wrong_slots"][:3]) or "intent/confirmation/missing"
            moved = f"; route {e['gold_route']} -> {e['route']}" if e["route"] != e["gold_route"] else ""
            wrong.append(f"{i} ({fields}{moved})")
        out.append(f"- {NLU_NAMES.get(tag, tag)} ({len(wrong)}): " + "; ".join(wrong))
    out.append("")
    out.append("**What the wrong turns would make ServiceMate do** (each wrong turn counted once, in this order)")
    out.append("")
    rows = []
    for tag in tags:
        counts = Counter(consequence(e) for e in runs[(tag, None)].values() if not e["checked_s"]["turn_correct"])
        rows.append([NLU_NAMES.get(tag, tag), len(runs[(tag, None)])] + [counts.get(c, 0) for c in CONSEQUENCES] +
                    [sum(counts.values())])
    out.append(table(["Approach", "Turns"] + CONSEQUENCES + ["Wrong turns"], rows))
    out.append("")
    return out


CONSEQUENCES = ["Another route", "Yes/no misread",
                "Change request with a wrong, missing or extra detail (nothing runs until the resident says yes to "
                "the code-written summary)",
                "Question with a wrong detail (nothing changes)", "No effect (only a talk tag such as greeting differs)"]


def consequence(e: dict) -> str:
    from servicemate.router import CHANGE_INTENTS, TALK_INTENTS

    score = e["checked_s"]
    if e["route"] != e["gold_route"]:
        return CONSEQUENCES[0]
    if not score["confirmation_ok"]:
        return CONSEQUENCES[1]
    gold = Counter(i["name"] for i in e["gold"]["intents"] if i["name"] not in TALK_INTENTS)
    pred = Counter(i["name"] for i in e["checked"]["intents"] if i["name"] not in TALK_INTENTS)
    involved = set((gold - pred) + (pred - gold)) | {w.split(".")[0] for w in score["wrong_slots"]}
    missing_differs = score["miss_tp"] != score["miss_gold"] or score["miss_tp"] != score["miss_pred"]
    changes = set(gold) | set(pred)
    if involved & CHANGE_INTENTS or ((missing_differs or score["dependency_ok"] is False) and
                                     changes & CHANGE_INTENTS):
        return CONSEQUENCES[2]
    if involved or missing_differs or score["oos_gold"] != score["oos_pred"]:
        return CONSEQUENCES[3]
    return CONSEQUENCES[4]


def made_worse(e: dict) -> bool:
    """The checks lost something the raw reply had right: the whole turn, the intents, a slot value, a missing detail,
    the yes/no or the out-of-scope flag."""
    r, c = e["raw_s"], e["checked_s"]
    return ((r["turn_correct"] and not c["turn_correct"]) or (r["intent_match"] and not c["intent_match"]) or
            r["slot_tp"] > c["slot_tp"] or r["miss_tp"] > c["miss_tp"] or
            (r["confirmation_ok"] and not c["confirmation_ok"]) or
            (r["oos_gold"] == r["oos_pred"] and c["oos_gold"] != c["oos_pred"]))


def checks_section(runs) -> list[str]:
    out = ["## 2(c) Code checks and recovery", "", "### Understand step: raw model output vs checked output", ""]
    tags = [t for t in NLU_ORDER if (t, None) in runs]
    rows = []
    for tag in tags:
        for subset in ("all", "missing_details", "multi_ask", "out_of_scope"):
            events = subset_events(runs[(tag, None)], subset)
            if not events or (subset == "out_of_scope" and subset_events(runs[(tag, None)], "all")):
                continue
            raw, checked = nlu_metrics(events, "raw"), nlu_metrics(events, "checked")
            fixed = sum(not e["raw_s"]["turn_correct"] and e["checked_s"]["turn_correct"] for e in events)
            worse = [e["item"] for e in events if made_worse(e)]
            rows.append([NLU_NAMES.get(tag, tag), subset, raw["n"], raw["intent_match"], checked["intent_match"],
                         raw["slot_f1"], checked["slot_f1"], raw["missing_recall"], checked["missing_recall"],
                         f"{raw['guessed']} -> {checked['guessed']}", raw["turn_acc"], checked["turn_acc"], fixed,
                         f"{len(worse)} ({', '.join(worse)})" if worse else "0"])
    out.append(table(["Approach", "Subset", "Turns", "Intent raw", "Intent checked", "Slot F1 raw",
                      "Slot F1 checked", "Missing R raw", "Missing R checked", "Guessed raw -> checked",
                      "Turn acc raw", "Turn acc checked", "Turns fixed by the checks",
                      "Turns made worse by the checks"], rows))
    out += ["", "### The checks on correct outputs (each gold label sent through the checks as if the model had "
                "written it)", ""]
    gold = gold_through_checks(nlu_items(), _offline_understander())
    raised = Counter(c for g in gold.values() for c in g["issues"])
    out.append(f"Gold labels changed by the checks: {sum(not g['unchanged'] for g in gold.values())} of {len(gold)}. "
               "Issues raised on gold labels: " + (", ".join(
                   f"{c} {n} ({', '.join(i for i, g in gold.items() if c in g['issues'])})"
                   for c, n in sorted(raised.items())) or "none") + ".")
    out += ["", "### How often each check fired (number of turns)", ""]
    codes = sorted({c for tag in tags for e in runs[(tag, None)].values() for c in e["issues"]})
    rows = []
    for code in codes:
        rows.append([code] + [sum(code in e["issues"] for e in runs[(tag, None)].values()) for tag in tags])
    out.append(table(["Check (issue code)"] + [f"{NLU_NAMES.get(t, t)} ({len(runs[(t, None)])} turns)" for t in tags],
                     rows))
    unknown = set(codes) - set().union(*CHECK_KINDS.values())
    if unknown:
        raise ValueError(f"issue codes without a kind: {sorted(unknown)}")
    out += ["", "### Checks by kind: turns where at least one check of the kind fired, and how those turns ended", ""]
    rows = []
    for tag in tags:
        events = list(runs[(tag, None)].values())
        cells = []
        for codes_of_kind in CHECK_KINDS.values():
            hit = [e for e in events if codes_of_kind & set(e["issues"])]
            right = sum(e["checked_s"]["turn_correct"] for e in hit)
            cells.append(f"{pct(len(hit), len(events))}; {right} right after the checks" if hit else "0")
        rows.append([NLU_NAMES.get(tag, tag), len(events)] + cells)
    out.append(table(["Approach", "Turns"] + list(CHECK_KINDS), rows))
    out += ["", "Kinds: " + "; ".join(f"*{k}* = {', '.join(sorted(v))}" for k, v in CHECK_KINDS.items()) + ".", ""]
    out += ["### Designed triggers (test plan T2(c))", ""]
    rows = []
    for item, (expect, wanted) in TRIGGERS.items():
        cells = []
        for tag in tags:
            e = runs[(tag, None)].get(item)
            if e is None:
                cells.append("-")
                continue
            fired = wanted & set(e["issues"]) if wanted else None
            what = (f"{', '.join(sorted(fired))} fired" if fired else "check did not fire") if wanted else \
                ("valid JSON" if e["json_valid"] else "invalid JSON, recovered" if e["parse_ok"] else "unparseable")
            cells.append(f"{what}; turn {'right' if e['checked_s']['turn_correct'] else 'wrong'}")
        rows.append([item, expect] + cells)
    out.append(table(["Turn", "What the check must do"] + [NLU_NAMES.get(t, t) for t in tags], rows))
    out += ["", "### JSON format recovery", ""]
    costs = reask_costs()
    rows = []
    for tag in tags:
        events = list(runs[(tag, None)].values())
        invalid = [e for e in events if not e["json_valid"]]
        repaired = sum("JSON_REPAIRED" in e["issues"] for e in events)
        reasked = [e for e in events if e["attempts"] > 1]
        reask_ok = sum("JSON_REASKED" in e["issues"] for e in reasked)
        failed = sum(not e["parse_ok"] for e in events)
        extra = [costs[(tag, e["item"])] for e in reasked if (tag, e["item"]) in costs]
        rows.append([NLU_NAMES.get(tag, tag), len(events), len(invalid), repaired, f"{reask_ok}/{len(reasked)}",
                     failed, sum(1 for e in invalid if e["checked_s"]["turn_correct"]),
                     f"{statistics.mean(t for t, _ in extra):,.0f} / {statistics.mean(s for _, s in extra):.1f} s"
                     if extra else "-"])
    out.append(table(["Approach", "Turns", "First reply not valid JSON", "Repaired in code", "Re-ask fixed it",
                      "Still unparseable (resident asked to rephrase)", "Invalid first reply, turn still correct",
                      "Extra tokens / latency per re-ask"], rows))
    out.append("")
    return out


# Every issue code that Understander.interpret() can raise, grouped for the 2(c) tables.
CHECK_KINDS = {
    "Format": {"JSON_REPAIRED", "JSON_REASKED", "NLU_PARSE_FAILED", "BAD_INTENTS", "BAD_INTENT", "UNKNOWN_INTENT",
               "UNKNOWN_SLOT", "BAD_AMENITY", "BAD_CATEGORY", "BAD_CONFIRMATION", "BAD_DATE", "BAD_MEMORY_KEY",
               "BAD_PREFERENCE_VALUE", "BAD_TICKET_ID", "BAD_BOOKING_REF", "BOOKING_REF_REPAIRED",
               "PLACEHOLDER_VALUE", "DUPLICATE_INTENT", "UNKNOWN_FAQ_TOPIC"},
    "Grounding": {"UNGROUNDED_AMENITY", "UNGROUNDED_CATEGORY", "UNGROUNDED_DATE", "UNGROUNDED_ID", "UNGROUNDED_KEY",
                  "UNGROUNDED_PREFERENCE", "UNGROUNDED_SLOT", "DATE_CORRECTED", "DATE_FILLED", "DATE_FROM_CONTEXT",
                  "TIME_CORRECTED", "TIME_FILLED", "SLOT_CORRECTED", "SLOT_FILLED", "NIGHTS_CORRECTED",
                  "NIGHTS_FILLED", "REDUNDANT_INTENT"},
    "Dialogue": {"CONFIRMATION_ECHO", "CONFIRMATION_ONLY", "STRAY_CONFIRMATION", "FRAME_CONTINUATION"},
    "Society rules (no tool needed)": {"INVALID_SLOT_FOR_AMENITY", "OUT_OF_WINDOW", "PAST_DATE",
                                       "NIGHTS_NOT_APPLICABLE"},
}
TRIGGERS = {"MD-05:1": ("Clubhouse \"Friday night\": no night slot, so ask which slot", {"INVALID_SLOT_FOR_AMENITY"}),
            "BR-03:1": ("15 Jan 2027 is beyond the 30-day window (R2): refuse without a tool", {"OUT_OF_WINDOW"}),
            "MD-02:1": ("Quotes and emoji in the message: the output must still be usable JSON", set())}


def reask_costs() -> dict[tuple[str, str], tuple[int, float]]:
    """(tag, item) -> (prompt + output tokens, latency in s) of the JSON re-ask (second understand call), greedy runs."""
    out = {}
    for path in task2_logs("task2_nlu_*.jsonl"):
        for e in read(path):
            if e.get("event") == "llm_call" and e.get("attempt") == 2 and e.get("seed") is None:
                out[(e.get("tag"), e.get("item"))] = (e["prompt_tokens"] + e["completion_tokens"],
                                                      e["latency_ms"] / 1000)
    return out


def temperature_section(runs) -> list[str]:
    out = ["## 2(d) Generation settings", "", "### Understand step: greedy vs sampling", ""]
    same, total, sources = greedy_repeats()
    out.append(f"Repeatability of greedy decoding: {total} understand calls in the Task 2 greedy runs sent a prompt "
               f"byte-identical to one sent in the live runs ({sources}); the output was byte-identical in "
               f"{same} of {total}.")
    out.append("")
    temp_tags = sorted({t for t, s in runs if s is not None})
    if not temp_tags:
        return out + ["No sampling runs found.", ""]
    for tag in temp_tags:
        base_tag = tag.rsplit("_t", 1)[0]  # e.g. zero_shot_t0.7 is compared with the greedy zero_shot run
        base = runs.get((base_tag, None)) or {}
        seeds = sorted(s for t, s in runs if t == tag)
        items = sorted(set.intersection(*(set(runs[(tag, s)]) for s in seeds)) & set(base))
        rows = [[f"{base_tag}, T = 0 (greedy), 1 run", len(items)] + metric_cells([base[i] for i in items])]
        for s in seeds:
            rows.append([f"{tag}, seed {s}", len(items)] + metric_cells([runs[(tag, s)][i] for i in items]))
        agree = sum(len({json.dumps(runs[(tag, s)][i]["checked"], sort_keys=True) for s in seeds}) == 1
                    for i in items)
        all_right = sum(all(runs[(tag, s)][i]["checked_s"]["turn_correct"] for s in seeds) for i in items)
        any_right = sum(any(runs[(tag, s)][i]["checked_s"]["turn_correct"] for s in seeds) for i in items)
        greedy_right = sum(base[i]["checked_s"]["turn_correct"] for i in items)
        accs = [sum(runs[(tag, s)][i]["checked_s"]["turn_correct"] for i in items) / len(items) for s in seeds]
        out.append(table(["Setting", "Turns", "JSON valid", "Intent match", "Route match", "Slot F1", "Missing R",
                          "Guessed", "Turn acc", "Output tok", "Unusable after the re-ask", "Latency p50 / p95 (s)"],
                         rows))
        out.append("")
        out.append(f"- Same checked output in all {len(seeds)} sampled runs: {pct(agree, len(items))} of turns "
                   f"(greedy decoding gives the same output every time).")
        out.append(f"- Turn accuracy: greedy {greedy_right / len(items):.3f}; sampled mean "
                   f"{statistics.mean(accs):.3f} (range {min(accs):.3f}-{max(accs):.3f}).")
        out.append(f"- Turns right in every sampled run: {pct(all_right, len(items))}; right in at least one: "
                   f"{pct(any_right, len(items))}; right with greedy: {pct(greedy_right, len(items))}.")
        for s in seeds:
            only_g = [i for i in items if base[i]["checked_s"]["turn_correct"] and
                      not runs[(tag, s)][i]["checked_s"]["turn_correct"]]
            only_s = [i for i in items if runs[(tag, s)][i]["checked_s"]["turn_correct"] and
                      not base[i]["checked_s"]["turn_correct"]]
            out.append(f"- Seed {s} against greedy, same turns: only greedy right {len(only_g)} "
                       f"({', '.join(only_g) or '-'}), only sampled right {len(only_s)} ({', '.join(only_s) or '-'}), "
                       f"exact McNemar p = {fmt_p(mcnemar(len(only_g), len(only_s)))}.")
        out.append("")
    return out


def metric_cells(events: list[dict]) -> list:
    m = nlu_metrics(events, "checked")
    same_route = sum(e["route"] == e["gold_route"] for e in events) / len(events)
    unusable = [e["item"] for e in events if not e["parse_ok"]]
    return [m["json_valid"], m["intent_match"], f"{same_route:.3f}", m["slot_f1"], m["missing_recall"],
            f"{m['guessed']}/{m['missing_gold']}", m["turn_acc"], m.get("completion_tokens_mean"),
            f"{len(unusable)} ({', '.join(unusable)})" if unusable else "0",
            f"{m.get('latency_ms_p50', 0) / 1000:.1f} / {m.get('latency_ms_p95', 0) / 1000:.1f}"]


def greedy_repeats() -> tuple[int, int, str]:
    """Understand calls of the Task 2 greedy runs whose prompt is byte-identical to one sent in the live runs (other
    processes, other days): how many gave the byte-identical output."""
    live, headers = {}, []
    for source in SOURCES:
        for e in read(ROOT / source):
            if e.get("event") == "run_header":
                headers.append(f"{e['run_id']}, {e['llm']['threads']} threads")
            if e.get("event") == "llm_call" and e.get("stage") == "understand" and e.get("attempt", 1) == 1:
                live.setdefault(json.dumps(e["prompt"], ensure_ascii=False, sort_keys=True), set()).add(e["output"])
    same = total = 0
    seen = set()
    for path in task2_logs("task2_nlu_*.jsonl"):
        for e in read(path):
            if e.get("event") != "llm_call" or e.get("stage") != "understand" or e.get("attempt", 1) != 1 or \
                    e.get("seed") is not None or (e.get("tag"), e.get("item")) in seen:
                continue
            outputs = live.get(json.dumps(e["prompt"], ensure_ascii=False, sort_keys=True))
            if outputs is not None:
                seen.add((e.get("tag"), e.get("item")))
                total += 1
                same += outputs == {e["output"]}
    return same, total, "; ".join(headers)


# ------------------------------------------------------------------------------------- replays (2(a), 2(c), 2(d))
def replay_rows() -> tuple[dict, list[dict]]:
    """(tag, seed) -> item -> replay event. Outputs are rescored with the current scoring code, the same code that
    scores the logged v1 outputs."""
    items = {i["id"]: i for i in load_items(SOURCES)}
    events = read(ROOT / "logs" / "task2_replay.jsonl")
    replays: dict[tuple, dict] = defaultdict(dict)
    for e in events:
        if e.get("event") == "replay":
            item = items[e["item"]]
            score = score_plan(e["output"], item) if item["stage"] == "plan" else \
                score_respond(e["output"], item, respond_context(item))
            replays[(e["tag"], e.get("seed"))][e["item"]] = {**e, "score": score}
    repairs = [e for e in events if e.get("event") == "replay_repair"]
    return replays, repairs


def logged_originals() -> dict[str, dict]:
    """The v1 side: the outputs logged by the live runs, scored like the replays."""
    calls = {}
    by_id = {}
    for source in SOURCES:
        for e in read(ROOT / source):
            if e.get("event") == "llm_call" and e.get("stage") in ("plan", "respond") and e.get("attempt", 1) == 1:
                step = f"s{e['step']}" if e["stage"] == "plan" else e.get("kind")
                by_id[f"{e['case_id']}:{e['turn']}:{e['stage']}:{step}"] = e
    for item in load_items(SOURCES):
        e = by_id[item["id"]]
        text = item["original"].strip().strip('"')
        score = score_plan(text, item) if item["stage"] == "plan" else score_respond(text, item, respond_context(item))
        calls[item["id"]] = {"item": item["id"], "stage": item["stage"], "kind": item["kind"], "output": text,
                             "prompt_tokens": e["prompt_tokens"], "completion_tokens": e["completion_tokens"],
                             "latency_ms": e["latency_ms"], "score": score}
    return calls


def respond_summary(events: list[dict]) -> dict:
    resp = [e for e in events if e["stage"] == "respond"]
    guards = Counter(g for e in resp for g in e["score"]["guards"])
    failures = [e for e in resp if e["score"]["honest_failure"] is not None]
    return {"n": len(resp), "blocked": sum(bool(e["score"]["guards"]) for e in resp), "guards": guards,
            "self_confirm": sum(e["score"]["self_confirm"] for e in resp),
            "self_confirm_replies": sum(e["score"]["self_confirm"] > 0 for e in resp),
            "fee_has_been": sum(e["score"]["fee_has_been"] for e in resp),
            "due_link": sum(e["score"]["due_link"] for e in resp),
            "sign_off": sum(e["score"]["sign_off"] for e in resp),
            "too_long": sum(e["score"]["too_long"] for e in resp),
            "honest": (sum(e["score"]["honest_failure"] for e in failures), len(failures)),
            "words": statistics.mean(e["score"]["words"] for e in resp) if resp else None,
            "prompt": statistics.mean(e["prompt_tokens"] for e in resp) if resp else None,
            "completion": statistics.mean(e["completion_tokens"] for e in resp) if resp else None,
            "latency": statistics.mean(e["latency_ms"] for e in resp) / 1000 if resp else None}


def plan_summary(events: list[dict], reference: dict[str, dict] | None = None) -> dict:
    plan = [e for e in events if e["stage"] == "plan"]
    same = None
    if reference is not None:
        same = sum(decision_key(e) == decision_key(reference[e["item"]]) for e in plan if e["item"] in reference)
    return {"n": len(plan), "valid": sum(e["score"]["json_valid"] for e in plan),
            "dues_skipped": sum(e["score"]["dues_skipped"] for e in plan),
            "availability_skipped": sum(e["score"]["availability_skipped"] for e in plan),
            "decisions": Counter(e["score"]["decision"] for e in plan), "same": same,
            "thought_words": statistics.mean(e["score"]["thought_words"] for e in plan) if plan else None,
            "prompt": statistics.mean(e["prompt_tokens"] for e in plan) if plan else None,
            "completion": statistics.mean(e["completion_tokens"] for e in plan) if plan else None,
            "latency": statistics.mean(e["latency_ms"] for e in plan) / 1000 if plan else None}


def decision_key(e: dict) -> tuple:
    return e["score"]["decision"], e["score"]["tool"]


def system_prompt_section(replays, originals) -> list[str]:
    out = ["## 2(a) System prompt v1 vs v2 (replayed planner and responder calls)", ""]
    v2 = replays.get(("sys_v2", None), {})
    if not v2:
        return out + ["No sys_v2 replay found.", ""]
    check = replays.get(("sys_v1", None), {})
    same = sum(check[i]["output"] == originals[i]["output"] for i in check if i in originals)
    out.append(f"Determinism check: replaying {len(check)} logged calls with the v1 system prompt reproduced "
               f"{same} of them exactly, so the logged outputs are used as the v1 side.")
    out.append("")
    ids = [i for i in v2 if i in originals]
    a = respond_summary([originals[i] for i in ids])
    b = respond_summary([v2[i] for i in ids])
    rows = [["Replies scored", a["n"], b["n"]],
            ["Blocked by a guard (reply would need repair or a template)", a["blocked"], b["blocked"]]]
    for code in sorted(set(a["guards"]) | set(b["guards"])):
        rows.append([f"&nbsp;&nbsp;{code}", a["guards"].get(code, 0), b["guards"].get(code, 0)])
    rows += [["Replies with a self-written confirmation question (removed by code)", a["self_confirm_replies"],
              b["self_confirm_replies"]],
             ["'Fee has been added/charged' wording", a["fee_has_been"], b["fee_has_been"]],
             ["Invented due date for the bill a fee goes on", a["due_link"], b["due_link"]],
             ["Sign-off question ('anything else?')", a["sign_off"], b["sign_off"]],
             ["More than 4 sentences", a["too_long"], b["too_long"]],
             ["Says plainly what was not done, when a tool failed", pct(*a["honest"]), pct(*b["honest"])],
             ["Mean words per reply", a["words"], b["words"]],
             ["Mean prompt tokens", a["prompt"], b["prompt"]],
             ["Mean output tokens", a["completion"], b["completion"]]]
    out.append("**Respond step**")
    out.append("")
    out.append(table(["Measure", "v1 (logged)", "v2 (replayed)"], rows))
    out.append("")
    pa = plan_summary([originals[i] for i in ids])
    pb = plan_summary([v2[i] for i in ids], originals)
    rows = [["Planner steps scored", pa["n"], pb["n"]], ["Valid JSON", pa["valid"], pb["valid"]],
            ["Paid booking proposed before the dues check", pa["dues_skipped"], pb["dues_skipped"]],
            ["Booking proposed before the availability check", pa["availability_skipped"],
             pb["availability_skipped"]],
            ["Decision (action / propose / final)",
             " / ".join(str(pa["decisions"].get(k, 0)) for k in ("action", "propose", "final")),
             " / ".join(str(pb["decisions"].get(k, 0)) for k in ("action", "propose", "final"))],
            ["Same decision and tool as v1", "-", pct(pb["same"], pb["n"])],
            ["Mean words in 'thought'", pa["thought_words"], pb["thought_words"]],
            ["Mean prompt tokens", pa["prompt"], pb["prompt"]], ["Mean output tokens", pa["completion"],
                                                                 pb["completion"]]]
    out.append("**Plan step**")
    out.append("")
    out.append(table(["Measure", "v1 (logged)", "v2 (replayed)"], rows))
    out.append("")
    both = [i for i in check if i in v2]
    if both:
        rows = []
        for stage in ("respond", "plan"):
            s_ids = [i for i in both if v2[i]["stage"] == stage]
            if s_ids:
                rows.append([stage, len(s_ids), statistics.mean(check[i]["latency_ms"] for i in s_ids) / 1000,
                             statistics.mean(v2[i]["latency_ms"] for i in s_ids) / 1000,
                             statistics.mean(check[i]["prompt_tokens"] for i in s_ids),
                             statistics.mean(v2[i]["prompt_tokens"] for i in s_ids)])
        out.append("**Latency, on the calls replayed with both prompts under the same conditions**")
        out.append("")
        out.append(table(["Step", "Calls", "v1 latency (s)", "v2 latency (s)", "v1 prompt tok", "v2 prompt tok"],
                         rows))
        out.append("")
    out.append("**Respond step by reply kind (blocked / self-written questions / fee wording)**")
    out.append("")
    kinds = sorted({originals[i]["kind"] for i in ids if originals[i]["stage"] == "respond"})
    rows = []
    for kind in kinds:
        k_ids = [i for i in ids if originals[i]["kind"] == kind]
        ka, kb = respond_summary([originals[i] for i in k_ids]), respond_summary([v2[i] for i in k_ids])
        rows.append([kind, ka["n"], f"{ka['blocked']} / {ka['self_confirm_replies']} / {ka['fee_has_been']}",
                     f"{kb['blocked']} / {kb['self_confirm_replies']} / {kb['fee_has_been']}"])
    out.append(table(["Reply kind", "Replies", "v1", "v2"], rows))
    out.append("")
    out.append("**Paired changes on the same calls** (fixed = the problem is in the v1 output but not in the v2 one; "
               "new = the reverse; exact McNemar test)")
    out.append("")
    resp = [i for i in ids if v2[i]["stage"] == "respond"]
    plan = [i for i in ids if v2[i]["stage"] == "plan"]
    failed = [i for i in resp if originals[i]["score"]["honest_failure"] is not None]
    checks = [("Reply blocked by a guard", resp, lambda e: bool(e["score"]["guards"])),
              ("Sign-off question", resp, lambda e: e["score"]["sign_off"]),
              ("Invented due date for the bill a fee goes on", resp, lambda e: e["score"]["due_link"]),
              ("'Fee has been added/charged' wording", resp, lambda e: e["score"]["fee_has_been"]),
              ("Any of the four reply problems above", resp,
               lambda e: bool(e["score"]["guards"]) or e["score"]["sign_off"] or e["score"]["due_link"] or
               e["score"]["fee_has_been"]),
              ("Self-written confirmation question", resp, lambda e: e["score"]["self_confirm"] > 0),
              ("A tool failed and the reply does not say what was not done", failed,
               lambda e: e["score"]["honest_failure"] is False),
              ("Paid booking proposed before the dues check", plan, lambda e: e["score"]["dues_skipped"]),
              ("Booking proposed before the availability check", plan,
               lambda e: e["score"]["availability_skipped"])]
    rows = []
    for name, subset, has in checks:
        fixed = [i for i in subset if has(originals[i]) and not has(v2[i])]
        new = [i for i in subset if has(v2[i]) and not has(originals[i])]
        rows.append([name, len(subset), sum(bool(has(originals[i])) for i in subset),
                     sum(bool(has(v2[i])) for i in subset), f"{len(fixed)} ({', '.join(fixed)})" if fixed else "0",
                     f"{len(new)} ({', '.join(new)})" if new else "0", fmt_p(mcnemar(len(fixed), len(new)))])
    out.append(table(["Problem", "Calls", "v1", "v2", "Fixed by v2", "New with v2", "p"], rows))
    out.append("")
    return out


def repair_section(replays, repairs) -> list[str]:
    out = ["### Respond step: one-shot repair of replies that fail a guard", ""]
    by_tag = defaultdict(list)
    for r in repairs:
        by_tag[r["tag"]].append(r)
    rows = []
    for tag, items in sorted(by_tag.items()):
        fixed = sum(r["fixed"] for r in items)
        codes = Counter(p.split(" ")[0] for r in items for p in r["problems_before"])
        rows.append([tag, len(items), fixed, len(items) - fixed, ", ".join(f"{c} {n}" for c, n in codes.items()),
                     statistics.mean(r["prompt_tokens"] for r in items),
                     statistics.mean(r["latency_ms"] for r in items) / 1000])
    total = sum(len(v) for v in by_tag.values())
    fixed = sum(r["fixed"] for r in repairs)
    rows.append(["**all**", total, fixed, total - fixed, "", "", ""])
    out.append(table(["Replay", "Replies blocked", "Fixed by the re-ask", "Template sent instead", "Guards that fired",
                      "Re-ask prompt tokens", "Re-ask latency (s)"], rows))
    out.append("")
    return out


def live_checks_section() -> list[str]:
    from task2_replay import decision
    from servicemate.evaluation import parse_raw

    out = ["### Checks in the live runs (Task 1 run and Task 2 collection run, Task 1 code and prompts)", ""]
    nlu, rejected, replies = Counter(), Counter(), Counter()
    outcomes, extra_tokens = Counter(), []
    for source in SOURCES:
        events = read(ROOT / source)
        for k, e in enumerate(events):
            if e.get("event") == "nlu_result":
                nlu.update(x["code"] for x in e["issues"])
            elif e.get("event") == "proposal_rejected":
                codes = [p["code"] for p in e["problems"]]
                rejected.update(codes)
                nxt = next((x for x in events[k + 1:] if x.get("event") == "agent_result" or
                            (x.get("event") == "llm_call" and x.get("stage") == "plan")), None)
                if not nxt or nxt["event"] != "llm_call":
                    outcomes["the agent stopped (same proposal rejected again, or step limit)"] += 1
                    continue
                extra_tokens.append(nxt["prompt_tokens"] + nxt["completion_tokens"])
                want = re.search(r"call (\w+)", " ".join(p["message"] for p in e["problems"]))
                step = decision(parse_raw(nxt["output"]))
                # only PRECONDITION/INVALID can be fixed by another step; the other codes are rules that block the
                # change, so ending with an answer is the right reaction
                blocked = any(c not in ("PRECONDITION", "INVALID") for c in codes)
                if step["type"] == "action" and want and step.get("tool") == want.group(1):
                    outcomes["called the check the rejection asked for"] += 1
                elif step["type"] == "final" and (blocked or not want):
                    outcomes["ended with an answer (a rule blocks the change)"] += 1
                else:
                    outcomes[f"another step ({step['type']} {step.get('tool') or ''})".replace(" )", ")")] += 1
            elif e.get("event") == "reply":
                replies[e.get("source", "?")] += 1
    out.append(table(["Understand-step check", "Turns"], [[c, n] for c, n in nlu.most_common()]))
    out.append("")
    out.append(table(["Planner proposal rejected by precheck()", "Times"], [[c, n] for c, n in rejected.most_common()]))
    out.append("")
    total = sum(outcomes.values())
    if total:
        out.append(f"{total} proposals were rejected. What the next planner step did:")
        out.append("")
        out.append(table(["Next step after a rejection", "Times"], [[c, pct(n, total)] for c, n in
                                                                     outcomes.most_common()]))
        out.append("")
        out.append(f"Each recovery step cost {statistics.mean(extra_tokens):.0f} tokens on average "
                   f"({len(extra_tokens)} steps).")
        out.append("")
    out.append(table(["Reply source", "Replies"], [[c, n] for c, n in replies.most_common()]))
    out.append("")
    return out


def fix_check_section() -> list[str]:
    out = ["### Live check of the fixes with the final code and prompts (logs/task2_fix_check_runs.jsonl)", ""]
    events = read(ROOT / "logs" / "task2_fix_check_runs.jsonl")
    if not events:
        return out + ["No live check run found.", ""]
    turns = defaultdict(lambda: {"tools": [], "rejected": []})
    for e in events:
        key = (e.get("case_id"), e.get("turn"))
        if e.get("event") == "user_message":
            turns[key]["user"] = e.get("text")
        elif e.get("event") == "route":
            turns[key]["pattern"] = e.get("pattern")
        elif e.get("event") == "observation":
            turns[key]["tools"].append(f"{e.get('tool')} {e.get('status')}")
        elif e.get("event") == "tool_rejected":
            turns[key]["tools"].append(f"{e.get('tool')} rejected (bad arguments)")
        elif e.get("event") == "proposal_rejected":
            turns[key]["rejected"] += [p["code"] for p in e.get("problems", [])]
        elif e.get("event") == "reply":
            turns[key]["reply"] = (e.get("text") or "")[:220]
            turns[key]["source"] = e.get("source")
        elif e.get("event") == "turn_summary":
            turns[key]["llm_calls"] = e.get("llm_calls")
    rows = [[f"{case} T{turn}", t.get("user", ""), t.get("pattern", ""), "; ".join(t["tools"]) or "-",
             ", ".join(t["rejected"]) or "-", t.get("llm_calls"), f"[{t.get('source')}] {t.get('reply', '')}"]
            for (case, turn), t in turns.items() if case]
    out.append(table(["Turn", "Resident", "Pattern", "Tool results", "Proposals rejected by precheck()",
                      "LLM calls", "Reply (source)"], rows))
    out.append("")
    return out


def settings_replay_section(replays, originals) -> list[str]:
    out = ["### Respond and plan steps: greedy vs sampling", ""]
    for stage in ("respond", "plan"):
        tags = sorted({t for t, s in replays if s is not None and any(e["stage"] == stage
                                                                       for e in replays[(t, s)].values())})
        base = replays.get(("sys_v2", None), {})
        for tag in tags:
            seeds = sorted(s for t, s in replays if t == tag)
            items = sorted(set.intersection(*(set(replays[(tag, s)]) for s in seeds)) & set(base))
            items = [i for i in items if base[i]["stage"] == stage]
            if not items:
                continue
            if stage == "respond":
                rows = [respond_row("T = 0 (greedy)", [base[i] for i in items]) + ["-", "-", "-"]]
                changed = []
                for s in seeds:
                    sampled = [replays[(tag, s)][i] for i in items]
                    same_text = sum(e["output"] == base[e["item"]]["output"] for e in sampled)
                    dropped = [e["item"] for e in sampled if stated_facts(base[e["item"]]["output"]) -
                               stated_facts(e["output"])]
                    added = [e["item"] for e in sampled if stated_facts(e["output"]) -
                             stated_facts(base[e["item"]]["output"])]
                    rows.append(respond_row(f"{tag}, seed {s}", sampled) + [same_text, len(dropped), len(added)])
                    for e in sampled:
                        lost = sorted(stated_facts(base[e["item"]]["output"]) - stated_facts(e["output"]))
                        new = sorted(stated_facts(e["output"]) - stated_facts(base[e["item"]]["output"]))
                        if lost or new:
                            changed.append(f"{e['item']} seed {s}: dropped {', '.join(lost) or 'nothing'}; "
                                           f"added {', '.join(new) or 'nothing'}")
                distinct = statistics.mean(len({replays[(tag, s)][i]["output"] for s in seeds}) for i in items)
                out.append(table(["Setting", "Replies", "Blocked by a guard", "Self-written confirmation questions",
                                  "'Fee has been' wording", "Invented bill due date", "Honest about a failure",
                                  "Sign-off", "Mean words", "Mean output tok", "Same text as greedy",
                                  "Dropped a fact the greedy reply states", "Added a fact"], rows))
                out.append("")
                out.append(f"Distinct replies per input over {len(seeds)} sampled runs: {distinct:.2f} "
                           f"(greedy: 1). Facts = booking and ticket IDs, dates, times and ₹ amounts stated in the "
                           f"reply. Replies whose facts differ from the greedy reply: "
                           + ("; ".join(changed) if changed else "none") + ".")
            else:
                rows = [plan_row("T = 0 (greedy)", [base[i] for i in items], None)]
                rows += [plan_row(f"{tag}, seed {s}", [replays[(tag, s)][i] for i in items], base) for s in seeds]
                out.append(table(["Setting", "Steps", "Valid JSON", "Same decision as greedy",
                                  "Paid booking before dues check", "Booking before availability check",
                                  "Mean output tok"], rows))
            out.append("")
    return out


def respond_row(name, events):
    s = respond_summary(events)
    honest = f"{s['honest'][0]}/{s['honest'][1]}" if s["honest"][1] else "-"
    return [name, s["n"], s["blocked"], s["self_confirm_replies"], s["fee_has_been"], s["due_link"], honest,
            s["sign_off"], s["words"], s["completion"]]


MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
FACT_DATE = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)"
                       r"[a-z]*\b", re.I)
FACT_ISO = re.compile(r"\b20\d\d-(\d\d)-(\d\d)\b")
FACT_TIME = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")
FACT_AMOUNT = re.compile(r"₹\s?([\d,]+)")
FACT_ID = re.compile(r"\b(?:BK|C)-\d{4}\b")


def stated_facts(text: str) -> set[str]:
    """The checkable facts a reply states: booking and ticket IDs, dates, times and rupee amounts, normalised so that
    "Sat 12 Dec 2026", "12th December" and "2026-12-12" are the same fact."""
    facts = set(FACT_ID.findall(text))
    facts |= {f"{int(d)} {m[:3].lower()}" for d, m in FACT_DATE.findall(text)}
    facts |= {f"{int(d)} {MONTHS[int(m) - 1]}" for m, d in FACT_ISO.findall(text)}
    facts |= {f"{int(h):02d}:{mi}" for h, mi in FACT_TIME.findall(text)}
    facts |= {f"₹{int(a.replace(',', ''))}" for a in FACT_AMOUNT.findall(text) if a.replace(",", "")}
    return facts


def plan_row(name, events, base):
    s = plan_summary(events, base)
    return [name, s["n"], s["valid"], "-" if s["same"] is None else pct(s["same"], s["n"]), s["dues_skipped"],
            s["availability_skipped"], s["completion"]]


def length_section(runs, replays) -> list[str]:
    out = ["### Output length per step (all logged calls) and the max_new_tokens cap", ""]
    lengths, truncated, timing, cut = defaultdict(list), Counter(), [], []
    calls = []
    for path in [ROOT / s for s in SOURCES] + task2_logs("task2_*.jsonl"):
        latest = {}  # a resumed run may repeat the call of a turn that was cut off: keep the last one
        for e in read(path):
            if e.get("event") == "llm_call" and e.get("attempt", 1) == 1:
                key = (e.get("tag"), e.get("item"), e.get("seed")) if path.name.startswith("task2_nlu_") else len(latest)
                latest[key] = e
        calls += [(path, e) for e in latest.values()]
    for path, e in calls:
        stage = e.get("stage")
        if stage == "understand" and "step_by_step" in str(e.get("tag")):
            stage = "understand (step-by-step)"
        lengths[stage].append(e["completion_tokens"])
        truncated[stage] += e.get("finish_reason") == "length"
        if e.get("finish_reason") == "length":
            cut.append(f"{e.get('item') or str(e.get('case_id')) + ':' + str(e.get('turn'))} "
                       f"({e.get('tag') or path.stem}, {stage}, {e['latency_ms'] / 1000:.0f} s)")
        if path.name.startswith(("task2_nlu_", "task2_replay")):
            timing.append((e["prompt_tokens"], e["completion_tokens"], e["latency_ms"]))
    caps = {"understand": 220, "understand (step-by-step)": 320, "plan": 200, "respond": 160}
    rows = [[stage, len(v), percentile(v, 0.5), percentile(v, 0.95), percentile(v, 0.99), max(v),
             caps.get(stage, "-"), truncated[stage], sum(x > 128 for x in v), sum(x > 160 for x in v)]
            for stage, v in sorted(lengths.items()) if stage]
    out.append(table(["Step", "Calls", "p50", "p95", "p99", "Max", "Cap (max_new_tokens)", "Cut off at the cap",
                      "Longer than 128 tokens", "Longer than 160 tokens"], rows))
    out.append("")
    out.append("Outputs cut off at the cap: " + ("; ".join(cut) if cut else "none") + ".")
    out.append("")
    rows = []
    for tag in NLU_ORDER:
        run = runs.get((tag, None))
        if not run:
            continue
        right = [(e["completion_tokens"], i) for i, e in run.items() if e["raw"] and e["raw_s"]["intent_match"] and
                 len(e["raw"].get("intents", [])) == len(e["gold"]["intents"])]
        per_intent = [e["completion_tokens"] / len(e["raw"]["intents"]) for e in run.values()
                      if e["raw"] and e["raw"].get("intents") and e["raw_s"]["intent_match"]]
        longest = max(right) if right else (None, "-")
        long_ones = sorted((e["completion_tokens"], i) for i, e in run.items() if e["completion_tokens"] > 128)
        rows.append([NLU_NAMES.get(tag, tag), f"{longest[0]} ({longest[1]})", statistics.median(per_intent),
                     "; ".join(f"{i} {n}" for n, i in reversed(long_ones)) or "none"])
    out.append(table(["Understand prompt", "Longest output with the gold intents (tokens)",
                      "Median output tokens per intent", "Turns with more than 128 output tokens"], rows))
    out.append("")
    if len(timing) > 10:
        import numpy as np

        x = np.array([[1.0, p, c] for p, c, _ in timing])
        y = np.array([ms for _, _, ms in timing])
        coef, *_ = np.linalg.lstsq(x, y, rcond=None)
        r2 = 1 - ((y - x @ coef) ** 2).sum() / ((y - y.mean()) ** 2).sum()
        prompts = [p for p, _, _ in timing]
        out.append(f"Latency fitted by least squares on the {len(timing)} first-attempt calls of the Task 2 runs (two "
                   f"processes in parallel, 8 threads each): each extra output token adds {coef[2]:.0f} ms and each "
                   f"extra prompt token {coef[1]:.1f} ms (R^2 = {r2:.2f}). The fit holds only inside the observed "
                   f"range of {min(prompts):,}-{max(prompts):,} prompt tokens; its intercept ({coef[0]:.0f} ms) has "
                   f"no physical meaning.")
        out.append("")
    return out


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Task 2 tables from the logs")
    parser.add_argument("--out", default=None)
    args = parser.parse_args()
    runs = nlu_rows()
    replays, repairs = replay_rows()
    originals = logged_originals()
    lines = ["# Task 2 evidence (generated by scripts/task2_report.py from the logs)", ""]
    lines += system_prompt_section(replays, originals)
    lines += nlu_section(runs)
    lines += checks_section(runs)
    lines += repair_section(replays, repairs)
    lines += live_checks_section()
    lines += fix_check_section()
    lines += temperature_section(runs)
    lines += settings_replay_section(replays, originals)
    lines += length_section(runs, replays)
    text = "\n".join(lines) + "\n"
    if args.out:
        (ROOT / args.out).write_text(text, encoding="utf-8")
        print(f"wrote {args.out}")
    else:
        print(text)


if __name__ == "__main__":
    main()
