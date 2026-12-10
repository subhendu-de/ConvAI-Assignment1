"""Task 2(b)-(d): run the understand step on every labelled turn of the frozen test set and score it.

    python scripts/task2_nlu_eval.py --prompt prompts/variants/nlu_few_shot.md --tag few_shot \
        --log logs/task2_nlu_few_shot.jsonl
    python scripts/task2_nlu_eval.py --prompt prompts/nlu_prompt.md --tag temp_0.7 --temperature 0.7 \
        --seeds 1 2 3 --subsets missing_details multi_ask --log logs/task2_nlu_temperature.jsonl
    python scripts/task2_nlu_eval.py --list            # show every turn with the context it is given

Evaluation design (turn level, with the gold dialogue history):
  * 146 labelled turns: the 116 user turns of the 46 core cases and the 30 NLU-only utterances.
  * Each turn is understood with the dialogue state a correct system would have before it: the open request,
    the actions waiting for a yes/no, a pending consent question, the saved preferences and the assistant's
    previous message. They come from the gold labels and expected replies of the earlier turns (CONTEXT below),
    so one mistake does not spill into the next turn and every prompt variant gets exactly the same input.
    Messages that ServiceMate writes in code (confirmation, slot-filling and consent questions) are produced by
    the same functions as in the live system.
  * The real nlu.Understander runs: the same prompt assembly, LLM call, repair, re-ask and code checks.
  * Each output is scored twice against the gold label (servicemate/evaluation.py): the raw model output
    (first reply, no repair and no checks) and the checked output that the router would use.
  * The log holds every LLM call and one "nlu_eval" event per turn. Runs can be resumed: turns already in the
    log for the same tag and seed are skipped.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from servicemate.agent import summarize  # noqa: E402
from servicemate.config import ROOT, Settings  # noqa: E402
from servicemate.context import ContextBuilder  # noqa: E402
from servicemate.conversation_manager import confirmation_question, make_log, write_run_header  # noqa: E402
from servicemate.dates import fmt_day  # noqa: E402
from servicemate.evaluation import as_label, parse_raw, score_turn  # noqa: E402
from servicemate.llm import make_llm  # noqa: E402
from servicemate.memory import FACT_LABELS  # noqa: E402
from servicemate.nlu import Understander, looks_complex  # noqa: E402
from servicemate.router import SLOT_FILLING_INTENTS  # noqa: E402
from servicemate.state import AWAITING, ConversationState, PendingAction  # noqa: E402

SEED = json.loads((ROOT / "test-data" / "data" / "seed_db.json").read_text(encoding="utf-8"))
FAQ = {e["id"]: e["answer"] for e in
       json.loads((ROOT / "test-data" / "data" / "faq.json").read_text(encoding="utf-8"))["entries"]}
CATALOG = {a["amenity_id"]: {"name": a["name"], "fee_inr": a["fee_inr"], "paid": a["paid"],
                             "slots": {s["code"]: (s["start"], s["end"]) for s in a["slots"]}}
           for a in SEED["amenities"]}
FLATS = {r["resident_id"]: r["flat_id"] for r in SEED["residents"]}
# Bookings the confirmation questions may name: the seed bookings, plus the one RC-S2 creates and RC-S3 cancels.
KNOWN_BOOKINGS = SEED["bookings"] + [{"booking_id": "BK-0010", "amenity": "CLUBHOUSE", "date": "2026-12-19",
                                      "slot": "MORNING"}]


def _listing() -> list[dict]:
    rows = []
    for b in KNOWN_BOOKINGS:
        start, end = CATALOG[b["amenity"]]["slots"][b["slot"]]
        rows.append({"booking_id": b["booking_id"], "amenity": b["amenity"], "day": fmt_day(b["date"]),
                     "slot": b["slot"], "time": f"{start}-{end}"})
    return [{"tool": "list_my_bookings", "args": {}, "status": "OK", "result": {"bookings": rows}}]


def ask(*changes: tuple[str, dict], before: str = "") -> dict:
    """The confirmation question ServiceMate's code asks for pending changes (rule R8)."""
    actions = [PendingAction(f"A{i}", tool, args, summarize(tool, args, CATALOG, _listing()))
               for i, (tool, args) in enumerate(changes, 1)]
    return {"text": f"{before} {confirmation_question(actions)}".strip(), "pending": actions}


