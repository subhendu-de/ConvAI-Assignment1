"""Understand step of the agent lifecycle.

1. The LLM turns the resident's message into JSON: intents with slots, missing details, confirmation, out_of_scope.
2. Code checks that output before anything uses it:
   * format  - valid JSON, known intents and slots, values inside their enums or formats (booking and ticket
     IDs, preference values), no placeholder values ("none", "unknown"), no duplicate intents;
   * grounding - every date and time must be something the resident said (or the open request / recent
     conversation contains). Dates are re-resolved in code because small models get weekday arithmetic wrong;
   * business rules that need no tool - the clubhouse has no NIGHT slot, only the guest room has nights, no
     dates in the past or beyond the booking window.
3. Recovery, cheapest first: structural JSON slips are repaired in code; unparseable JSON is sent back once with
   the parser error; if it fails again the resident is asked to rephrase. Invalid values are dropped and listed
   as missing, so the slot-filling workflow asks for them. Intents that only echo the action being confirmed
   are dropped.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta

from .context import Part
from .dates import find_dates, find_times, fmt_day
from .memory import SENSITIVE_KEYS
from .state import AWAITING

INTENT_SLOTS = {
    "book_amenity": (("amenity", "date", "slot"), ("nights", "purpose")),
    "check_availability": (("amenity", "date"), ("slot", "purpose")),
    "cancel_booking": (("booking_ref",), ()),
    "reschedule_booking": (("booking_ref", "new_date"), ("new_slot",)),
    "list_bookings": ((), ("amenity",)),
    "check_dues": ((), ()),
    "raise_complaint": (("category", "description"), ("location",)),
    "complaint_status": ((), ("ticket_id", "hint")),
    "faq": (("topic",), ()),
    "set_preference": (("key", "value"), ()),
    "forget_fact": (("key",), ()),
    "recall_memory": ((), ("key",)),
    "recall_conversation": (("items",), ()),
    "provide_info": ((), ("guest_count",)),
    "policy_exception": (("request",), ()),
    "greeting": ((), ()),
    "goodbye": ((), ()),
}
MEMORY_KEYS = ("preferred_slot", "preferred_badminton_time", "alt_contact_email")
MEMORY_KEY_WORDS = {"preferred_slot": ("slot", "morning", "afternoon", "evening", "usual", "prefer"),
                    "preferred_badminton_time": ("badminton", "court", "play"),
                    "alt_contact_email": ("email", "e-mail", "mail", "contact")}
AMENITY_WORDS = [("guest room", "GUEST_ROOM"), ("guestroom", "GUEST_ROOM"), ("guest_room", "GUEST_ROOM"),
                 ("badminton", "BADMINTON"), ("court", "BADMINTON"), ("clubhouse", "CLUBHOUSE"),
                 ("club house", "CLUBHOUSE"), ("party hall", "CLUBHOUSE"), ("hall", "CLUBHOUSE")]
SLOT_WORDS = {"morning": "MORNING", "afternoon": "AFTERNOON", "evening": "EVENING", "night": "NIGHT",
              "tonight": "EVENING"}
CLUBHOUSE_SLOTS = ("MORNING", "AFTERNOON", "EVENING")
DATE_KEYS = ("date", "new_date")
CATEGORY_WORDS = {
    "PLUMBING": ("plumb", "water", "leak", "tap", "pipe", "drain", "sink", "toilet", "flush", "geyser"),
    "ELECTRICAL": ("electric", "light", "bulb", "fan", "socket", "switch", "power", "wiring", "fuse"),
    "LIFT": ("lift", "elevator"),
    "SECURITY": ("security", "guard", "theft", "stolen", "gate", "intruder", "cctv"),
    "HOUSEKEEPING": ("clean", "garbage", "trash", "sweep", "dirty", "dust", "housekeeping", "waste"),
    "NOISE": ("noise", "noisy", "loud", "music"),
    "PARKING": ("parking", "car", "vehicle", "bike"),
}
PLACEHOLDERS = {"none", "null", "n/a", "na", "unknown", "general", "not specified", "unspecified", "not given",
                "not mentioned", "tbd", "-", "?"}
# A complaint description must say what is wrong: one that has no word left once these are removed ("something is
# broken in my flat", "plumbing complaint", "a problem in my bathroom") is too vague to raise (checklist SM-15).
VAGUE_WORDS = {
    # function words
    "a", "an", "the", "my", "our", "is", "are", "was", "were", "be", "been", "in", "on", "at", "of", "for", "to",
    "and", "or", "with", "it", "its", "this", "that", "there", "theres", "here", "i", "we", "me", "us", "you", "some",
    "any", "has", "have", "had", "can", "could", "would", "will", "just", "very", "so", "also", "again", "from", "by",
    "about", "as", "into", "near", "inside", "please", "much", "really", "s", "re", "ve", "m", "d",
    # what any complaint says
    "something", "anything", "thing", "things", "problem", "problems", "issue", "issues", "complaint", "complaints",
    "complain", "broken", "fix", "repair", "help", "someone", "somebody", "anyone", "come", "look", "check", "send",
    "need", "want", "new", "wrong", "trouble", "raise", "report", "file", "register", "log", "urgent", "attend",
    # where it is (the location is a separate slot)
    "flat", "home", "house", "apartment", "room", "bathroom", "kitchen", "bedroom", "hall", "hallway", "corridor",
    "balcony", "area", "floor", "building", "tower", "block", "society", "place",
    # the category names themselves
    "plumbing", "electrical", "housekeeping", "security", "noise", "parking", "lift", "other", "maintenance"}
# Intents that need the message to ask for them: a label the model gives without these words is a guess.
INTENT_WORDS = {
    "recall_memory": ("remember", "know about", "saved", "stored", "store", "on file", "have my", "have on",
                      "forget", "prefer", "usual", "about me", "email", "slot", "badminton time"),
    "policy_exception": ("exception", "waive", "waiver", "as paid", "mark", "despite", "anyway", "bend", "override",
                         "ignore", "remove", "excuse", "just this once", "let me book", "allow me", "special"),
}
# FAQ questions the understand step must not miss (checklist SM-14): a clause that asks something and names a topic
# (first words) and what about it (second words) is a question for that FAQ entry; the third words alone suffice.
FAQ_TERMS = {
    "gym_timings": (("gym",), ("time", "timing", "hour", "open", "close", "closing", "when"), ()),
    "garbage_collection": (("garbage", "trash", "rubbish", "waste"), ("collect", "pick", "pickup", "time", "when"), ()),
    "payment_methods": (("pay", "payment"), ("how", "where", "way", "method", "upi"), ()),
    "clubhouse_rules": (("clubhouse", "club house", "party hall"),
                        ("fee", "cost", "price", "charge", "rate", "how much", "capacity", "how many", "hold",
                         "rule", "timing"), ()),
    "guest_room_rules": (("guest room", "guestroom"),
                         ("fee", "cost", "price", "charge", "rate", "how much", "per night", "rule"),
                         ("check-in", "checkin", "check-out", "checkout", "check in time", "check out time")),
    "badminton_rules": (("badminton", "court"), ("fee", "cost", "price", "charge", "how much", "rule", "how do i book",
                                                 "how to book", "how far ahead"), ()),
    "cancellation_policy": (("cancel",), ("rule", "policy", "policies", "until when", "how late", "deadline",
                                          "cut-off", "cutoff"), ()),
    "dues_and_bookings": (("due", "dues", "unpaid", "pending", "overdue"), ("can i book", "allowed to book",
                                                                            "still book"), ()),
    "office_and_emergency": (("office", "emergency", "intercom"), ("hour", "time", "timing", "open", "close",
                                                                   "closing", "number", "who"), ()),
    "visitor_parking": (("visitor", "guests"), ("park",), ()),
    "pets_policy": (("pet", "dog", "cat"), ("allow", "rule", "policy", "can i", "bring", "permitted"), ()),
    "move_in_out": (("move in", "move out", "moving in", "moving out"), ("how", "rule", "process", "noc"), ()),
    "complaint_response_times": (("complaint",), ("how fast", "how long", "how quickly", "how soon", "response time",
                                                  "handled", "attended"), ()),
}
QUESTION = re.compile(r"\?|^\W*(?:also\W+)?(?:what|whats|what's|how|when|where|which|who|why|is|are|can|do|does)\b|"
                      r"\b(?:tell me|remind me|let me know|explain|i want to know|i'd like to know)\b", re.I)
# A message the model returned no request for, although it asks for one in so many words (N-MD-04 "I want to
# cancel."): the request is taken from the verb, with its details left to the slot-filling questions.
REQUEST_VERBS = (("reschedule_booking", r"\b(?:reschedule|postpone|move|shift)\b"),
                 ("cancel_booking", r"\bcancel\w*\b"),
                 ("raise_complaint", r"\b(?:complain\w*|report a problem)\b"),
                 ("book_amenity", r"\b(?:book|reserve)\b"))
NEGATED = re.compile(r"\b(?:not|don't|dont|do not|never|no need)\b", re.I)
BOOK_WORDS = re.compile(r"\b(?:book|reserve)\b", re.I)
ONE_NIGHT = re.compile(r"\bthe night of\b|\b(?:one|1|a|single)\s+night\b", re.I)
GREETING = re.compile(r"^\W*(?:hi|hello|hey|good\s+(?:morning|afternoon|evening))\b", re.I)
GOODBYE = re.compile(r"\b(?:bye|goodbye|good\s+night|that's\s+all|that\s+is\s+all|nothing\s+else)\b", re.I)
OWN_BOOKING = re.compile(r"\b(?:my|the)\s+(?:[\w-]+\s+){0,2}?(guest\s?room|club\s?house|party hall|hall|badminton|"
                         r"court)\s+(?:booking|reservation|slot)s?\b", re.I)
NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
                "ten": 10, "twelve": 12, "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
                "sixty": 60}
# Checklist SM-14: messages that look complex are understood with the step-by-step prompt (prompts/
# nlu_prompt_complex.md), the others with the few-shot prompt. The rule reads only the message and the calendar; it
# was written for Task 2's offline comparison (scripts/task2_selective.py, docs/task2_selective.md) before any
# result of it was computed. Kinds of request a message can make; two or more kinds is "more than one request".
REQUEST_KINDS = {
    "book": r"\b(?:book|reserve|get (?:the|a) (?:clubhouse|court|guest room|hall))\b",
    "cancel": r"\bcancel",
    "move": r"\b(?:move|shift|reschedule|postpone|prepone)\b",
    "complaint": r"\b(?:complain\w*|raise|report|leak\w*|broken|not working|fused|stopped working)\b",
    "status": r"\b(?:status|what's happening|update on|any news)\b",
    "dues": r"\b(?:dues|bill|bills|maintenance (?:amount|charges)|owe)\b",
    "availability": r"\b(?:free|available|availability|vacant)\b",
    "info": r"\b(?:how much|what time|timings?|cost|fee|rules?|allowed|capacity|hold)\b",
    "memory": r"\b(?:remember|forget|save my|delete my)\b",
}
CONDITIONAL = re.compile(r"\b(?:if|otherwise|instead|or else|else|unless|in case|failing that)\b", re.I)
CHANGE = re.compile(r"\b(?:book|reserve|cancel|move|shift|reschedule|raise|complain)\w*\b", re.I)
ANY_ID = re.compile(r"\b(?:BK|C)-\d{4}\b", re.I)


def request_kinds(text: str) -> set[str]:
    return {k for k, p in REQUEST_KINDS.items() if re.search(p, text, re.I)}


def looks_complex(text: str, today: date) -> str | None:
    """Why the message looks complex, or None. Only the message and the calendar are read."""
    if len(request_kinds(text)) >= 2:
        return "more than one kind of request"
    if CONDITIONAL.search(text) and CHANGE.search(text):
        return "a conditional change"
    words = re.findall(r"[a-z']+", text.lower())
    if CHANGE.search(text) and not ANY_ID.search(text) and not find_dates(text, today) and not find_times(text) \
            and len(words) <= 8:
        return "a short change request without a date, time or ID"
    return None
BOOKING_ID = re.compile(r"BK-\d{4}")
TICKET_ID = re.compile(r"C-\d{4}")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
BADMINTON_HOUR = re.compile(r"(0[6-9]|1\d|2[01]):00")
CONFIRM_ONLY = re.compile(r"^\W*(?:(?:yes|yeah|yep|yup|sure|ok|okay|alright|fine|no|nope|actually|please|go|ahead|do|"
                          r"don't|dont|not|it|them|both|confirm|confirmed|book|cancel|raise|save|remember|update|"
                          r"that|this|then|leave|thanks|thank|you|great|good|right|correct)\W*)+$", re.I)


@dataclass
class Intent:
    name: str
    slots: dict = field(default_factory=dict)
    missing: list = field(default_factory=list)
    depends_on: int | None = None
    condition: str | None = None


@dataclass
class NLUResult:
    intents: list[Intent]
    confirmation: str | None
    out_of_scope: bool
    issues: list[dict] = field(default_factory=list)
    parse_ok: bool = True
    repaired: bool = False
    raw: dict | None = None

    def to_dict(self) -> dict:
        return {"intents": [{k: v for k, v in asdict(i).items() if v not in (None, [])} | {"missing": i.missing}
                            for i in self.intents],
                "confirmation": self.confirmation, "out_of_scope": self.out_of_scope}

    def names(self) -> list[str]:
        return [i.name for i in self.intents]


def _closers(text: str) -> str:
    """Brackets still open at the end of the text, as the string that would close them."""
    stack, in_str, esc = [], False, False
    for ch in text:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]" and stack:
            stack.pop()
    return "".join(reversed(stack))


def repair_json(candidate: str) -> dict | None:
    """Fix the structural slips small models make: a list left open before the next key ('[...},"key":'),
    a list closed with '}' and a truncated end. Returns None if the text still does not parse."""
    for _ in range(4):
        try:
            value = json.loads(candidate)
            return value if isinstance(value, dict) else None
        except json.JSONDecodeError as e:
            pos = e.pos
            if pos >= len(candidate.rstrip()):
                candidate = candidate.rstrip().rstrip(",") + _closers(candidate)
            elif candidate[pos] == ":":
                comma = candidate.rfind(",", 0, candidate.rfind('"', 0, candidate.rfind('"', 0, pos)))
                if comma < 0:
                    return None
                candidate = candidate[:comma] + "]" + candidate[comma:]
            elif candidate[pos] == "}" and _closers(candidate[:pos]).startswith("]"):
                candidate = candidate[:pos] + "]" + candidate[pos:]
            else:
                return None
    return None


def extract_json(text: str) -> tuple[dict | None, str | None, bool]:
    """Parse the first JSON object in a model reply (tolerates code fences and trailing text).
    Returns (object, error, repaired)."""
    start = text.find("{")
    if start < 0:
        return None, "no JSON object found", False
    depth, in_str, esc, end = 0, False, False, None
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
            if depth == 0:
                end = i + 1
                break
    candidate = text[start:end] if end else text[start:]
    try:
        value = json.loads(candidate)
        return (value, None, False) if isinstance(value, dict) else (None, "JSON is not an object", False)
    except json.JSONDecodeError as e:
        error = f"invalid JSON: {e.msg} at position {e.pos}"
    repaired = repair_json(text[start:].strip().rstrip("`").strip())
    if repaired is not None:
        return repaired, None, True
    return None, error, False


def _norm_amenity(value) -> str | None:
    text = str(value).strip().lower().replace("-", " ")
    if text.upper().replace(" ", "_") in ("CLUBHOUSE", "BADMINTON", "GUEST_ROOM"):
        return text.upper().replace(" ", "_")
    return next((code for word, code in AMENITY_WORDS if word in text), None)


def _norm_slot(value) -> str:
    text = str(value).strip()
    if text.lower() in SLOT_WORDS:
        return SLOT_WORDS[text.lower()]
    times = find_times(text)
    if times:
        return times[0]
    if re.fullmatch(r"\d{1,2}", text):
        return f"{int(text):02d}:00"
    return text.upper()


def _slot_words(text: str) -> set[str]:
    return {SLOT_WORDS[w.lower()] for w in re.findall(r"\b(morning|afternoon|evening|night|tonight)\b", text, re.I)}


def _has(text: str, term: str) -> bool:
    """A word or phrase in lower-case text: a phrase as written, a word also with a plural or verb ending."""
    if " " in term or "-" in term:
        return term in text
    return re.search(rf"\b{re.escape(term)}(?:s|es|ed|d|ing|ings|ion|ions|lation|lations|led|ling)?\b", text) is not None


def _clauses(text: str) -> list[str]:
    """The message cut into the parts a resident joins requests with (sentences, 'and', 'also', ' - ')."""
    parts = re.split(r"(?<=[?!.;])\s+|\s+(?:and|also|plus|then)\b|\s+-\s+", text.lower())
    return [p.strip() for p in parts if p and p.strip(" ,")]


def faq_questions(text: str) -> list[str]:
    """The FAQ topics the message asks about (FAQ_TERMS), in the order asked."""
    found = []
    for clause in _clauses(text):
        if not QUESTION.search(clause):
            continue
        for topic, (subjects, aspects, alone) in FAQ_TERMS.items():
            if topic not in found and (any(_has(clause, t) for t in alone) or
                                       (any(_has(clause, s) for s in subjects) and
                                        any(_has(clause, a) for a in aspects))):
                found.append(topic)
    return found


def vague_description(value) -> bool:
    """True when a complaint description does not say what is wrong (VAGUE_WORDS)."""
    return not [w for w in re.findall(r"[a-z]+", str(value).lower()) if w not in VAGUE_WORDS]


def complaint_categories(text: str) -> set[str]:
    """The complaint categories whose words (CATEGORY_WORDS) the text uses."""
    words = re.findall(r"[a-z]+", text.lower())
    return {c for c, keys in CATEGORY_WORDS.items() if any(w.startswith(k) for w in words for k in keys)}


def _said_number(text: str, value) -> bool:
    words = re.findall(r"[a-z]+|\d+", text.lower())
    return str(value) in words or any(NUMBER_WORDS.get(w) == value for w in words)


def _without(intents: list, drop: set[int]) -> list:
    """The intents without those at the given positions; depends_on is renumbered (None if it pointed to one)."""
    kept, position = [], {}
    for k, intent in enumerate(intents):
        if k not in drop:
            position[k] = len(kept)
            kept.append(intent)
    for intent in kept:
        if intent.depends_on is not None:
            intent.depends_on = position.get(intent.depends_on)
    return kept


class Understander:
    def __init__(self, llm, prompts: dict, settings, log, context, rules: dict, faq: list[dict]):
        self.llm = llm
        self.prompt = prompts["nlu_prompt"]
        # Checklist SM-14: the step-by-step prompt for messages that look complex (looks_complex), if there is one.
        self.complex_prompt = prompts.get("nlu_prompt_complex")
        self.settings = settings
        self.log = log
        self.context = context
        self.window = next(r for r in rules["rules"] if r["id"] == "R2")["params"]["window_days"]
        self.categories = set(rules["complaint_categories"])
        self.faq_ids = {e["id"] for e in faq}

    # ------------------------------------------------------------------ LLM call
    def understand(self, text: str, state, now: datetime, facts: dict) -> NLUResult:
        frame = state.frame
        last_assistant = next((m["text"] for m in reversed(state.history[:-1]) if m["role"] == "assistant"), None)
        prefs = "\n".join(f"{k} = {v['value']}" for k, v in facts.items() if k not in SENSITIVE_KEYS)
        frame_text = (f"{frame['intent']} {json.dumps(frame['slots'])}, missing: {', '.join(frame['missing'])}"
                      if frame else "none")
        waiting = "; ".join(a.summary for a in state.actions(AWAITING))
        if state.consent_request:
            waiting = "; ".join(x for x in (waiting, f"save {state.consent_request['key']} = "
                                                     f"{state.consent_request['value']}") if x)
        why = looks_complex(text, now.date()) if self.complex_prompt else None
        messages, counts, cuts = self.context.build(
            [Part("instructions", self.complex_prompt if why else self.prompt)],
            [Part("calendar", self._calendar(now), "Calendar"),
             Part("memory", prefs or "none", "Saved preferences"),
             Part("open_request", frame_text, "Open request (details still missing)"),
             Part("waiting", waiting or "nothing", "Waiting for the resident's yes/no to"),
             Part("last_assistant", last_assistant or "none", "Assistant's last message"),
             Part("message", json.dumps(text, ensure_ascii=False), "Message")])
        reply = self._call(messages, counts, cuts, attempt=1)
        replies = [reply.text]
        error = extract_json(reply.text)[1]
        if error:
            retry = messages + [{"role": "assistant", "content": reply.text},
                                {"role": "user", "content": f"That reply could not be used ({error}). "
                                                            f"Reply with the JSON object only."}]
            replies.append(self._call(retry, counts, cuts, attempt=2).text)
        result = self.interpret(replies, text, state, now, facts)
        self.log.write("nlu_result", stage="understand", component="nlu.Understander._check",
                       output=result.to_dict(), issues=result.issues, repaired=result.repaired,
                       parse_ok=result.parse_ok,
                       **({"prompt": "step_by_step" if why else "few_shot", "complex": why}
                          if self.complex_prompt else {}))
        return result

    def interpret(self, replies: list[str], text: str, state, now: datetime, facts: dict) -> NLUResult:
        """Parse, repair and check the model's reply (and the re-asked reply, if there was one). No LLM call, so
        logged replies can be checked again offline with exactly the same code."""
        data, error, fixed = extract_json(replies[0])
        reasked = False
        if error and len(replies) > 1:
            data, error, fixed = extract_json(replies[1])
            reasked = error is None
        if error:
            return NLUResult([], self._fallback_confirmation(text, state), False,
                             [{"code": "NLU_PARSE_FAILED", "message": error}], parse_ok=False)
        result = self._check(data, text, state, now, facts)
        result.raw = data
        if fixed:
            result.issues.insert(0, {"code": "JSON_REPAIRED", "message": "unclosed brackets fixed in code"})
        if reasked:
            result.issues.insert(0, {"code": "JSON_REASKED", "message": "first reply was not valid JSON"})
        result.repaired = fixed or reasked
        return result

    def _call(self, messages, counts, cuts, attempt):
        result = self.llm.chat(messages, temperature=self.settings.temperature_nlu,
                               max_tokens=self.settings.max_tokens_nlu, json_only=True)
        self.log.write("llm_call", stage="understand", component="nlu.Understander.understand", attempt=attempt,
                       model=result.model, prompt_tokens=result.prompt_tokens, cached_tokens=result.cached_tokens,
                       completion_tokens=result.completion_tokens, latency_ms=result.latency_ms,
                       finish_reason=result.finish_reason, parts_tokens=counts, cuts=cuts, output=result.text,
                       prompt=messages)
        return result

    @staticmethod
    def _calendar(now: datetime) -> str:
        days = [now.date() + timedelta(days=i) for i in range(14)]
        listed = ", ".join(f"{d:%a} {d.isoformat()}" + (" (today)" if i == 0 else "") for i, d in enumerate(days))
        return f"{listed}. Time now {now:%H:%M}."

    @staticmethod
    def _fallback_confirmation(text: str, state) -> str | None:
        if not state.actions(AWAITING) and not state.consent_request:
            return None
        if re.match(r"\s*(yes|yeah|yep|sure|ok|okay|go ahead|confirm)\b", text, re.I):
            return "yes"
        if re.match(r"\s*(no|nope|don't|do not|cancel)\b", text, re.I):
            return "no"
        return None

    # ------------------------------------------------------------------ code checks
    def _check(self, data: dict, text: str, state, now: datetime, facts: dict) -> NLUResult:
        issues: list[dict] = []
        today = now.date()
        confirmation = data.get("confirmation")
        if isinstance(confirmation, bool):
            confirmation = "yes" if confirmation else "no"
        if isinstance(confirmation, str):
            confirmation = confirmation.strip().lower() or None
        if confirmation not in ("yes", "no", None):
            issues.append({"code": "BAD_CONFIRMATION", "value": confirmation})
            confirmation = None
        out_of_scope = bool(data.get("out_of_scope", False))
        raw_intents = data.get("intents") or []
        if not isinstance(raw_intents, list):
            issues.append({"code": "BAD_INTENTS"})
            raw_intents = []
        intents = [i for k, raw in enumerate(raw_intents) if (i := self._normalize(raw, k, issues))]
        intents = self._dedupe(intents, issues)
        if confirmation in ("yes", "no"):
            intents = self._drop_echoes(intents, state, issues)
            waiting = bool(state.actions(AWAITING) or state.consent_request)
            if waiting and intents and CONFIRM_ONLY.match(text):
                # "Yes." or "No, leave it" answers the question and asks for nothing new.
                issues.append({"code": "CONFIRMATION_ONLY", "dropped": [i.name for i in intents]})
                intents = []
            requests = [i for i in intents if i.name not in ("greeting", "goodbye")]
            if requests and not waiting:
                # Nothing was waiting for a yes/no, so the message is a new request, not an answer.
                issues.append({"code": "STRAY_CONFIRMATION", "value": confirmation})
                confirmation = None

        frame = state.frame
        if frame and not out_of_scope and confirmation is None:
            same = [i for i in intents if i.name == frame["intent"]]
            if same:
                same[0].slots = {**frame["slots"], **same[0].slots}
            elif not [i for i in intents if i.name not in ("greeting", "goodbye")]:
                intents.append(Intent(frame["intent"], dict(frame["slots"])))
                issues.append({"code": "FRAME_CONTINUATION", "intent": frame["intent"]})
        if not intents and confirmation is None and not out_of_scope:
            intents = self._recover_request(text, today, issues)

        context_text = " ".join(m["text"] for m in state.history[-5:-1])
        last_text = next((m["text"] for m in reversed(state.history[:-1]) if m["role"] == "assistant"), "")
        intents = self._ground_preferences(intents, text, issues)
        intents = self._ground_intents(intents, text, issues)
        self._ground_ids(intents, text, context_text, issues)
        self._fill_booking_ref(intents, text, today, issues)
        self._ground_amenity_and_category(intents, text, context_text, frame, issues)
        self._ground_dates(intents, text, context_text, frame, today, issues, last_text)
        self._ground_slots(intents, text, context_text, frame, facts, issues)
        if any(x["code"].startswith("UNGROUNDED") for x in issues):
            merged = self._drop_redundant(intents, issues)
            if len(merged) < len(intents):
                intents = merged
                self._ground_dates(intents, text, context_text, frame, today, issues)
                self._ground_slots(intents, text, context_text, frame, facts, issues)
        intents = self._drop_covered_checks(intents, text, issues)
        self._ground_nights(intents, text, today, issues)
        for intent in intents:
            key = intent.slots.get("key")
            if intent.name == "recall_memory" and key and not any(w in text.lower() for w in MEMORY_KEY_WORDS[key]):
                issues.append({"code": "UNGROUNDED_KEY", "intent": intent.name, "llm": key})
                intent.slots.pop("key")
        if not out_of_scope:
            self._add_faq(intents, text, issues)
        for k, intent in enumerate(intents):
            self._rule_checks(intent, k, today, issues)
            required = INTENT_SLOTS[intent.name][0]
            intent.missing = [s for s in required if s not in intent.slots]
        return NLUResult(intents, confirmation, out_of_scope, issues)

    @staticmethod
    def _dedupe(intents: list[Intent], issues: list) -> list[Intent]:
        seen, kept = set(), []
        for intent in intents:
            key = (intent.name, json.dumps(intent.slots, sort_keys=True, default=str))
            if key in seen:
                issues.append({"code": "DUPLICATE_INTENT", "intent": intent.name})
                continue
            seen.add(key)
            kept.append(intent)
        return kept

    @staticmethod
    def _drop_echoes(intents: list[Intent], state, issues: list) -> list[Intent]:
        """A yes/no often repeats the request being confirmed; that copy is not a new request."""
        from .router import restates

        awaiting = state.actions(AWAITING)
        consent_key = (state.consent_request or {}).get("key")
        kept = []
        for intent in intents:
            if any(restates(intent, a) for a in awaiting) or \
                    (consent_key and intent.name == "set_preference" and intent.slots.get("key") in (None, consent_key)):
                issues.append({"code": "CONFIRMATION_ECHO", "intent": intent.name})
            else:
                kept.append(intent)
        return kept

    def _normalize(self, raw, k: int, issues: list) -> Intent | None:
        if not isinstance(raw, dict):
            issues.append({"code": "BAD_INTENT", "value": str(raw)[:60]})
            return None
        name = str(raw.get("name", "")).strip()
        if name not in INTENT_SLOTS:
            issues.append({"code": "UNKNOWN_INTENT", "value": name})
            return None
        required, optional = INTENT_SLOTS[name]
        slots = {}
        given = raw.get("slots") if isinstance(raw.get("slots"), dict) else {}
        for key, value in given.items():
            if key not in required + optional:
                issues.append({"code": "UNKNOWN_SLOT", "intent": name, "slot": key})
            elif isinstance(value, str) and value.strip().lower() in PLACEHOLDERS:
                issues.append({"code": "PLACEHOLDER_VALUE", "intent": name, "slot": key, "value": value})
            elif value not in (None, "", [], {}):
                slots[key] = value
        if "amenity" in slots:
            amenity = _norm_amenity(slots.pop("amenity"))
            if amenity:
                slots["amenity"] = amenity
            else:
                issues.append({"code": "BAD_AMENITY", "intent": name})
        for key in DATE_KEYS:
            if key in slots:
                value = str(slots.pop(key))
                try:
                    slots[key] = date.fromisoformat(value).isoformat()
                except ValueError:
                    issues.append({"code": "BAD_DATE", "intent": name, "value": value})
        for key in ("slot", "new_slot"):
            if key in slots:
                slots[key] = _norm_slot(slots[key])
        if "category" in slots:
            category = str(slots.pop("category")).strip().upper()
            if category in self.categories:
                slots["category"] = category
            else:
                issues.append({"code": "BAD_CATEGORY", "intent": name, "value": category})
        if name == "faq" and "topic" in slots:
            topic = str(slots.pop("topic")).strip().lower()
            if topic in self.faq_ids:
                slots["topic"] = topic
            else:
                issues.append({"code": "UNKNOWN_FAQ_TOPIC", "value": topic})
                slots["topic"] = ""
        if "key" in slots:
            key = str(slots.pop("key")).strip().lower()
            if key in MEMORY_KEYS:
                slots["key"] = key
            else:
                issues.append({"code": "BAD_MEMORY_KEY", "value": key})
        if name == "set_preference" and "value" in slots and slots.get("key"):
            value = self._preference_value(slots["key"], slots.pop("value"))
            if value is None:
                issues.append({"code": "BAD_PREFERENCE_VALUE", "key": slots["key"]})
            else:
                slots["value"] = value
        if isinstance(slots.get("booking_ref"), str):
            ref = slots.pop("booking_ref").strip().upper()
            iso = re.search(r"\d{4}-\d{2}-\d{2}", ref)
            if BOOKING_ID.fullmatch(ref):
                slots["booking_ref"] = ref
            elif _norm_amenity(ref) and iso:
                # The model wrote the reference as text ("CLUBHOUSE-2026-12-02"): keep it in the structured form.
                slots["booking_ref"] = {"amenity": _norm_amenity(ref), "date": iso.group(0)}
                issues.append({"code": "BOOKING_REF_REPAIRED", "intent": name, "value": ref})
            elif _norm_amenity(ref):
                # "guest room booking": the booking is named by its amenity only (checklist SM-15).
                slots["booking_ref"] = {"amenity": _norm_amenity(ref)}
                issues.append({"code": "BOOKING_REF_REPAIRED", "intent": name, "value": ref})
            else:
                issues.append({"code": "BAD_BOOKING_REF", "intent": name, "value": ref})
        elif isinstance(slots.get("booking_ref"), dict):
            ref = dict(slots["booking_ref"])
            if "amenity" in ref:
                ref["amenity"] = _norm_amenity(ref["amenity"]) or ref["amenity"]
            slots["booking_ref"] = ref
        if "ticket_id" in slots:
            ticket = str(slots.pop("ticket_id")).strip().upper()
            if TICKET_ID.fullmatch(ticket):
                slots["ticket_id"] = ticket
            else:
                issues.append({"code": "BAD_TICKET_ID", "value": ticket})
                slots.setdefault("hint", ticket.lower())
        for key in ("nights", "guest_count"):
            if key in slots:
                try:
                    slots[key] = int(slots[key])
                except (TypeError, ValueError):
                    slots.pop(key)
        if "nights" in slots and slots.get("amenity") != "GUEST_ROOM":
            issues.append({"code": "NIGHTS_NOT_APPLICABLE", "intent": name, "amenity": slots.get("amenity")})
            slots.pop("nights")
        if slots.get("amenity") == "GUEST_ROOM" and name in ("book_amenity", "check_availability"):
            slots["slot"] = "NIGHT"
        depends_on = raw.get("depends_on")
        depends_on = depends_on if isinstance(depends_on, int) and 0 <= depends_on < k else None
        condition = raw.get("condition") if isinstance(raw.get("condition"), str) else None
        return Intent(name, slots, [], depends_on, condition)

    @staticmethod
    def _preference_value(key: str, value) -> str | None:
        """Preference values in the form the rest of the system uses, or None if the value is not valid."""
        text = str(value).strip()
        if key == "preferred_slot":
            slot = SLOT_WORDS.get(text.lower().removesuffix("s"), text.upper())
            return slot if slot in CLUBHOUSE_SLOTS else None
        if key == "preferred_badminton_time":
            hour = _norm_slot(text)
            return hour if BADMINTON_HOUR.fullmatch(hour) else None
        if key == "alt_contact_email":
            return text if EMAIL.fullmatch(text) else None
        return text

    @staticmethod
    def _ground_preferences(intents: list[Intent], text: str, issues: list) -> list[Intent]:
        """A preference may only be saved (after consent) if the resident stated it in this message; a value taken
        from the context would make ServiceMate ask to remember something the resident never said."""
        kept = []
        for intent in intents:
            value = intent.slots.get("value")
            if intent.name == "set_preference" and value:
                said = str(value).lower() in text.lower() or str(value) in find_times(text)
                if not said:
                    issues.append({"code": "UNGROUNDED_PREFERENCE", "key": intent.slots.get("key"), "llm": value})
                    continue
            kept.append(intent)
        return kept

    @staticmethod
    def _ground_ids(intents, text, context_text, issues):
        """Booking and ticket IDs cannot be guessed: one the resident did not say, and the conversation does not
        show, is dropped (a complaint keeps its hint, a cancellation then asks which booking)."""
        said = f"{text} {context_text}".upper()
        for intent in intents:
            for key in ("ticket_id", "booking_ref"):
                value = intent.slots.get(key)
                if isinstance(value, str) and value not in said:
                    issues.append({"code": "UNGROUNDED_ID", "intent": intent.name, "llm": value})
                    intent.slots.pop(key)

    @staticmethod
    def _recover_request(text: str, today: date, issues: list) -> list[Intent]:
        """The model found no request in a message that asks for one in so many words ("I want to cancel."): the
        request is taken from its verb, with the details the message names without doubt; the rest are missing.
        A message with no request verb that greets or says goodbye is that."""
        found = [name for name, pattern in REQUEST_VERBS if re.search(pattern, text, re.I)]
        if not found:
            talk = "goodbye" if GOODBYE.search(text) else "greeting" if GREETING.search(text) else None
            if talk:
                issues.append({"code": "REQUEST_RECOVERED", "intent": talk, "slots": {}})
                return [Intent(talk)]
        if len(found) != 1 or NEGATED.search(text):
            return []
        name, slots = found[0], {}
        if name in ("book_amenity", "check_availability"):
            amenities = {code for word, code in AMENITY_WORDS if word in text.lower()}
            days = {d.isoformat() for d in find_dates(text, today)}
            times = set(find_times(text)) | _slot_words(text)
            if len(amenities) == 1:
                slots["amenity"] = next(iter(amenities))
            if len(days) == 1:
                slots["date"] = next(iter(days))
            if slots.get("amenity") == "GUEST_ROOM":
                slots["slot"] = "NIGHT"
            elif len(times) == 1:
                slots["slot"] = next(iter(times))
        issues.append({"code": "REQUEST_RECOVERED", "intent": name, "slots": dict(slots)})
        return [Intent(name, slots)]

    @staticmethod
    def _ground_intents(intents: list[Intent], text: str, issues: list) -> list[Intent]:
        """Labels the message gives no ground for: a guest count the resident did not state (an FAQ question read as
        provide_info), and a memory question or a rule exception in a message that asks for neither."""
        lower, drop = text.lower(), set()
        for k, intent in enumerate(intents):
            if intent.name == "provide_info":
                count = intent.slots.get("guest_count")
                if count is not None and not _said_number(text, count):
                    issues.append({"code": "UNGROUNDED_SLOT", "intent": intent.name, "llm": count})
                    intent.slots.pop("guest_count")
                if not intent.slots:
                    drop.add(k)
            elif intent.name in INTENT_WORDS and not any(w in lower for w in INTENT_WORDS[intent.name]):
                drop.add(k)
        for k in sorted(drop):
            issues.append({"code": "UNGROUNDED_INTENT", "intent": intents[k].name})
        return _without(intents, drop)

    @staticmethod
    def _fill_booking_ref(intents: list[Intent], text: str, today: date, issues: list) -> None:
        """'Shift my clubhouse booking ...': a cancellation or move without a reference, in a message that names one
        of the resident's bookings by its amenity, refers to that booking. A cancellation named by amenity only takes
        the one date its own clause gives ('cancel my badminton slot tomorrow and ...')."""
        matches = [m for m in OWN_BOOKING.finditer(text)
                   if m.group(0).lower().startswith("my") or not m.group(0).lower().endswith(("slot", "slots"))]
        named = {_norm_amenity(m.group(1)) for m in matches}
        named.discard(None)
        open_refs = [i for i in intents if i.name in ("cancel_booking", "reschedule_booking")
                     and "booking_ref" not in i.slots]
        if len(named) == 1 and len(open_refs) == 1:
            amenity = next(iter(named))
            open_refs[0].slots["booking_ref"] = {"amenity": amenity}
            issues.append({"code": "BOOKING_REF_FILLED", "intent": open_refs[0].name, "code_value": amenity})
        for intent in intents:
            ref = intent.slots.get("booking_ref")
            if intent.name != "cancel_booking" or not isinstance(ref, dict) or ref.get("date") or \
                    not ref.get("amenity"):
                continue
            for m in matches:
                if _norm_amenity(m.group(1)) == ref["amenity"]:
                    clause = re.split(r"\s+(?:and|also|then|plus)\b|[.;?!]|\s-\s", text[m.start():], maxsplit=1)[0]
                    days = list(dict.fromkeys(d.isoformat() for d in find_dates(clause, today)))
                    if len(days) == 1:
                        intent.slots["booking_ref"] = {**ref, "date": days[0]}
                        issues.append({"code": "BOOKING_REF_DATE", "intent": intent.name, "code_value": days[0]})
                    break

    @staticmethod
    def _drop_redundant(intents: list[Intent], issues: list) -> list[Intent]:
        """After ungrounded values are removed, copies of a request can be left behind; an intent whose slots are
        all contained in another intent of the same name adds nothing."""
        kept = []
        for k, intent in enumerate(intents):
            covered = any(j != k and other.name == intent.name and
                          all(other.slots.get(s) == v for s, v in intent.slots.items()) and
                          (len(other.slots) > len(intent.slots) or j < k)
                          for j, other in enumerate(intents))
            if covered:
                issues.append({"code": "REDUNDANT_INTENT", "intent": intent.name})
            else:
                kept.append(intent)
        return kept

    @staticmethod
    def _drop_covered_checks(intents: list[Intent], text: str, issues: list) -> list[Intent]:
        """An availability check for exactly what the same message asks to book adds nothing: booking checks it
        first. Only when the message says book or reserve; without those words the pair is a question whether the
        slot is free, which conversation_manager._reinterpret() answers as a check."""
        if not BOOK_WORDS.search(text):
            return intents
        books = [i for i in intents if i.name == "book_amenity"]
        drop = {k for k, i in enumerate(intents)
                if i.name == "check_availability" and i.condition is None and i.slots and
                any(all(b.slots.get(s) == v for s, v in i.slots.items() if s != "purpose") for b in books)}
        for k in sorted(drop):
            issues.append({"code": "REDUNDANT_INTENT", "intent": "check_availability"})
        return _without(intents, drop)

    @staticmethod
    def _ground_nights(intents, text, today, issues):
        """'From the 18th to the 20th' is two guest-room nights: code counts them instead of trusting the model.
        'For the night of the 15th' is one."""
        if ONE_NIGHT.search(text):
            for intent in intents:
                if intent.name == "book_amenity" and intent.slots.get("amenity") == "GUEST_ROOM" and \
                        "nights" not in intent.slots:
                    intent.slots["nights"] = 1
                    issues.append({"code": "NIGHTS_FILLED", "llm": None, "code_value": 1})
        said = find_dates(text, today)
        if len(said) != 2 or said[1] <= said[0] or not re.search(r"\b(?:to|till|until|through)\b|-", text):
            return
        for intent in intents:
            if intent.name == "book_amenity" and intent.slots.get("amenity") == "GUEST_ROOM" and \
                    intent.slots.get("date") == said[0].isoformat():
                nights = (said[1] - said[0]).days
                if intent.slots.get("nights") != nights:
                    issues.append({"code": "NIGHTS_CORRECTED" if intent.slots.get("nights") else "NIGHTS_FILLED",
                                   "llm": intent.slots.get("nights"), "code_value": nights})
                    intent.slots["nights"] = nights

    @staticmethod
    def _add_faq(intents: list[Intent], text: str, issues: list) -> None:
        """An FAQ question in the message (faq_questions) that no faq intent answers gets one, so the answer is
        looked up instead of left out (MA-04: "how much does the guest room cost per night?" read as provide_info).
        A faq intent whose topic was not a known FAQ id takes the topic asked about."""
        asked = faq_questions(text)
        faqs = [i for i in intents if i.name == "faq"]
        have = {i.slots.get("topic") for i in faqs}
        todo = [t for t in asked if t not in have]
        for intent in faqs:
            if not intent.slots.get("topic") and todo:
                intent.slots["topic"] = todo.pop(0)
                issues.append({"code": "FAQ_TOPIC_FILLED", "code_value": intent.slots["topic"]})
        for topic in todo[:max(0, len(asked) - len(faqs))]:
            intents.append(Intent("faq", {"topic": topic}))
            issues.append({"code": "FAQ_ADDED", "code_value": topic})

    @staticmethod
    def _ground_amenity_and_category(intents, text, context_text, frame, issues):
        """An amenity must be named in the message, the recent conversation or the open request (also the amenity of
        a booking reference), and a complaint's category must be supported by what the resident said
        (_ground_complaint); otherwise it is a guess."""
        said = f"{text} {context_text}".lower()
        named = {code for word, code in AMENITY_WORDS if word in said}
        if frame and frame["slots"].get("amenity"):
            named.add(frame["slots"]["amenity"])
        for intent in intents:
            amenity = intent.slots.get("amenity")
            if amenity and amenity not in named:
                issues.append({"code": "UNGROUNDED_AMENITY", "intent": intent.name, "llm": amenity})
                intent.slots.pop("amenity")
                if intent.slots.get("slot") == "NIGHT":
                    intent.slots.pop("slot")
            ref = intent.slots.get("booking_ref")
            if isinstance(ref, dict) and ref.get("amenity") and ref["amenity"] not in named:
                issues.append({"code": "UNGROUNDED_AMENITY", "intent": intent.name, "llm": ref["amenity"]})
                ref = {k: v for k, v in ref.items() if k != "amenity"}
                if ref:
                    intent.slots["booking_ref"] = ref
                else:
                    intent.slots.pop("booking_ref")
            if intent.name == "raise_complaint":
                Understander._ground_complaint(intent, text, frame, issues)

    @staticmethod
    def _ground_complaint(intent: Intent, text: str, frame, issues: list) -> None:
        """A description must say what is wrong (vague_description), and the category must be one the resident's words
        support (CATEGORY_WORDS), unless the open request already has it. A category the message supports is kept;
        otherwise, without a description it is dropped, so it is asked for; with one, the one category its words
        support is used, or OTHER when they support none (a broken treadmill)."""
        description = intent.slots.get("description")
        if description is not None and vague_description(description):
            issues.append({"code": "VAGUE_DESCRIPTION", "llm": description})
            intent.slots.pop("description")
            description = None
        category = intent.slots.get("category")
        if not category or (frame and frame["intent"] == "raise_complaint" and
                            frame["slots"].get("category") == category) or category in complaint_categories(text):
            return
        support = complaint_categories(str(description or "")) or complaint_categories(text)
        if description is None:
            issues.append({"code": "UNGROUNDED_CATEGORY", "llm": category})
            intent.slots.pop("category")
        elif len(support) == 1:
            intent.slots["category"] = next(iter(support))
            issues.append({"code": "CATEGORY_CORRECTED", "llm": category, "code_value": intent.slots["category"]})
        elif not support and category != "OTHER":
            intent.slots["category"] = "OTHER"
            issues.append({"code": "CATEGORY_CORRECTED", "llm": category, "code_value": "OTHER"})

    @staticmethod
    def _ground_dates(intents, text, context_text, frame, today, issues, last_text: str = ""):
        said = find_dates(text, today)
        slots_with_dates = [(i, key) for i in intents for key in DATE_KEYS if key in INTENT_SLOTS[i.name][0]
                            + INTENT_SLOTS[i.name][1]]
        if len(said) == 1 and len(slots_with_dates) == 1 and not any(
                isinstance(i.slots.get("booking_ref"), dict) and i.slots["booking_ref"].get("date") for i in intents):
            intent, key = slots_with_dates[0]
            value = said[0].isoformat()
            if intent.slots.get(key) != value:
                issues.append({"code": "DATE_CORRECTED" if intent.slots.get(key) else "DATE_FILLED",
                               "intent": intent.name, "llm": intent.slots.get(key), "code_value": value})
                intent.slots[key] = value
            return
        Understander._align_dates(intents, said, issues)
        allowed = {d.isoformat() for d in said} | {d.isoformat() for d in find_dates(context_text, today)}
        if frame:
            allowed |= {v for k, v in frame["slots"].items() if k in DATE_KEYS}
        dropped = []
        for intent, key in slots_with_dates:
            value = intent.slots.get(key)
            if value and value not in allowed:
                issues.append({"code": "UNGROUNDED_DATE", "intent": intent.name, "llm": value})
                intent.slots.pop(key)
                dropped.append((intent, key))
        for intent in intents:
            ref = intent.slots.get("booking_ref")
            if isinstance(ref, dict) and ref.get("date") and ref["date"] not in allowed:
                issues.append({"code": "UNGROUNDED_DATE", "intent": intent.name, "llm": ref["date"]})
                intent.slots["booking_ref"] = {k: v for k, v in ref.items() if k != "date"}
        previous = {d.isoformat() for d in find_dates(last_text, today)}
        if dropped and not said and len(previous) == 1 and len(dropped) == 1:
            # "Can you try once more?": the model meant a date but got it wrong; the request under discussion has one.
            intent, key = dropped[0]
            intent.slots[key] = next(iter(previous))
            issues.append({"code": "DATE_FROM_CONTEXT", "intent": intent.name, "code_value": intent.slots[key]})

    @staticmethod
    def _align_dates(intents, said, issues) -> None:
        """'Book badminton tomorrow 7 am and also on Thursday 7 am': when the message names as many different dates
            as the requests have date fields (the date of a booking being cancelled or moved first, then the new date),
            and a field holds no date or one the message does not name, the dates are given to the fields in the order
            they were said."""
        order = list(dict.fromkeys(d.isoformat() for d in said))
        fields = []
        for intent in intents:
            if isinstance(intent.slots.get("booking_ref"), dict):
                # The booking being cancelled or moved has a date of its own, even when the model left it out
                # ("move my guest room booking from the 12th to the 13th").
                fields.append((intent, "booking_ref"))
            fields += [(intent, key) for key in DATE_KEYS if key in INTENT_SLOTS[intent.name][0]
                       + INTENT_SLOTS[intent.name][1]]

        def value(field):
            intent, key = field
            return intent.slots["booking_ref"].get("date") if key == "booking_ref" else intent.slots.get(key)

        values = [value(f) for f in fields]
        if len(fields) < 2 or len(order) != len(fields) or all(v in order for v in values):
            return
        for (intent, key), old, new in zip(fields, values, order):
            if old == new:
                continue
            if key == "booking_ref":
                intent.slots["booking_ref"] = {**intent.slots["booking_ref"], "date": new}
            else:
                intent.slots[key] = new
            issues.append({"code": "DATE_ALIGNED", "intent": intent.name, "llm": old, "code_value": new})

    @staticmethod
    def _ground_slots(intents, text, context_text, frame, facts, issues):
        said_times = find_times(text)
        context_times = set(find_times(context_text))
        badminton = [i for i in intents if i.slots.get("amenity") == "BADMINTON"]
        frame_slot = frame["slots"].get("slot") if frame else None
        usual = facts.get("preferred_slot", {}).get("value") if re.search(r"\b(usual|preferred)\b", text, re.I) \
            else None
        said_slots = _slot_words(text)
        clubhouse = [i for i in intents if i.slots.get("amenity") == "CLUBHOUSE"]
        for intent in intents:
            amenity, slot = intent.slots.get("amenity"), intent.slots.get("slot")
            if amenity == "BADMINTON":
                if len(said_times) == 1 and len(badminton) == 1:
                    if slot != said_times[0]:
                        issues.append({"code": "TIME_CORRECTED" if slot else "TIME_FILLED", "intent": intent.name,
                                       "llm": slot, "code_value": said_times[0]})
                        intent.slots["slot"] = said_times[0]
                elif slot and slot not in set(said_times) | context_times | {frame_slot}:
                    issues.append({"code": "UNGROUNDED_SLOT", "intent": intent.name, "llm": slot})
                    intent.slots.pop("slot")
            elif amenity == "CLUBHOUSE" and len(said_slots) == 1 and len(clubhouse) == 1:
                # The resident named exactly one slot ("evening", "night"): that word wins over the model's value.
                value = next(iter(said_slots))
                if slot != value:
                    issues.append({"code": "SLOT_CORRECTED" if slot else "SLOT_FILLED", "intent": intent.name,
                                   "llm": slot, "code_value": value})
                    intent.slots["slot"] = value
            elif amenity == "CLUBHOUSE" and slot:
                grounded = _slot_words(text) | _slot_words(context_text) | {frame_slot, usual}
                if slot not in grounded:
                    issues.append({"code": "UNGROUNDED_SLOT", "intent": intent.name, "llm": slot})
                    intent.slots.pop("slot")
            elif amenity is None and slot:
                # No amenity yet, so neither check above applies: the slot must still be one the resident said
                # (checklist SM-15: "Book something on the 15th" names no time).
                grounded = said_slots | _slot_words(context_text) | set(said_times) | context_times | \
                    {frame_slot, usual}
                if slot not in grounded:
                    issues.append({"code": "UNGROUNDED_SLOT", "intent": intent.name, "llm": slot})
                    intent.slots.pop("slot")
            new_slot = intent.slots.get("new_slot")
            if new_slot and new_slot not in said_slots | set(said_times) | _slot_words(context_text) | context_times:
                # A move keeps its slot unless the resident names a new one ("Move my booking to Sunday").
                issues.append({"code": "UNGROUNDED_SLOT", "intent": intent.name, "llm": new_slot})
                intent.slots.pop("new_slot")

    def _rule_checks(self, intent: Intent, k: int, today: date, issues: list) -> None:
        amenity, slot = intent.slots.get("amenity"), intent.slots.get("slot")
        if amenity == "CLUBHOUSE" and slot and slot not in CLUBHOUSE_SLOTS:
            message = ("The clubhouse has no night slot; the latest is EVENING 18:00-22:00." if slot == "NIGHT"
                       else "The clubhouse slots are MORNING 09:00-13:00, AFTERNOON 13:30-17:30 and "
                            "EVENING 18:00-22:00.")
            issues.append({"code": "INVALID_SLOT_FOR_AMENITY", "intent_index": k, "amenity": amenity, "given": slot,
                           "message": message})
            intent.slots.pop("slot")
        if amenity == "BADMINTON" and slot and not re.fullmatch(r"(0[6-9]|1\d|2[01]):00", slot):
            issues.append({"code": "INVALID_SLOT_FOR_AMENITY", "intent_index": k, "amenity": amenity, "given": slot,
                           "message": "The badminton court is booked in one-hour slots starting on the hour, "
                                      "from 06:00 to 21:00."})
            intent.slots.pop("slot")
        if intent.name == "book_amenity" and amenity and intent.slots.get("date"):
            day = date.fromisoformat(intent.slots["date"])
            window = self.window[amenity]
            if day < today:
                issues.append({"code": "PAST_DATE", "intent_index": k, "date": day.isoformat(),
                               "message": f"{fmt_day(day)} is in the past."})
            elif (day - today).days > window:
                opens = day - timedelta(days=window)
                issues.append({"code": "OUT_OF_WINDOW", "intent_index": k, "amenity": amenity,
                               "date": day.isoformat(), "window_days": window, "opens_on": opens.isoformat(),
                               "message": f"Bookings can be made at most {window} days ahead; bookings for "
                                          f"{fmt_day(day)} open on {fmt_day(opens)}."})
