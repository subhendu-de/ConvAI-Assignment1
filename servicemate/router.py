"""Router: picks the orchestration pattern for each turn (Task 1(c)). Cheap, deterministic patterns handle
everything they can; only requests that need several dependent tool calls or a change go to the ReAct agent."""
from __future__ import annotations

from dataclasses import dataclass

from .nlu import NLUResult
from .state import AWAITING

READ_INTENTS = {"check_dues", "check_availability", "complaint_status", "list_bookings", "faq"}
CHANGE_INTENTS = {"book_amenity", "cancel_booking", "raise_complaint", "reschedule_booking"}
MEMORY_INTENTS = {"set_preference", "forget_fact", "recall_memory"}
TALK_INTENTS = {"greeting", "goodbye", "provide_info", "recall_conversation"}
SLOT_FILLING_INTENTS = {"book_amenity", "raise_complaint", "check_availability"}

PATTERNS = {
    "confirm_pending": "workflow: run the confirmed change(s) with their saved idempotency keys",
    "memory_consent": "workflow: save or drop the preference the resident was asked about",
    "router_refusal": "no agent: polite refusal, no tools",
    "rule_refusal": "no agent: a code check on the structured output already shows a rule blocks it",
    "no_agent_faq": "no agent: FAQ lookup, answer returned as written",
    "memory_op": "no agent: deterministic memory operation",
    "slot_filling": "workflow: ask for the missing details",
    "single_tool": "no agent: one or two independent read tools, then one reply",
    "react_agent": "agent: ReAct loop (think, act, observe, repeat)",
    "small_talk": "no agent: reply from the conversation only",
    "follow_up_declined": "no agent: the resident said no to retrying an earlier session's failed request (Task 6)",
}


@dataclass
class RouteDecision:
    pattern: str
    reason: str


def restates(intent, action) -> bool:
    """True if an intent only repeats a pending change (models often echo the request when saying 'yes')."""
    slots, args = intent.slots, action.args
    if intent.name == "book_amenity" and action.tool == "book_amenity":
        return all(slots.get(k) in (None, args.get(k)) for k in ("amenity", "date", "slot"))
    if intent.name == "cancel_booking" and action.tool == "cancel_booking":
        return isinstance(slots.get("booking_ref"), dict) or slots.get("booking_ref") in (None, args["booking_id"])
    if intent.name == "raise_complaint" and action.tool == "raise_complaint":
        return slots.get("category") in (None, args.get("category"))
    return intent.name == "reschedule_booking" and action.tool in ("book_amenity", "cancel_booking")


def route(nlu: NLUResult, state) -> RouteDecision:
    awaiting = state.actions(AWAITING)
    tasks = [i for i in nlu.intents if i.name not in TALK_INTENTS]
    names = {i.name for i in tasks}
    new_tasks = [i for i in tasks if not any(restates(i, a) for a in awaiting)]
    consent_key = (state.consent_request or {}).get("key")
    other_than_consent = [i for i in tasks if not (i.name == "set_preference" and i.slots.get("key") in
                                                    (None, consent_key))]

    if state.consent_request and nlu.confirmation in ("yes", "no") and not other_than_consent:
        return RouteDecision("memory_consent", f"answer '{nlu.confirmation}' to a request to save a preference")
    if awaiting and nlu.confirmation in ("yes", "no") and not new_tasks:
        return RouteDecision("confirm_pending", f"answer '{nlu.confirmation}' to {len(awaiting)} pending change(s)")
    if not nlu.parse_ok:
        return RouteDecision("small_talk", "the message could not be understood; ask the resident to rephrase")
    failed = state.actions("UNAVAILABLE")
    open_tools = set((state.breakers or {}).get("open", []))
    if tasks and failed and all(any(restates(i, a) and a.tool in open_tools for a in failed) for i in tasks):
        return RouteDecision("small_talk", "asks to retry a change whose back-end stopped responding this session")
    if nlu.out_of_scope and not tasks:
        return RouteDecision("router_refusal", "out of scope for the society helpdesk")
    if names and names <= {"policy_exception"}:
        return RouteDecision("router_refusal", "asks for an exception to society rules")
    if not names:
        return RouteDecision("small_talk", "greeting, information or a question about the conversation")
    rule_issues = [x for x in nlu.issues if x["code"] in ("OUT_OF_WINDOW", "PAST_DATE")]
    if rule_issues and len(tasks) == 1:
        return RouteDecision("rule_refusal", f"{rule_issues[0]['code']} found by the code check, no tool needed")
    if names <= {"faq"}:
        return RouteDecision("no_agent_faq", "static FAQ answer")
    if names <= MEMORY_INTENTS:
        return RouteDecision("memory_op", "memory operation on the resident's own facts")
    incomplete = [i for i in tasks if i.missing and i.name in SLOT_FILLING_INTENTS]
    if incomplete and len(tasks) == 1:
        return RouteDecision("slot_filling", f"{incomplete[0].name} is missing {', '.join(incomplete[0].missing)}")
    independent = all(i.depends_on is None and not i.condition for i in tasks)
    if names <= READ_INTENTS and len(tasks) <= 2 and independent and not any(i.missing for i in tasks):
        return RouteDecision("single_tool", f"read-only: {', '.join(sorted(names))}")
    reasons = []
    if names & CHANGE_INTENTS:
        reasons.append("changes data, so checks must run first and the plan depends on what they return")
    if not independent:
        reasons.append("one request depends on another")
    if len(tasks) > 2 or names - READ_INTENTS - CHANGE_INTENTS:
        reasons.append("mixed or several requests")
    return RouteDecision("react_agent", "; ".join(reasons) or "needs tool results to decide the next step")