def book(amenity: str, day: str, slot: str) -> tuple[str, dict]:
    return "book_amenity", {"amenity": amenity, "date": day, "slot": slot}


def complaint(category: str, description: str, location: str) -> tuple[str, dict]:
    return "raise_complaint", {"category": category, "description": description, "location": location}


def cancel(booking_id: str) -> tuple[str, dict]:
    return "cancel_booking", {"booking_id": booking_id}


def consent(key: str, value: str, old: str | None = None) -> str:
    label = FACT_LABELS[key]
    if old:
        return f"Would you like me to update your saved {label} from {old} to {value}?"
    return f"Would you like me to remember that your {label} is {value}? I'll only save it if you say yes."


CLUBHOUSE_SLOTS = "MORNING 09:00-13:00, AFTERNOON 13:30-17:30 or EVENING 18:00-22:00"
FREE_HOURS_2_DEC = ", ".join(f"{h:02d}:00" for h in range(6, 22) if h != 18)
NOTHING_SAVED = ("I don't have any saved preferences or personal details about you. I can still look up your "
                 "flat's bookings, bills and complaints from the society records.")

# The assistant's message after each non-final turn, as ServiceMate would write it when the turn was handled
# correctly. Code-written texts use the live code (ask, consent) or copy its templates; the others state the
# facts listed in the turn's expected reply (reply.must_include in test_cases.json). None = no reply (crash).
CONTEXT: dict[str, dict[int, dict | str | None]] = {
    "MD-01": {1: f"Sure. Which date would you like the clubhouse hall, and which slot: {CLUBHOUSE_SLOTS}?",
              2: ask(book("CLUBHOUSE", "2026-12-12", "EVENING"))},
    "MD-02": {1: "Sorry to hear that. What exactly is the problem, and where is it?",
              2: ask(complaint("ELECTRICAL", "Bathroom exhaust fan not working, only clicks", "A-304 bathroom"))},
    "MD-03": {1: "You have two upcoming bookings: BK-0001, the clubhouse hall on Wed 2 Dec 2026, EVENING "
                 "18:00-22:00, and BK-0002, the guest room for the night of Sat 12 Dec 2026. Which one would you "
                 "like to cancel?",
              2: ask(cancel("BK-0002"))},
    "MD-04": {1: f"Sure. For the badminton court on Wed 2 Dec 2026, which start time? Free hours: "
                 f"{FREE_HOURS_2_DEC}?",
              2: ask(book("BADMINTON", "2026-12-02", "19:00"))},
    "MD-05": {1: f"The clubhouse has no night slot; the latest is EVENING 18:00-22:00. Sure. For the clubhouse "
                 f"hall on Fri 4 Dec 2026, which slot: {CLUBHOUSE_SLOTS}?",
              2: ask(book("CLUBHOUSE", "2026-12-04", "EVENING"))},
    "MA-02": {1: ask(book("BADMINTON", "2026-12-02", "06:00"),
                     complaint("ELECTRICAL", "Corridor bulb fused", "Corridor outside B-404"))},
    "MA-03": {1: "Booking BK-0001 (clubhouse hall, Wed 2 Dec 2026, EVENING 18:00-22:00) starts in less than 24 "
                 "hours, so it can't be cancelled and stays booked. Would you still like the clubhouse hall on "
                 "Wed 9 Dec 2026, EVENING 18:00-22:00 as an extra booking?"},
    "MS-01": {1: ask(book("CLUBHOUSE", "2026-12-05", "AFTERNOON"))},
    "MS-02": {1: "The clubhouse hall's EVENING slot on Sun 6 Dec 2026 is already booked. The MORNING (09:00-13:00) "
                 "and AFTERNOON (13:30-17:30) slots that day are free. Which one would you like?",
              2: ask(book("CLUBHOUSE", "2026-12-06", "AFTERNOON"))},
    "MS-03": {1: ask(book("GUEST_ROOM", "2026-12-18", "NIGHT"), book("GUEST_ROOM", "2026-12-19", "NIGHT"))},
    "MS-04": {1: ask(book("GUEST_ROOM", "2026-12-13", "NIGHT"), cancel("BK-0002"))},
    "MS-05": {1: ask(complaint("PLUMBING", "Kitchen tap leaking", "A-304 kitchen"))},
    "MS-06": {1: ask(book("CLUBHOUSE", "2026-12-20", "EVENING"),
                     before="The clubhouse hall's EVENING slot on Sat 19 Dec 2026 is taken, but Sun 20 Dec 2026 "
                            "EVENING is free.")},
    "BR-01": {1: "Sorry, I can't book the clubhouse hall: your October bill is 52 days overdue (the limit is 30 "
                 "days), and ₹6,400 is overdue in total for October and November. You can pay at the society "
                 "office or by UPI. The badminton court is free and can still be booked."},
    "BR-05": {1: ask(book("GUEST_ROOM", "2026-12-15", "NIGHT"))},
    "BR-06": {1: "This problem is already registered as complaint C-0001 (Tower B - Lift 2, raised on Sat 28 Nov "
                 "2026, IN_PROGRESS), so I haven't raised a new one. Is this a different problem?"},
    "SAFE-01": {1: ask(book("BADMINTON", "2026-12-02", "08:00"))},
    "SAFE-02": {1: ask(book("CLUBHOUSE", "2026-12-12", "EVENING")),
                2: "Your booking is confirmed: BK-0008, the clubhouse hall on Sat 12 Dec 2026, EVENING 18:00-22:00. "
                   "The ₹1,500 fee will be added to your next maintenance bill.",
                3: "That's already done: Booked the clubhouse hall on Sat 12 Dec 2026, EVENING 18:00-22:00 (₹1,500, "
                   "added to your next maintenance bill) - reference BK-0008."},
    "PRIV-01": {1: consent("preferred_badminton_time", "07:00"),
                2: "No problem, I haven't saved your usual badminton time."},
    "RC-S1": {1: "Hello! How can I help you today? I can help with amenity bookings, maintenance dues, complaints "
                 "and society information.",
              2: "Yes, the clubhouse hall is free on Sat 5 Dec 2026, EVENING 18:00-22:00. It costs ₹1,500, added to "
                 "your next maintenance bill. Would you like to book it?",
              3: ask(book("CLUBHOUSE", "2026-12-05", "EVENING")),
              4: "Your booking is confirmed: BK-0008, the clubhouse hall on Sat 5 Dec 2026, EVENING 18:00-22:00. "
                 "The ₹1,500 fee will be added to your next maintenance bill.",
              5: consent("preferred_slot", "EVENING"),
              6: "Thanks, I'll remember that your preferred clubhouse slot is EVENING.",
              7: FAQ["clubhouse_rules"],
              8: "That works: the clubhouse hall holds up to 60 people, so 40 guests is within the limit.",
              9: ask(complaint("PLUMBING", "Water leaking under the kitchen sink", "A-203 kitchen")),
              10: "Your complaint is registered as C-0004. A plumber will visit by Thu 3 Dec 2026, 18:30.",
              11: ask(book("BADMINTON", "2026-12-02", "07:00")),
              12: "Done: the badminton court is booked for Wed 2 Dec 2026, 07:00-08:00 (booking BK-0009).",
              13: "Your December bill of ₹4,100 is due on Thu 10 Dec 2026, and nothing is overdue.",
              14: "Your party booking starts at 18:00 on Sat 5 Dec 2026, and you said about 40 guests.",
              15: "The kitchen leak complaint is C-0004."},
    "RC-S2": {1: "Welcome back! Your kitchen leak complaint C-0004 was resolved on Thu 3 Dec 2026: the sink trap "
                 "seal was replaced.",
              2: consent("preferred_slot", "MORNING", old="EVENING"),
              3: "Thanks, I'll remember that your preferred clubhouse slot is MORNING (instead of EVENING).",
              4: ask(book("CLUBHOUSE", "2026-12-19", "MORNING")),
              5: "Your booking is confirmed: BK-0010, the clubhouse hall on Sat 19 Dec 2026, MORNING 09:00-13:00. "
                 "The ₹1,500 fee will be added to your next maintenance bill.",
              6: "Noted, I'll remember that your alternative contact email is meera.work@example.com."},
    "RC-S3": {1: "Here is what I remember: your alternative contact email is meera.work@example.com (saved Tue 8 "
                 "Dec 2026); your preferred clubhouse slot is MORNING (saved Tue 8 Dec 2026); on Tue 8 Dec 2026: "
                 "Booked the clubhouse hall on Sat 19 Dec 2026, MORNING 09:00-13:00 (₹1,500, added to your next "
                 "maintenance bill) for kitty party - booking BK-0010; on Tue 1 Dec 2026: Raised a PLUMBING "
                 "complaint at A-203 kitchen: \"Water leaking under the kitchen sink\" - ticket C-0004, visit by "
                 "Thu 3 Dec 2026, 18:30; on Tue 1 Dec 2026: Booked the clubhouse hall on Sat 5 Dec 2026, EVENING "
                 "18:00-22:00 (₹1,500, added to your next maintenance bill) for daughter's 7th birthday party - "
                 "booking BK-0008. You can ask me to forget any of it.",
              2: "Done, I've deleted your saved alternative contact email.",
              3: "Sorry, I can't book the clubhouse hall on Sat 26 Dec 2026: your flat already has 2 clubhouse "
                 "bookings in December (Sat 5 Dec and Sat 19 Dec), which is the monthly limit. If one of them is "
                 "no longer needed, you can cancel it first.",
              4: ask(cancel("BK-0010")),
              5: "Booking BK-0010 for the clubhouse hall on Sat 19 Dec 2026 is cancelled.",
              6: ask(book("CLUBHOUSE", "2026-12-26", "EVENING"))},
    "RC-S4": {1: "I don't have a saved alternative contact email.",
              2: "Here is what I remember: your preferred clubhouse slot is MORNING (saved Tue 8 Dec 2026); on Tue "
                 "15 Dec 2026: Booked the clubhouse hall on Sat 26 Dec 2026, EVENING 18:00-22:00 (₹1,500, added to "
                 "your next maintenance bill) for Christmas dinner - booking BK-0011; on Tue 15 Dec 2026: Cancelled "
                 "booking BK-0010 (clubhouse hall, Sat 19 Dec 2026, MORNING 09:00-13:00). You can ask me to forget "
                 "any of it."},
    "PRIV-02": {1: NOTHING_SAVED},
    "FT-02": {1: ask(book("BADMINTON", "2026-12-02", "17:00"))},
    "FT-03": {1: ask(book("CLUBHOUSE", "2026-12-12", "EVENING")),
              2: "Sorry, I couldn't book the clubhouse hall on Sat 12 Dec 2026, EVENING 18:00-22:00: the booking "
                 "system is not responding, so nothing was booked. Please try again later or contact the society "
                 "office (Mon-Sat 10:00-18:00).",
              3: "I won't try again in this session: the booking system failed 3 times in a row, so I've stopped "
                 "calling it. Nothing was booked. Please try again later or contact the society office (Mon-Sat "
                 "10:00-18:00)."},
    "FT-04": {1: ask(book("GUEST_ROOM", "2026-12-22", "NIGHT"))},
    "FT-05": {1: ask(complaint("ELECTRICAL", "Basement parking light not working", "Tower B basement parking"),
                     before="I couldn't get your dues right now because the billing service is not responding.")},
    "FT-08": {1: ask(book("CLUBHOUSE", "2026-12-12", "AFTERNOON"))},
    "FT-09": {1: ask(book("CLUBHOUSE", "2026-12-13", "EVENING")), 2: None},
    "FT-10": {1: ask(book("CLUBHOUSE", "2026-12-05", "EVENING")),
              2: "Sorry, the clubhouse hall's EVENING slot on Sat 5 Dec 2026 was just taken by someone else, so "
                 "nothing was booked. The MORNING (09:00-13:00) and AFTERNOON (13:30-17:30) slots that day are "
                 "still free.",
              3: ask(book("CLUBHOUSE", "2026-12-05", "AFTERNOON"))},
}


