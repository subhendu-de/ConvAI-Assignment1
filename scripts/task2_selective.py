"""Checklist SM-14 and SM-15: the selective understand step (the step-by-step prompt only for messages that look
complex), on the frozen test plan and on two sets of unseen turns.

    python scripts/task2_selective.py [--out docs/task2_selective.md]

Every logged output is checked again with the final code checks (Understander.interpret(), no model call), so every
row is judged by the same checks:
1. The frozen test plan (146 labelled turns): the Task 2 runs of the v2 few-shot prompt and of the v2 few-shot +
   step-by-step prompt, the selective rule applied to those two logged outputs (simulated), and the final understand
   step, run (logs/task2_nlu_selective.jsonl).
2. The first unseen set (tests/unseen_nlu_turns.json, 44 turns): the same, from logs/unseen_nlu_runs.jsonl. Its
   failures were looked at when the SM-13 to SM-15 changes were made, so for them it is development data.
3. The second unseen set (tests/unseen_nlu_turns_2.json, 51 turns), written before those changes and run twice: on
   the code as submitted (logs/unseen2_nlu_before.jsonl) and on the final code (logs/unseen2_nlu_after.jsonl), each
   as logged at run time. The before run's outputs checked with the final checks are shown apart, computed after the
   final run; nothing was chosen with them (checklist SM-16).
The rule (servicemate.nlu.looks_complex()) was written for Task 2's offline comparison before any per-turn result of
it was computed, and the final understand step uses it unchanged; it reads only the resident's message.
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from task2_report import HARDER, mcnemar, nlu_items, nlu_rows, table, wilson  # noqa: E402

from servicemate.evaluation import score_turn  # noqa: E402
from servicemate.nlu import looks_complex  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
FIRST_UNSEEN = ("tests/unseen_nlu_turns.json", "logs/unseen_nlu_runs.jsonl")
SECOND_UNSEEN = ("tests/unseen_nlu_turns_2.json", "logs/unseen2_nlu_before.jsonl", "logs/unseen2_nlu_after.jsonl")
NAMES = {"few_shot": "v2 few-shot", "step_by_step": "v2 few-shot + step-by-step",
         "simulated": "selective, simulated (the rule picks one of the two outputs above)",
         "selective": "selective: the final understand step"}


def read(path: Path):
    with path.open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                yield json.loads(line)


def devices(path: Path) -> dict[str, str]:
    """tag -> the device the model ran on, from the run header before the tag's turns ('cpu' in the logs written
    before the header recorded it)."""
    out, device = {}, "cpu"
    for e in read(path):
        if e.get("event") == "run_header":
            device = (e.get("llm") or {}).get("device") or "cpu"
        elif e.get("event") == "nlu_eval":
            out.setdefault(e["tag"], device)
    return out


def rescored(items_file: str, log: str) -> dict[str, dict[str, dict]]:
    """tag -> item -> the turn's nlu_eval event, its checked output recomputed from the logged model replies with the
    final checks ('checked_s'), next to the score logged at run time ('checked_score')."""
    from task2_nlu_eval import checked_label, unseen_items
    from task2_report import _offline_understander

    from servicemate.event_log import Redactor

    seed = json.loads((ROOT / "test-data" / "data" / "seed_db.json").read_text(encoding="utf-8"))
    redact = Redactor([r["name"] for r in seed["residents"]]).obj
    items = {i.item_id: i for i in unseen_items(ROOT / items_file)}
    understander = _offline_understander(final=True)
    replies, out = defaultdict(list), defaultdict(dict)
    for e in read(ROOT / log):
        key = (e.get("tag"), e.get("item"))
        if e.get("event") == "llm_call" and e.get("stage") == "understand":
            replies[key].append(e["output"])
        if e.get("event") != "nlu_eval" or e.get("seed") is not None:
            continue
        item = items[e["item"]]
        outputs = replies[key][-e["attempts"]:]
        emails = re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", item.text)
        if len(emails) == 1:  # the log masks emails; put back the one the resident typed in this turn
            outputs = [o.replace("[EMAIL]", emails[0]) for o in outputs]
        result = understander.interpret(outputs, item.text, item.state(), item.now, item.facts)
        checked = redact(checked_label(result, result.issues))
        out[e["tag"]][e["item"]] = {**e, "text": item.text, "checked": checked,
                                    "checked_s": score_turn(e["gold"], checked, item.bookings())}
    return out


def cell(events: list[dict], key: str = "checked_s") -> str:
    right = sum(e[key]["turn_correct"] for e in events)
    if not events:
        return "-"
    lo, hi = wilson(right, len(events))
    return f"{right}/{len(events)} ({right / len(events):.3f} [{lo:.2f}-{hi:.2f}])"


def guessed(events: list[dict], key: str = "checked_s") -> str:
    """Slots filled although the gold lists them as missing (invented details), out of all gold missing details."""
    return f"{sum(e[key]['guessed'] for e in events)}/{sum(e[key]['miss_gold'] for e in events)}"


def cost(events: list[dict]) -> list[str]:
    lat = [e["latency_ms"] / 1000 for e in events]
    return [f"{statistics.median(lat):.1f} s", f"{statistics.mean(e['completion_tokens'] for e in events):.1f}"]


def pick(item_text: str, now, few: dict, sbs: dict, item_id: str) -> dict:
    return sbs[item_id] if looks_complex(item_text, now) else few[item_id]


def frozen_section() -> tuple[list[str], dict]:
    items = nlu_items()
    runs = nlu_rows(final=True)
    few, sbs, live = runs[("few_shot", None)], runs[("step_by_step", None)], runs.get(("selective", None), {})
    turns = sorted(set(few) & set(sbs))
    sim = {i: pick(items[i].text, items[i].now.date(), few, sbs, i) for i in turns}
    logs = ROOT / "logs"
    dev = {"few_shot": devices(logs / "task2_nlu_few_shot.jsonl").get("few_shot", "cpu"),
           "step_by_step": devices(logs / "task2_nlu_step_by_step.jsonl").get("step_by_step", "cpu"),
           "selective": devices(logs / "task2_nlu_selective.jsonl").get("selective", "cpu")
           if (logs / "task2_nlu_selective.jsonl").exists() else "-"}
    approaches = [("few_shot", few, dev["few_shot"]), ("step_by_step", sbs, dev["step_by_step"]),
                  ("simulated", sim, dev["few_shot"])] + ([("selective", live, dev["selective"])] if live else [])

    def subset(run: dict, name: str) -> list[dict]:
        return [run[i] for i in turns if i in run and (
            name == "all" or few[i]["subset"] == name or (name == "harder" and few[i]["subset"] in HARDER) or
            (name == "other" and few[i]["subset"] not in HARDER))]

    rows = [[NAMES[a], d] + [cell(subset(run, s)) for s in ("all", "missing_details", "multi_ask", "harder", "other")]
            + [guessed(subset(run, "all"))] + cost(subset(run, "all")) for a, run, d in approaches]
    out = ["## 1. The frozen test plan (146 labelled turns)", "",
           f"Turn accuracy (every field right) on the checked output, with 95% Wilson intervals. The two prompts' rows are "
           f"the Task 2 runs, checked again with the final checks; the simulated row takes, per turn, the output of the "
           f"prompt the rule picks; the last row is the final understand step, run on the final code. *Guessed*: slots "
           f"filled although the gold lists them as missing (invented details), out of all gold missing details. "
           f"Latency is per turn and depends on the device.", "",
           table(["Approach", "Device", "All turns", "Missing details", "More than one request",
                  "Harder (both)", "Other turns", "Guessed", "Latency p50", "Output tokens (mean)"], rows), ""]
    if live:
        pairs = []
        for other in ("few_shot", "step_by_step"):
            ref = {"few_shot": few, "step_by_step": sbs}[other]
            for name in ("all", "harder", "other"):
                ids = [i for i in turns if i in live and (name == "all" or (few[i]["subset"] in HARDER) == (name == "harder"))]
                b = sum(live[i]["checked_s"]["turn_correct"] and not ref[i]["checked_s"]["turn_correct"] for i in ids)
                c = sum(ref[i]["checked_s"]["turn_correct"] and not live[i]["checked_s"]["turn_correct"] for i in ids)
                pairs.append([f"final vs {NAMES[other]}", name, len(ids), b, c, f"{mcnemar(b, c):.2f}"])
        same = sum(live[i]["checked_s"]["turn_correct"] == sim[i]["checked_s"]["turn_correct"] for i in turns
                   if i in live)
        flagged = [i for i in turns if looks_complex(items[i].text, items[i].now.date())]
        harder = [i for i in turns if few[i]["subset"] in HARDER]
        wrong = [[i, live[i]["subset"], items[i].text[:80], "step-by-step" if i in flagged else "few-shot",
                  ", ".join(live[i]["checked_s"]["wrong_slots"]) or "the intents"]
                 for i in turns if i in live and live[i]["subset"] in HARDER and not live[i]["checked_s"]["turn_correct"]]
        out += [f"The rule sends {len(flagged)} of the {len(turns)} turns to the step-by-step prompt, "
                f"{len(set(flagged) & set(harder))} of the {len(harder)} harder turns (missing details or more than "
                f"one request). The final run and the simulation give the same verdict on {same} of {len(turns)} "
                f"turns.", "",
                table(["Comparison", "Turns", "n", "Only the final step right", "Only the other right",
                       "Exact McNemar p"], pairs), "",
                "**Harder turns the final understand step gets wrong**", "",
                table(["Turn", "Subset", "Message", "Prompt", "Wrong"], wrong) if wrong else "None.", ""]
    return out, {"few": few, "sbs": sbs, "live": live}


def first_unseen_section() -> list[str]:
    items_file, log = FIRST_UNSEEN
    if not (ROOT / log).exists():
        return []
    runs = rescored(items_file, log)
    few, sbs, live = runs.get("unseen_few_shot", {}), runs.get("unseen_step_by_step", {}), \
        runs.get("unseen_selective", {})
    turns = [i for i in few if i in sbs]
    sim = {i: pick(few[i]["text"], _day(few[i]), few, sbs, i) for i in turns}
    dev = devices(ROOT / log)
    subsets = ["all"] + sorted({few[i]["subset"] for i in turns})
    approaches = [("few_shot", few, dev.get("unseen_few_shot")), ("step_by_step", sbs, dev.get("unseen_step_by_step")),
                  ("simulated", sim, dev.get("unseen_few_shot"))] + \
        ([("selective", live, dev.get("unseen_selective"))] if live else [])
    rows = [[NAMES[a], d] + [cell([run[i] for i in turns if i in run and (s == "all" or run[i]["subset"] == s)])
                             for s in subsets] + [guessed([run[i] for i in turns if i in run])] +
            cost([run[i] for i in turns if i in run]) for a, run, d in approaches]
    wrong = [[i, live[i]["subset"], live[i]["text"][:80], ", ".join(live[i]["checked_s"]["wrong_slots"]) or
              "the intents"] for i in turns if i in live and not live[i]["checked_s"]["turn_correct"]]
    return ["## 2. The first unseen set (44 turns)", "",
            f"[`{items_file}`](../{items_file}), written after Task 7 in the format of the test plan's NLU items. Its "
            "results were looked at when the SM-13 to SM-15 changes were made (they showed the same kinds of failure "
            "as the frozen set), so for those changes it is development data, not a fair check; section 3 is.", "",
            table(["Approach", "Device"] + [s.replace("_", " ") for s in subsets] +
                  ["Guessed", "Latency p50", "Output tokens (mean)"], rows), "",
            "**Turns the final understand step gets wrong**", "",
            table(["Turn", "Subset", "Message", "Wrong"], wrong) if wrong else "None.", ""]


def _day(event: dict):
    from datetime import date

    return date.fromisoformat(event["session_date"][:10])


def second_unseen_section() -> list[str]:
    items_file, before_log, after_log = SECOND_UNSEEN
    if not (ROOT / before_log).exists() or not (ROOT / after_log).exists():
        return []
    before, after = rescored(items_file, before_log), rescored(items_file, after_log)
    old, live = before.get("few_shot", {}), after.get("selective", {})
    few, sbs = before.get("few_shot", {}), before.get("step_by_step", {})
    turns = [i for i in old if i in live]
    subsets = ["all", "missing_details", "follow_up", "multi_ask", "standard", "out_of_scope", "confirmation"]
    dev_before, dev_after = devices(ROOT / before_log), devices(ROOT / after_log)

    def row(name, run, key, device):
        evs = [run[i] for i in turns if i in run]
        return [name, device] + [cell([e for e in evs if s == "all" or e["subset"] == s], key) for s in subsets] + \
            [guessed(evs, key)] + cost(evs)

    head = ["Run", "Device"] + [s.replace("_", " ") for s in subsets] + ["Guessed", "Latency p50", "Output tokens (mean)"]
    main_rows = [row("Before: the understand step as submitted (v2 few-shot, the checks of then)", old, "checked_score",
                     dev_before.get("few_shot")),
                 row("After: the final understand step (selective, the final checks)", live, "checked_score",
                     dev_after.get("selective"))]
    sim = {i: pick(few[i]["text"], _day(few[i]), few, sbs, i) for i in turns if i in sbs}
    post_rows = [row(f"{NAMES['few_shot']}, final checks", few, "checked_s", dev_before.get("few_shot")),
                 row(f"{NAMES['step_by_step']}, final checks", sbs, "checked_s", dev_before.get("step_by_step")),
                 row("selective, simulated, final checks", sim, "checked_s", dev_before.get("few_shot"))]
    b = sum(live[i]["checked_score"]["turn_correct"] and not old[i]["checked_score"]["turn_correct"] for i in turns)
    c = sum(old[i]["checked_score"]["turn_correct"] and not live[i]["checked_score"]["turn_correct"] for i in turns)
    wrong = [[i, live[i]["subset"], live[i]["text"][:80],
              "step-by-step" if looks_complex(live[i]["text"], _day(live[i])) else "few-shot",
              ", ".join(live[i]["checked_score"]["wrong_slots"]) or "the intents"]
             for i in turns if not live[i]["checked_score"]["turn_correct"]]
    return ["## 3. The second unseen set (51 turns), written before the changes", "",
            f"[`{items_file}`](../{items_file}): new phrasings of the same kinds of turn, and follow-ups that answer "
            "ServiceMate's question for missing details (subset *follow up*), labelled before any SM-13 to SM-15 change "
            "and never used to tune or choose anything. It was run once on the code as submitted (before) and once on "
            "the final code (after), on the BITS Prayogshala GPU, greedy decoding, float32, no prefix cache. Turn "
            "accuracy on the checked output as logged at run time, with 95% Wilson intervals:", "",
            table(head, main_rows), "",
            f"After against before: {b} turns right only after, {c} right only before (exact McNemar p = "
            f"{mcnemar(b, c):.3f}).", "",
            "**After the final run, not used to choose anything**: the before run's outputs of both prompts checked with "
            "the final checks, and the rule's pick between them. On these turns the step-by-step prompt for every "
            "message would have done better than the selective step that was chosen on the frozen and first unseen "
            "sets (sections 1 and 2); choosing it now would tune on this set.", "",
            table(head, post_rows), "",
            "**Turns the final understand step gets wrong**", "",
            table(["Turn", "Subset", "Message", "Prompt", "Wrong"], wrong) if wrong else "None.", ""]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default="docs/task2_selective.md")
    args = parser.parse_args()
    frozen, _ = frozen_section()
    lines = ["# Selective step-by-step for the understand step (generated)", "",
             "Generated by `python scripts/task2_selective.py` from the understand-step logs; every logged output is "
             "checked again with the final checks (`Understander.interpret()`, no model call), so every row is judged "
             "the same way; do not edit by hand. Checklist SM-14 (aim: at least 85% of turns with more than one request "
             "right) and SM-15 (aim: at least 95% of turns with missing details right, no invented details).", "",
             "**The rule** (`servicemate.nlu.looks_complex()`, written for Task 2's offline comparison before any result "
             "of it was computed, and used unchanged by the final understand step): the step-by-step prompt "
             "([`prompts/nlu_prompt_complex.md`](../prompts/nlu_prompt_complex.md)) when the message names two or more "
             "kinds of request, makes a change conditional (if, otherwise, instead, ...), or is a short change request "
             "with no date, time or ID; the few-shot prompt ([`prompts/nlu_prompt.md`](../prompts/nlu_prompt.md)) "
             "otherwise. It reads only the message.", "",
             "**The final checks** (`servicemate/nlu.py`, checklist SM-13 to SM-15), on top of those of Task 2: a slot "
             "or a move's new slot the resident did not name is dropped even when the amenity is unknown; a complaint "
             "description that does not say what is wrong is dropped, and a category is kept only if the resident's "
             "words support it (OTHER when they support none); a booking named by its amenity keeps that as its "
             "reference, with the date its own clause gives; dates go to the requests in the order they were said when "
             "the model's do not match them; an FAQ question that no faq intent answers gets one; a guest count, memory "
             "question or rule exception the message gives no ground for is dropped; a request the model missed in a "
             "message that asks for it in so many words is taken from its verb.", ""]
    lines += frozen + first_unseen_section() + second_unseen_section()
    (ROOT / args.out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[:12]))


if __name__ == "__main__":
    main()
