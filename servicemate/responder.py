"""Respond step: the LLM writes the reply from verified facts only; code guards check it before it is sent.

Guards (in code, after the LLM), for format and for the society's rules:
  * no success claim ("booked", "has been cancelled", ...) unless a change finished as DONE in this turn;
  * no claim to have tried or checked again when no tool ran in this turn;
  * every booking or ticket ID, and every flat, in the reply must appear in the facts or the resident's message
    (no invented IDs, no other residents' flats - rule R5);
  * no claim that a payment was taken, a bill marked paid or a fee waived (rule R9), and no claim that a booking fee
    has already been charged (fees go on the next maintenance bill);
  * no contact channel that does not exist (app, portal, website, ...);
  * plain text: no JSON, lists or markdown;
  * a booking or complaint is called the resident's own ("your booking BK-0002") only if a tool returned it for
    their flat: an ID the resident typed proves nothing (rule R5);
  * no "no fee" for the clubhouse or guest room, no "cancel any time" for a booking with the 24-hour cut-off (R4),
    no cancel-by date or visit still to come that is already in the past;
  * the facts an answer needs (IDs of the resident's records, amounts, dates and times; agent.required_facts) must
    be in it: a reply that still leaves one out after the repair gets the tool's own summary added by code;
  * for confirmations, the exact action text is appended by code, so the resident always confirms the real action;
    the LLM's own questions are dropped, and when nothing is pending the reply may not ask the resident to confirm;
    when the resident asked whether a slot is free and it can be booked, the answer offers to book it.
Recovery: if a guard fails, the LLM is asked once more, told exactly which problems to fix; if the new reply still
fails, a deterministic template built from the same facts is sent instead. Every step is logged.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date

from .context import Part
from .dates import find_calendar_dates, find_dates, find_times

ID_PATTERN = re.compile(r"\b(?:BK|C)-\d{4}\b")
FLAT_PATTERN = re.compile(r"\b[A-Z]-\d{3}\b")
CONFIRM_REQUEST = re.compile(r"\b(?:say|reply|type|answer)\s+[\"“']?yes\b|\bto confirm\b|\bconfirm (?:the|this|your) "
                             r"booking\b|\bwould you like (?:me )?to confirm\b|\bproceed with (?:the |this )?booking\b|"
                             r"\bgo ahead (?:and|with)\b|\bshall i (?:book|cancel|raise)\b|"
                             r"\bshould i (?:book|cancel|raise)\b", re.I)
SUCCESS_CLAIM = re.compile(
    r"\b(?:i|we)(?:'ve| have)?\s+(?:just\s+|now\s+|successfully\s+)?"
    r"(?:booked|cancell?ed|raised|registered|reserved|logged)\b"
    r"|\b(?:has|have)\s+been\s+(?:successfully\s+)?(?:booked|cancell?ed|raised|registered|reserved|logged)"
    r"(?!\s+(?:by|for\s+someone))\b"
    r"|\bsuccessfully\s+(?:booked|cancell?ed|raised|registered|reserved|logged)\b"
    r"|\b(?:booking|complaint|ticket|cancellation)\s+(?:is\s+)?confirmed\b"
    r"|\byour\s+(?:booking|reservation|complaint|ticket)\s+(?:is|was)\s+(?:now\s+)?(?:confirmed|done|complete)\b",
    re.I)
ACTION_CLAIM = re.compile(r"\b(?:i|we)(?:'ve| have)?\s+(?:just\s+)?(?:tried|retried|checked|looked)\s+(?:again|once more|"
                          r"one more time)\b", re.I)
FEE_CHARGED = re.compile(r"\b(?:has|have)\s+(?:already\s+)?been\s+(?:added|charged|debited|billed|deducted)\b|"
                         r"\b(?:charged|debited|deducted)\s+(?:to|from)\s+your\b", re.I)
FEE_WORDS = re.compile(r"\bfee\b|₹|\bcharge|\bbill\b", re.I)
PAYMENT_CLAIM = re.compile(r"\bmarked\b[^.]{0,40}?\bas\s+paid\b|\bpayment\s+(?:has\s+been\s+|was\s+)(?:received|"
                           r"processed|accepted|taken)\b|\bwaived\b|\bi(?:'ve| have)\s+(?:cleared|paid|settled)\b",
                           re.I)
NEGATION = re.compile(r"\b(?:not|never|cannot|can't|won't|unable|no)\b|n't\b", re.I)
UNKNOWN_CHANNEL = re.compile(r"\b(?:app|apps|portal|website|web\s?site|online|whatsapp|helpline|hotline|sms|"
                             r"toll[- ]free|call us|email us)\b", re.I)
MARKUP = re.compile(r"^\s*[{\[]|```|\*\*|^\s*(?:[-*•]|#{1,6})\s", re.M)
# "your booking BK-0002": the reply says the record is the resident's.
YOUR_RECORD = re.compile(r"\byour\s+(?:[\w-]+\s+){0,3}?(?:booking|reservation|complaint|ticket)s?\b[^.?!]{0,12}?"
                         r"\b((?:BK|C)-\d{4})\b", re.I)
NO_FEE = re.compile(r"\bno\s+(?:booking\s+|extra\s+|additional\s+)?(?:fee|charge|cost)s?\b(?!\s+waive)|"
                    r"\bfree\s+of\s+(?:charge|cost)\b|\bwithout\s+(?:any\s+)?(?:fee|charge)s?\b|"
                    r"\bat\s+no\s+(?:extra\s+)?cost\b|\bcosts?\s+nothing\b|\b(?:does\s+not|doesn't)\s+cost\b", re.I)
PAID_PLACE = re.compile(r"\b(?:club\s?house|hall|guest[\s-]?room)\b", re.I)
CANCEL_NEGATED = re.compile(r"\b(?:cannot|can't|can\s+not|not|unable\s+to|no\s+longer)\s+(?:be\s+)?cancel", re.I)
CANCEL_ANYTIME = re.compile(r"\bcancel\w*\b[^.?!]{0,60}?\b(?:any\s?time|whenever)\b|"
                            r"\b(?:any\s?time|whenever)\b[^.?!]{0,30}?\bcancel", re.I)
CANCEL_BY = re.compile(r"\bcancel\w*\b[^.?!]{0,60}?\b(?:before|by|until|till|up\s+to)\b", re.I)
CUTOFF_STATED = re.compile(r"\bbadminton\b|\b24[\s-]*(?:hours?|hrs?|h)\b", re.I)
VISIT_WORDS = re.compile(r"\b(?:visit|visits|technician|plumber|electrician|vendor|repairs?|inspection)\b", re.I)
FUTURE_VISIT = re.compile(r"\b(?:scheduled|will\s+(?:visit|come|attend|be\s+there)|next\s+visit|upcoming|due\s+(?:by|on)|"
                          r"expected|planned|set\s+for|booked\s+for|coming)\b", re.I)
OFFER = re.compile(r"\b(?:would you like|do you want|want me to|like me to|shall i|should i|i can book|happy to book)\b",
                   re.I)
AMOUNT = re.compile(r"(?:₹|\brs\.?|\binr)\s*(\d[\d,]*)|\b(\d[\d,]*)\s*(?:rupees|inr)\b", re.I)
SENTENCE_END = re.compile(r"[.!?][\"')\]]*(?=\s|$)")
# "This booking is valid until Fri 11 Dec": the time it can still be cancelled read as the end of the booking.
VALID_UNTIL = re.compile(r"\b(?:valid|active|good)\s+(?:until|till|through|up\s+to)\b", re.I)
# Offers of what ServiceMate cannot do: it books amenities, not meetings or appointments.
NOT_A_SERVICE = re.compile(r"\b(?:book|schedule|arrange|set\s+up|fix)\s+(?:a\s+|an\s+)?(?:meeting|appointment|call)\b",
                           re.I)
# "You can book ... once this bill is paid" / "bookings are blocked": wrong when the dues result says nothing is.
NEEDS_PAYMENT = re.compile(r"\b(?:once|after|when|until)\s+(?:this|the|that|your)\s+(?:[\w-]+\s+){0,2}?"
                           r"(?:bill|dues|amount)s?\s+(?:is|are|has\s+been|have\s+been|gets?)\s+(?:paid|cleared|settled)\b|"
                           r"\b(?:bookings?|amenities|clubhouse(?:\s+hall)?|guest\s+room)\s+(?:is|are)\s+(?:currently\s+)?"
                           r"blocked\b", re.I)
FUTURE_BLOCK = re.compile(r"\b(?:if|from|tomorrow|will|would)\b", re.I)
PROBLEM_HELP = {
    "UNVERIFIED_ID": "it mentions booking or ticket IDs that are not in the facts; use only IDs from the facts",
    "UNVERIFIED_SUCCESS_CLAIM": "it says something was booked, cancelled or raised, but nothing was done in this "
                                "turn; say only what the facts show",
    "UNVERIFIED_ACTION_CLAIM": "it says you tried or checked again, but no tool was called in this turn",
    "UNVERIFIED_FLAT": "it mentions a flat that is not in the facts; never mention other residents' flats",
    "PAYMENT_CLAIM": "it says a payment was taken, a bill was marked paid or a fee was waived; ServiceMate never "
                     "does that",
    "FEE_ALREADY_CHARGED": "it says a fee has already been added or charged; a booking fee will be added to the "
                           "next maintenance bill",
    "UNKNOWN_CHANNEL": "it mentions a way to contact the society that does not exist; the only ones are this chat, "
                       "the society office (Mon-Sat 10:00-18:00) and intercom 100 for emergencies",
    "FORMAT": "it uses JSON, a list or markdown; write plain sentences",
    "UNVERIFIED_CLAIM": "it says something was booked, cancelled or raised that the facts do not show as DONE; report "
                        "each action exactly as its status in the facts",
    "NOT_YOUR_RECORD": "it calls a booking or complaint the resident's own although no tool returned it for their "
                       "flat; say it was not found under their flat",
    "WRONG_FEE": "it says the clubhouse or guest room has no fee; give the fee exactly as in the facts (only the "
                 "badminton court is free)",
    "CANCEL_RULE": "it misstates until when the booking can be cancelled; clubhouse and guest-room bookings can be "
                   "cancelled only up to the cut-off in the facts (24 hours before they start)",
    "STALE_VISIT": "it gives a date that has already passed as a visit still to come; give the next visit from the "
                   "facts, or say that the target time has passed",
    "VALID_UNTIL": "it says the booking is valid until a date, but that is the last time it can be cancelled; say "
                   "'it can be cancelled until' that time",
    "NOT_A_SERVICE": "it offers something ServiceMate cannot do; it can book the clubhouse hall, the badminton court "
                     "and the guest room, raise and check complaints, explain dues and answer FAQs",
    "WRONG_BLOCK": "it says bookings are blocked or must wait for a bill to be paid, but the facts say paid "
                   "amenities can be booked now (no bill is more than 30 days overdue)",
    "MISSING_FACT": "it leaves out facts the resident needs; include each of these exactly as in the facts",
}

KIND_GUIDANCE = {
    "answer": "Answer the resident's message from the facts. 'findings' are verified conclusions: base the reply on "
              "them and never contradict them, and give booking and complaint IDs, amounts, dates and times as they "
              "are written there. If something cannot be done, say why and offer the options that are still open.",
    "ask_confirmation": "In one or two sentences, say what you checked. Do not ask for confirmation and do not say "
                        "it is done; the exact confirmation question is added after your text.",
    "action_result": "Report the outcome of each confirmed action, quoting IDs exactly as in the facts. If the facts "
                     "list 'still_not_available', also say that this information is still not available.",
    "refuse": "Politely say you cannot help with this, briefly why, and what you can help with.",
    "small_talk": "Reply naturally and briefly, using the conversation if needed.",
    "gave_up": "Say you could not complete the request and that nothing was changed. If 'findings' explain why, "
               "say so; otherwise suggest the society office.",
}


@dataclass
class Reply:
    text: str
    source: str  # llm | llm_repaired | template | fallback
    guard_problems: list


def repair_request(problems: list[str]) -> str:
    """The follow-up message for the one re-ask: which checks failed and how to fix them."""
    issues = []
    for p in problems:
        code, _, detail = p.partition(" ")
        text = PROBLEM_HELP.get(code, code) + (f": {detail}" if code == "MISSING_FACT" else "")
        if text not in issues:
            issues.append(text)
    return (f"Your reply cannot be sent because {'; '.join(issues)}. Write the reply again for the same task, using "
            f"only the facts given. Reply with the new text only.")


def _mentions(fact: dict, text: str, today: date) -> bool:
    kind, value = fact["kind"], fact["value"]
    if kind == "id":
        return value in text
    if kind == "amount":
        return int(value) in {int(n.replace(",", "")) for pair in AMOUNT.findall(text) for n in pair if n}
    if kind == "date":
        want = find_dates(str(value), today)
        return not want or (want[0].month, want[0].day) in {(d.month, d.day) for d in find_dates(text, today)}
    if kind == "time":
        return value in find_times(text)
    if kind == "number":
        return re.search(rf"(?<![\d:.,₹]){int(value)}(?![\d:,])", text) is not None
    if kind == "pattern":
        return re.search(value, text, re.I) is not None
    return str(value).lower() in text.lower()


def missing_facts(text: str, required, today: date | None = None) -> list[dict]:
    """The required facts (agent.required_facts) the reply leaves out."""
    return [f for f in required if not _mentions(f, text, today or date.today())]


def last_full_sentence(text: str) -> str:
    """A reply that the token limit stopped, without its unfinished last sentence (unchanged if no sentence ended)."""
    ends = list(SENTENCE_END.finditer(text))
    return text[:ends[-1].end()].rstrip() if ends else text


def owned_text(facts: dict) -> str:
    """The facts without what does not show a record is the resident's: results that are errors or unavailable,
    error messages, findings and the reasons a request was blocked ("No booking BK-0002 under your flat" names an
    ID that is not the resident's)."""
    def keep(x):
        if isinstance(x, dict):
            return {k: keep(v) for k, v in x.items() if k not in ("findings", "cannot_do_because", "message", "details")
                    and not (isinstance(v, dict) and v.get("status") in ("ERROR", "UNAVAILABLE"))}
        if isinstance(x, list):
            return [keep(v) for v in x if not (isinstance(v, dict) and v.get("status") in ("ERROR", "UNAVAILABLE"))]
        return x

    return json.dumps(keep(facts), ensure_ascii=False, default=str)


class Responder:
    def __init__(self, llm, prompts: dict, settings, log, context, clock=None):
        self.llm = llm
        self.system = prompts["system_prompt"]
        self.rules = prompts["responder_prompt"]
        self.settings = settings
        self.log = log
        self.context = context
        # The session clock: the guards that check dates (a cancel-by date or a visit in the past) need today.
        self.clock = clock

    def template(self, kind: str, text: str, component: str) -> Reply:
        self.log.write("reply", stage="respond", component=component, kind=kind, source="template", text=text,
                       guard_problems=[], prompt_tokens=0, completion_tokens=0)
        return Reply(text, "template", [])

    def _generate(self, messages, counts, cuts, kind, component, attempt):
        result = self.llm.chat(messages, temperature=self.settings.temperature_respond,
                               max_tokens=self.settings.max_tokens_respond)
        text = result.text.strip().strip('"')
        # Stopped by the token limit: the unfinished sentence is dropped; code adds a required fact it held and the
        # confirmation question.
        cut = result.finish_reason == "length" and last_full_sentence(text) != text
        self.log.write("llm_call", stage="respond", component=component, kind=kind, attempt=attempt,
                       model=result.model, prompt_tokens=result.prompt_tokens, cached_tokens=result.cached_tokens,
                       completion_tokens=result.completion_tokens, latency_ms=result.latency_ms,
                       finish_reason=result.finish_reason, parts_tokens=counts, cuts=cuts, budget=self.context.last,
                       output=result.text, prompt=messages, **({"unfinished_sentence_dropped": True} if cut else {}))
        return last_full_sentence(text) if cut else text

    def compose(self, *, kind: str, user_text: str, facts: dict, history: list[dict], done_ids: set[str],
                fallback: str, suffix: str = "", tools_called: bool = True,
                component: str = "responder.Responder.compose", claim_check=None, notes: str = "",
                notes_title: str = "Session notes", memory: str = "", required=(), offer=("", "")) -> Reply:
        """claim_check: optional function reply -> unverified success claims (claims.unverified_claims), used in the
        turns that run changes, where check() alone lets a claim about an action that was never done pass as soon as
        some other action was done. notes and memory: the short-term notes (or summary) and saved memory, each a
        prompt part that a budget cut can shorten; IDs in them count as known to the guards. required: the facts the
        reply must state (agent.required_facts). offer: (question, pattern): the question is added when the reply
        does not already match the pattern (OFFER if empty); conversation_manager._offer() decides when."""
        facts_text = json.dumps(facts, ensure_ascii=False, default=str)
        convo = "\n".join(f"{m['role']}: {m['text']}" for m in history) or "none"
        context_text = " ".join([user_text] + [m["text"] for m in history] + [notes, memory])
        owned = " ".join([owned_text(facts), notes, memory] +
                         [m["text"] for m in history if m.get("role") == "assistant"])
        today = self.clock.today() if self.clock is not None else None

        def problems_of(reply_text):
            found = self.check(reply_text, facts_text, done_ids, tools_called, context_text, today=today,
                               owned_text=owned)
            claims = claim_check(reply_text) if claim_check else []
            missing = missing_facts(reply_text, required, today)
            return found + ([f"UNVERIFIED_CLAIM {claims[0][:60]!r}"] if claims else []) + \
                ([f"MISSING_FACT {'; '.join(f['label'] for f in missing)}"] if missing else [])

        context_parts = ([Part("memory", memory, "Saved memory", cuttable=True)] if memory else []) + \
                        ([Part("notes", notes, notes_title, cuttable=True)] if notes else [])
        messages, counts, cuts = self.context.build(
            [Part("system", self.system), Part("responder", self.rules)],
            context_parts +
            [Part("history", convo, "Conversation so far", cuttable=True),
             Part("message", json.dumps(user_text, ensure_ascii=False), "Resident's latest message"),
             Part("facts", facts_text, "Facts"),
             Part("task", KIND_GUIDANCE[kind], "Your task")])
        text = self._generate(messages, counts, cuts, kind, component, attempt=1)
        problems = problems_of(text)
        source = "llm"
        tried = [(text, problems, source)]
        for attempt in range(2, 2 + self.settings.respond_repair_attempts):
            if not problems:
                break
            retry = messages + [{"role": "assistant", "content": text},
                                {"role": "user", "content": repair_request(problems)}]
            new_text = self._generate(retry, counts, cuts, kind, component, attempt=attempt)
            new_problems = problems_of(new_text)
            self.log.write("reply_repair", stage="respond", component="responder.Responder.compose", kind=kind,
                           attempt=attempt, problems_before=problems, problems_after=new_problems,
                           fixed=not new_problems)
            text, problems, source = new_text, new_problems, "llm_repaired"
            tried.append((text, problems, source))
        added = []
        usable = [t for t in tried if t[0] and all(p.startswith("MISSING_FACT") for p in t[1])]
        if problems and usable:
            # Of the replies whose only problem is a missing fact, the one that leaves out the fewest is kept (the
            # later one on a tie), and code adds the tools' own summaries of what it leaves out, instead of dropping
            # it for the template.
            text, _, source = min(reversed(usable), key=lambda t: len(missing_facts(t[0], required, today)))
            added = list(dict.fromkeys(f["source"] for f in missing_facts(text, required, today)))
            text, problems = " ".join([text] + added), []
        if problems or not text:
            text, source = fallback, "fallback"
        removed = []
        sentences = re.split(r"(?<=[.!?)])\s+", text)
        if suffix:
            # Code asks the exact confirmation question, so questions the LLM wrote itself are dropped.
            removed = [s for s in sentences if s.rstrip(" )").endswith("?") or CONFIRM_REQUEST.search(s)]
        elif kind != "action_result":
            # Nothing is pending, so the reply must not ask the resident to confirm a change.
            removed = [s for s in sentences if CONFIRM_REQUEST.search(s)]
        if removed:
            text = " ".join(s for s in sentences if s not in removed).strip() or fallback
        if suffix:
            text = f"{text} {suffix}".strip()
        question, asked = offer
        offered = bool(question) and not (re.search(asked, text, re.I) if asked else OFFER.search(text))
        if offered:
            text = f"{text} {question}"
        self.log.write("reply", stage="respond", component="responder.Responder.check", kind=kind, source=source,
                       text=text, guard_problems=problems, removed_questions=removed, facts_added=added,
                       offer_added=offered)
        return Reply(text, source, problems)

    @staticmethod
    def check(text: str, facts_text: str, done_ids: set[str], tools_called: bool = True,
              context_text: str = "", today: date | None = None, owned_text: str | None = None) -> list[str]:
        """Problems that stop a reply from being sent (empty list = OK). today: the session date, for the checks of
        dates in the past. owned_text: the resident's own records (owned_text()), for the ownership check."""
        problems = []
        known = f"{facts_text} {context_text}"
        unknown = set(ID_PATTERN.findall(text)) - set(ID_PATTERN.findall(known))
        if unknown:
            problems.append(f"UNVERIFIED_ID {sorted(unknown)}")
        if owned_text is not None:
            not_theirs = {m.group(1) for m in YOUR_RECORD.finditer(text)} - set(ID_PATTERN.findall(owned_text))
            if not_theirs:
                problems.append(f"NOT_YOUR_RECORD {sorted(not_theirs)}")
        if SUCCESS_CLAIM.search(text) and not done_ids:
            problems.append("UNVERIFIED_SUCCESS_CLAIM")
        if ACTION_CLAIM.search(text) and not tools_called:
            problems.append("UNVERIFIED_ACTION_CLAIM")
        flats = set(FLAT_PATTERN.findall(text)) - set(FLAT_PATTERN.findall(known))
        if flats:
            problems.append(f"UNVERIFIED_FLAT {sorted(flats)}")
        # Rule R4 lets the badminton court be cancelled any time before it starts: a reply about it alone may say so
        # in a sentence that says "it".
        badminton_only = re.search(r"\bbadminton\b", text, re.I) and not PAID_PLACE.search(text)
        not_blocked = '"paid_bookings_blocked": false' in facts_text and '"paid_bookings_blocked": true' not in facts_text
        for sentence in re.split(r"(?<=[.!?])\s+", text):
            if not_blocked and NEEDS_PAYMENT.search(sentence) and not FUTURE_BLOCK.search(sentence):
                problems.append(f"WRONG_BLOCK {sentence[:60]!r}")
            if NO_FEE.search(sentence) and PAID_PLACE.search(sentence) and "₹" not in sentence and \
                    "badminton" not in sentence.lower():
                problems.append(f"WRONG_FEE {sentence[:60]!r}")
            if not CANCEL_NEGATED.search(sentence):
                by = CANCEL_BY.search(sentence)
                if CANCEL_ANYTIME.search(sentence) and not CUTOFF_STATED.search(sentence) and not badminton_only:
                    problems.append(f"CANCEL_RULE {sentence[:60]!r}")
                elif today and by and any(d < today for d in find_calendar_dates(sentence[by.end():], today)):
                    problems.append(f"CANCEL_RULE {sentence[:60]!r}")
            if today and VISIT_WORDS.search(sentence) and any(
                    d < today for m in FUTURE_VISIT.finditer(sentence)
                    for d in find_calendar_dates(sentence[m.end():m.end() + 60], today)):
                problems.append(f"STALE_VISIT {sentence[:60]!r}")
            if VALID_UNTIL.search(sentence):
                problems.append(f"VALID_UNTIL {sentence[:60]!r}")
            if NEGATION.search(sentence):
                continue
            if NOT_A_SERVICE.search(sentence):
                problems.append(f"NOT_A_SERVICE {sentence[:60]!r}")
            if PAYMENT_CLAIM.search(sentence):
                problems.append(f"PAYMENT_CLAIM {sentence[:60]!r}")
            elif FEE_CHARGED.search(sentence) and FEE_WORDS.search(sentence):
                problems.append(f"FEE_ALREADY_CHARGED {sentence[:60]!r}")
        channels = {m.lower() for m in UNKNOWN_CHANNEL.findall(text)} - \
            {m.lower() for m in UNKNOWN_CHANNEL.findall(known)}
        if channels:
            problems.append(f"UNKNOWN_CHANNEL {sorted(channels)}")
        if MARKUP.search(text):
            problems.append("FORMAT")
        return problems