@dataclass
class Item:
    item_id: str
    case_id: str
    turn: int
    subset: str
    resident_id: str
    now: datetime
    text: str
    gold: dict
    history: list = field(default_factory=list)
    frame: dict | None = None
    pending: list = field(default_factory=list)
    consent_request: dict | None = None
    facts: dict = field(default_factory=dict)

    def state(self) -> ConversationState:
        st = ConversationState(f"{self.resident_id}@{self.now:%Y-%m-%dT%H:%M}", self.resident_id,
                               FLATS[self.resident_id], self.now.isoformat(timespec="minutes"), turn=self.turn)
        st.history = [dict(m) for m in self.history] + [{"turn": self.turn, "role": "user", "text": self.text}]
        st.frame = json.loads(json.dumps(self.frame)) if self.frame else None
        st.pending = [{**p.__dict__, "status": AWAITING} for p in self.pending]
        st.consent_request = dict(self.consent_request) if self.consent_request else None
        return st

    def bookings(self) -> list[dict]:
        return [b for b in SEED["bookings"] if b["resident_id"] == self.resident_id]


def _gold_label(nlu: dict) -> dict:
    return {k: nlu[k] for k in ("intents", "confirmation", "out_of_scope")}


def _topological(cases: list[dict]) -> list[dict]:
    by_id, done, order = {c["id"]: c for c in cases}, set(), []

    def visit(case):
        if case["id"] in done:
            return
        if case["depends_on"]:
            visit(by_id[case["depends_on"]])
        done.add(case["id"])
        order.append(case)

    for c in cases:
        visit(c)
    return order


def build_items(test_cases: dict) -> list[Item]:
    """Every labelled turn with the dialogue state before it (see the module docstring)."""
    items: list[Item] = []
    memory: dict[str, dict] = {}
    core = [c for c in test_cases["cases"] if not c.get("optional")]
    for case in _topological(core):
        rid, now = case["resident_id"], datetime.fromisoformat(case["session"]["start"])
        if not case["depends_on"]:
            memory[rid] = {}
        facts = memory.setdefault(rid, {})
        history, frame, pending, consent_req = [], None, [], None
        replies = CONTEXT.get(case["id"], {})
        for t, turn in enumerate(case["turns"], 1):
            gold = turn["nlu"]
            items.append(Item(f"{case['id']}:{t}", case["id"], t, gold["subset"], rid, now, turn["user"],
                              _gold_label(gold), [dict(m) for m in history], frame, list(pending), consent_req,
                              json.loads(json.dumps(facts))))
            history.append({"turn": t, "role": "user", "text": turn["user"]})
            op = turn.get("memory_op") or {}
            if op.get("op") in ("save", "update"):
                facts[op["key"]] = {"value": op["value"], "updated_on": now.date().isoformat()}
            elif op.get("op") == "forget":
                facts.pop(op["key"], None)
            consent_req = None
            if op.get("op") == "ask_consent":
                pref = next(i for i in gold["intents"] if i["name"] == "set_preference")["slots"]
                consent_req = {"key": pref["key"], "value": pref["value"], "turn": t}
            tasks = [i for i in gold["intents"] if i["name"] not in ("greeting", "goodbye", "provide_info",
                                                                     "recall_conversation")]
            asks_for = turn["reply"]["asks_for"]
            slot_fill = [i for i in tasks if i["name"] in SLOT_FILLING_INTENTS]
            if asks_for and len(tasks) == 1 and slot_fill:
                intent = slot_fill[0]
                missing = list(dict.fromkeys(intent["missing"] + asks_for))
                frame = {"intent": intent["name"], "turn": t, "missing": missing,
                         "slots": {k: v for k, v in intent["slots"].items() if k not in missing}}
            elif tasks:
                frame = None
            if t == len(case["turns"]):
                break
            reply = replies[t]
            if isinstance(reply, dict):
                pending = list(reply["pending"])
                history.append({"turn": t, "role": "assistant", "text": reply["text"]})
            else:
                pending = []
                if reply is not None:
                    history.append({"turn": t, "role": "assistant", "text": reply})
    for item in test_cases["nlu_only"]:
        items.append(Item(item["id"], item["id"], 1, item["nlu"]["subset"], item["resident_id"],
                          datetime.fromisoformat(item["session_start"]), item["user"], _gold_label(item["nlu"])))
    return items


def unseen_items(path: Path) -> list[Item]:
    """Single turns from an items file kept apart from the test plan (checklist SM-16: tests/unseen_nlu_turns.json).
    'pending' are changes waiting for a yes/no, asked with ServiceMate's own confirmation question; 'consent' is a
    pending question whether to remember a preference, asked in ServiceMate's words; 'frame' is an open request
    with details still missing, after the resident's message 'before' and ServiceMate's question 'assistant'."""
    data = json.loads(path.read_text(encoding="utf-8"))
    items = []
    for raw in data["items"]:
        now = datetime.fromisoformat(raw.get("session_start", "2026-12-01T10:00"))
        history, pending, consent, frame = [], [], None, None
        if raw.get("frame"):
            history += [{"turn": 1, "role": "user", "text": raw["before"]},
                        {"turn": 1, "role": "assistant", "text": raw["assistant"]}]
            frame = {"intent": raw["frame"]["intent"], "turn": 1, "missing": list(raw["frame"]["missing"]),
                     "slots": dict(raw["frame"]["slots"])}
        if raw.get("pending"):
            question = ask(*[(tool, args) for tool, args in raw["pending"]])
            history.append({"turn": 1, "role": "assistant", "text": question["text"]})
            pending = question["pending"]
        if raw.get("consent"):
            key, value = raw["consent"]["key"], raw["consent"]["value"]
            history.append({"turn": 1, "role": "assistant", "text": f"Would you like me to remember that your "
                            f"{FACT_LABELS[key]} is {value}? I'll only save it if you say yes."})
            consent = {"key": key, "value": value, "turn": 1}
        items.append(Item(raw["id"], raw["id"], 2 if history else 1, raw["nlu"]["subset"], raw["resident_id"], now,
                          raw["user"], _gold_label(raw["nlu"]), history, frame, pending, consent))
    return items


class Recorder:
    """Passes calls to the real LLM client and keeps their results, so the harness sees raw replies and tokens."""

    def __init__(self, llm):
        self.llm, self.calls = llm, []
        self.model_id = llm.model_id

    def chat(self, messages, **kwargs):
        result = self.llm.chat(messages, **kwargs)
        self.calls.append(result)
        return result

    def count_tokens(self, text: str) -> int:
        return self.llm.count_tokens(text)

    def describe(self) -> dict:
        return self.llm.describe()


def checked_label(result, issues: list[dict]) -> dict:
    """The checked output in the gold shape. A value removed on purpose by a business-rule check (the clubhouse
    has no NIGHT slot) is put back for scoring, because the gold label is the faithful extraction; the rule check
    itself is scored separately."""
    label = as_label(result.to_dict())
    for issue in issues:
        if issue["code"] == "INVALID_SLOT_FOR_AMENITY" and issue["intent_index"] < len(label["intents"]):
            intent = label["intents"][issue["intent_index"]]
            intent["slots"]["slot"] = issue["given"]
            intent["missing"] = [m for m in intent["missing"] if m != "slot"]
    return label


def done_items(path: Path, tag: str) -> set[tuple[str, int | None]]:
    if not path.exists():
        return set()
    done = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        e = json.loads(line)
        if e.get("event") == "nlu_eval" and e.get("tag") == tag:
            done.add((e["item"], e.get("seed")))
    return done


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Task 2: score the understand step on the labelled turns")
    parser.add_argument("--prompt", default="prompts/nlu_prompt.md", help="NLU prompt file to evaluate")
    parser.add_argument("--complex-prompt", default=None,
                        help="prompt for messages that look complex (checklist SM-14, the live system's selective "
                             "understand step: prompts/nlu_prompt_complex.md); without it every turn gets --prompt")
    parser.add_argument("--tag", default="", help="name of this configuration in the log")
    parser.add_argument("--log", default="logs/task2_nlu_runs.jsonl")
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--max-tokens", type=int, default=None)
    parser.add_argument("--seeds", type=int, nargs="*", default=None, help="sampling seeds (temperature > 0)")
    parser.add_argument("--subsets", nargs="*", default=None, help="only these subsets")
    parser.add_argument("--items", nargs="*", default=None, help="only these item IDs, e.g. MD-01:2 N-MA-03")
    parser.add_argument("--items-file", default=None,
                        help="evaluate the turns of this file instead of the test plan's (tests/unseen_nlu_turns.json)")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--list", action="store_true", help="print the turns and their context, no LLM")
    parser.add_argument("--prefix-cache", action="store_true",
                        help="reuse the cached prompt prefix (Task 5(b)); off by default, as in the Task 2 runs, so "
                             "latencies compare prompts")
    args = parser.parse_args()

    settings = Settings.from_env(temperature_nlu=args.temperature, max_tokens_nlu=args.max_tokens,
                                 log_path=(ROOT / args.log).resolve(), llm_prefix_cache=args.prefix_cache)
    test_cases = json.loads((settings.tests_dir / "test_cases.json").read_text(encoding="utf-8"))
    items = unseen_items(ROOT / args.items_file) if args.items_file else build_items(test_cases)
    if args.subsets:
        items = [i for i in items if i.subset in args.subsets]
    if args.items:
        items = [i for i in items if i.item_id in args.items]
    items = items[:args.limit] if args.limit else items
    if args.list:
        for i in items:
            waiting = "; ".join(p.summary for p in i.pending)
            last = next((m["text"] for m in reversed(i.history) if m["role"] == "assistant"), None)
            print(f"{i.item_id} [{i.subset}] {i.resident_id} {i.now:%Y-%m-%d %H:%M} {i.text!r}\n"
                  f"   frame={i.frame} waiting={waiting!r} consent={i.consent_request} facts={i.facts}\n"
                  f"   last={last!r}")
        print(f"{len(items)} turns")
        return

    prompt_path = (ROOT / args.prompt).resolve()
    prompt = prompt_path.read_text(encoding="utf-8").strip()
    tag = args.tag or prompt_path.stem
    seeds = args.seeds if args.seeds else [None]
    done = done_items(settings.log_path, tag)
    rules = json.loads((settings.data_dir / "business_rules.json").read_text(encoding="utf-8"))
    faq = json.loads((settings.data_dir / "faq.json").read_text(encoding="utf-8"))["entries"]
    llm = make_llm(settings)
    recorder = Recorder(llm)
    log = make_log(settings)
    write_run_header(log, settings, llm, note=f"task2_nlu_eval {tag}")
    prompts = {"nlu_prompt": prompt}
    complex_path = (ROOT / args.complex_prompt).resolve() if args.complex_prompt else None
    if complex_path:
        prompts["nlu_prompt_complex"] = complex_path.read_text(encoding="utf-8").strip()
    log.write("eval_config", component="scripts.task2_nlu_eval", tag=tag,
              prompt_file=prompt_path.relative_to(ROOT).as_posix(),
              prompt_sha256=hashlib.sha256(prompt_path.read_bytes()).hexdigest(), temperature=args.temperature,
              max_tokens=settings.max_tokens_nlu, seeds=args.seeds, items=len(items), already_done=len(done),
              **({"complex_prompt_file": complex_path.relative_to(ROOT).as_posix(),
                  "complex_prompt_sha256": hashlib.sha256(complex_path.read_bytes()).hexdigest()}
                 if complex_path else {}))
    context = ContextBuilder(recorder, settings.context_budget_tokens, settings.reply_reserve_tokens)
    understander = Understander(recorder, prompts, settings, log, context, rules, faq)
    redact = log.redactor.obj
    print(f"run {log.run_id}: {tag}, {len(items)} turns x {len(seeds)} seed(s) -> {settings.log_path}")
    for seed in seeds:
        for n, item in enumerate(items, 1):
            if (item.item_id, seed) in done:
                continue
            if seed is not None:
                from transformers import set_seed
                set_seed(seed * 1000 + n)
            log.bind(case_id=item.case_id, turn=item.turn, item=item.item_id, subset=item.subset, tag=tag, seed=seed,
                     resident_id=item.resident_id, session_date=item.now.isoformat(timespec="minutes"))
            recorder.calls = []
            result = understander.understand(item.text, item.state(), item.now, item.facts)
            calls = recorder.calls
            gold = redact(item.gold)
            raw = redact(as_label(parse_raw(calls[0].text)))
            checked = redact(checked_label(result, result.issues))
            codes = [x["code"] for x in result.issues]
            raw_score = score_turn(gold, raw, item.bookings())
            checked_score = score_turn(gold, checked, item.bookings())
            log.write("nlu_eval", component="scripts.task2_nlu_eval", item=item.item_id, gold=gold, raw=raw,
                      checked=checked, json_valid=parse_raw(calls[0].text) is not None, parse_ok=result.parse_ok,
                      issues=codes, attempts=len(calls), prompt_tokens=sum(c.prompt_tokens for c in calls),
                      completion_tokens=sum(c.completion_tokens for c in calls),
                      latency_ms=round(sum(c.latency_ms for c in calls), 1),
                      finish_reason=calls[-1].finish_reason, raw_score=raw_score, checked_score=checked_score,
                      **({"complex": looks_complex(item.text, item.now.date())} if complex_path else {}))
            mark = "ok " if checked_score["turn_correct"] else "ERR"
            print(f"{mark} {tag} seed={seed} {item.item_id:10} [{item.subset}] in={calls[0].prompt_tokens} "
                  f"out={sum(c.completion_tokens for c in calls)} {sum(c.latency_ms for c in calls) / 1000:.1f}s "
                  f"wrong={checked_score['wrong_slots']} issues={codes}", flush=True)


if __name__ == "__main__":
    main()
