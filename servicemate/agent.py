"""ReAct agent: plan -> act -> observe, repeated until the request can be answered or a change must be confirmed.

Each step is one LLM call that returns a thought and either one READ tool call, a proposal of CHANGE tool
calls, or a final decision. Code, not the LLM, enforces the safety rules:
  * change tools are never executed here; they become proposals the resident must confirm;
  * a proposal is rejected unless it matches what the resident asked for and the checks it needs ran and allow
    it (availability, dues, the resident's own booking list, duplicate complaints, circuit breaker); a change the
    resident did not ask for is dropped instead when the rest of the proposal passes every check (Task 4);
  * a proposal that would do only part of the request goes back to the planner (incomplete(): every night of a
    stay; a move books the new slot first and then cancels the old one, never a cancellation alone);
  * a proposal that only lacks a mandatory check (availability, dues, the booking or complaint list) gets it from
    code (required_checks()), instead of a planner step being spent on it;
  * a repeated identical call is not executed again; the earlier observation is returned instead.
Adapting to errors: every error, unavailable tool or rejected proposal is an observation for the next step. The
loop can also start from results ServiceMate already has (run(seed=...)): a confirmed change that failed at the
last moment, or a direct read that returned an error.
Stopping rules: a final decision; a proposal that passes the checks; max_agent_steps planner calls; the same
repeated call or the same rejected proposal a second time.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from .context import Part
from .dates import fmt_day
from .nlu import extract_json
from .tools import ToolError

PAID = ("CLUBHOUSE", "GUEST_ROOM")
CHANGE_TOOLS = ("book_amenity", "cancel_booking", "raise_complaint")
INTERNAL_CODES = ("PRECONDITION", "NOT_REQUESTED", "INVALID", "INCOMPLETE", "CONDITION")
ID_PATTERN = re.compile(r"\b(?:BK|C)-\d{4}\b")


@dataclass
class AgentResult:
    kind: str  # needs_confirmation | answer | refuse | gave_up
    steps: list[dict] = field(default_factory=list)
    proposals: list[dict] = field(default_factory=list)
    observations: list[dict] = field(default_factory=list)
    stop_reason: str = ""
    blocked: list[dict] = field(default_factory=list)


def record_observation(log, llm, state, outcome, *, component: str, step: int | None = None,
                       note: str | None = None) -> dict:
    """Observe step: the tool outcome becomes an observation in the conversation state and the next prompt."""
    obs = outcome.observation()
    entry = {"turn": state.turn, "tool": outcome.tool, "args": outcome.args,
             **{k: v for k, v in obs.items() if k != "tool"}}
    state.observations.append(entry)
    del state.observations[:-12]
    log.write("observation", stage="observe", component=component, step=step, tool=outcome.tool,
              status=obs["status"], observation=obs, note=note,
              observation_tokens=llm.count_tokens(json.dumps(obs, ensure_ascii=False)))
    return entry


def findings(results: list[dict]) -> list[str]:
    """Plain-language conclusions from tool results, so the reply does not have to interpret raw JSON. A call the
    planner got wrong (VALIDATION) is left out once a later call of the same tool succeeded: it says nothing about
    the resident's request."""
    out = []
    for n, r in enumerate(results):
        if r["status"] == "OK" and r.get("result", {}).get("summary"):
            out.append(r["result"]["summary"])
        elif r["status"] == "ERROR":
            if r.get("error") == "VALIDATION" and any(later["tool"] == r["tool"] and later["status"] == "OK"
                                                      for later in results[n + 1:]):
                continue
            out.append(f"{r['tool']} refused: {r.get('message')}")
        elif r["status"] == "UNAVAILABLE":
            if "will not be called again" in r.get("message", ""):
                out.append(f"{r['tool']} is not responding (it failed 3 times), so that information or action is not "
                           f"available right now.")
            else:
                out.append(f"{r['tool']} did not respond, so that information or action is not available right now.")
            if r.get("saved") == "NO":
                out.append(f"{r['tool']}: a check of the resident's records shows nothing was changed.")
            elif r.get("saved") == "UNKNOWN":
                out.append(f"{r['tool']}: it is not known whether the change was saved; the records could not be read.")
    return list(dict.fromkeys(out))


def required_facts(results: list[dict], asked: set[str] | None = None) -> list[dict]:
    """The facts an answer must state, taken by code from tool results that succeeded (SM-13): the IDs of the
    resident's upcoming bookings and open complaints, amounts (and each overdue bill), dates and times. Each is
    {kind, value, label, source}; `source` is the tool's own summary, which the responder adds to a reply that still
    leaves the fact out after its repair attempt (responder.missing_facts). asked: the intents of the resident's
    message; a dues check the agent ran only before a booking does not make the next bill a required fact."""
    out = []

    def need(kind, value, label, source):
        if not any(f["kind"] == kind and f["value"] == value for f in out):
            out.append({"kind": kind, "value": value, "label": label, "source": source})

    blocked = any(r.get("status") == "OK" and r["tool"] == "check_dues" and
                  (r.get("result") or {}).get("paid_bookings_blocked") for r in results)
    for r in results:
        data = r.get("result") or {}
        summary = data.get("summary")
        if r.get("status") != "OK" or not summary:
            continue
        if r["tool"] == "check_dues":
            if data.get("overdue_inr"):
                # Each fact's own sentence of the summary is what a reply that still leaves it out gets added (BR-01
                # got the whole summary appended for one missing fact, repeating what it had said).
                sentences = re.split(r"(?<=\.)\s+(?=[A-Z])", summary)
                overdue = next((s for s in sentences if s.startswith("Overdue:")), summary)
                block = " ".join(s for s in sentences if "cannot be booked" in s or "are blocked only" in s) or summary
                pay = summary[summary.find("Pay at "):] if "Pay at " in summary else summary
                need("amount", data["overdue_inr"], f"₹{data['overdue_inr']:,} overdue in total", overdue)
                need("number", data["max_days_overdue"], f"{data['max_days_overdue']} days overdue", overdue)
                if data.get("paid_bookings_blocked"):
                    need("number", data["overdue_limit_days"], f"the {data['overdue_limit_days']}-day limit", block)
                for bill in data.get("unpaid_bills", []):
                    # Every overdue bill by its month: BR-01 gave the total but named only the October bill.
                    if bill.get("days_overdue"):
                        month = datetime.strptime(bill["period"], "%Y-%m").strftime("%B %Y")
                        need("pattern", rf"\b{month.split()[0]}\b",
                             f"the {month} bill (₹{bill['amount_inr']:,}, {bill['days_overdue']} days overdue)",
                             overdue)
                need("text", "UPI", "how to pay (the society office or UPI)", pay)
            elif asked is None or "check_dues" in asked:
                due = [u for u in data.get("unpaid_bills", []) if not u.get("days_overdue")]
                if due:
                    need("amount", due[0]["amount_inr"], f"the next bill of ₹{due[0]['amount_inr']:,}", summary)
                    need("date", due[0]["due_date"], f"its due date, {fmt_day(due[0]['due_date'])}", summary)
        elif r["tool"] == "check_availability":
            need("date", data["date"], data["day"], summary)
            req = data.get("requested")
            capped = "monthly_used" in data and data["monthly_used"] >= data["monthly_cap"]
            # The slot that can be booked is named with its time and fee (it is the one offered to the resident).
            if req and req["status"] == "FREE" and data["booking_window"]["ok"] and not capped and \
                    not (blocked and data["amenity"] in PAID):
                need("time", req["time"][:5], f"the {req['time']} slot", summary)
                if data.get("fee_inr"):
                    need("amount", data["fee_inr"], f"the fee of ₹{data['fee_inr']:,}", summary)
            for booking in data.get("bookings_this_month", []):
                for ref in ID_PATTERN.findall(booking):
                    need("id", ref, ref, summary)
            if data["booking_window"].get("opens_on"):
                need("date", data["booking_window"]["opens_on"],
                     f"bookings open on {fmt_day(data['booking_window']['opens_on'])}", summary)
        elif r["tool"] == "list_my_bookings":
            for b in data.get("bookings", []):
                if "cancellable" in b:
                    need("id", b["booking_id"], b["booking_id"], summary)
        elif r["tool"] in ("list_my_complaints", "get_complaint_status"):
            for c in data.get("complaints", []) if r["tool"] == "list_my_complaints" else [data]:
                if c.get("next_visit") or c.get("visit_by") or r["tool"] == "get_complaint_status":
                    need("id", c["complaint_id"], c["complaint_id"], summary)
                if c.get("next_visit"):
                    need("date", c["next_visit"], f"the next visit, {c['next_visit']}", summary)
                if r["tool"] == "get_complaint_status" and c.get("resolved"):
                    need("date", c["resolved"], f"resolved on {c['resolved']}", summary)
    return out


def latest(results: list[dict], tool: str, **match) -> dict | None:
    for r in reversed(results):
        if r["tool"] == tool and all(r.get("args", {}).get(k) == v for k, v in match.items()):
            return r
    return None


def slot_status(result: dict, slot: str) -> str | None:
    if result.get("requested", {}).get("slot") == slot:
        return result["requested"]["status"]
    for s in result.get("slots", []):
        if s["slot"] == slot:
            return s["status"]
    for key, status in (("free_hours", "FREE"), ("taken_hours", "TAKEN"), ("your_hours", "YOURS")):
        if slot in result.get(key, []):
            return status
    if any(str(s).split(" ")[0] == slot for s in result.get("other_free_slots", [])):
        return "FREE"
    return None


def summarize(tool: str, args: dict, catalog: dict, results: list[dict], flat_id: str | None = None) -> str:
    """Canonical description of a change, used in the confirmation question (rule R8: name the exact action)."""
    if tool == "book_amenity":
        a = catalog[args["amenity"]]
        start, end = a["slots"][args["slot"]]
        when = {"GUEST_ROOM": "for the night (check-in 14:00, check-out 11:00 next day)",
                "BADMINTON": f"{start}-{end}"}.get(args["amenity"], f"{args['slot']} {start}-{end}")
        fee = f"₹{a['fee_inr']:,}, added to your next maintenance bill" if a["paid"] else "free of charge"
        return f"book the {a['name'].lower()} on {fmt_day(args['date'])}, {when} ({fee})"
    if tool == "cancel_booking":
        listing = latest(results, "list_my_bookings")
        booking = next((b for b in (listing or {}).get("result", {}).get("bookings", [])
                        if b["booking_id"] == args["booking_id"]), None)
        if booking:
            name = catalog[booking["amenity"]]["name"].lower()
            return f"cancel booking {args['booking_id']} ({name}, {booking['day']}, {booking['slot']} {booking['time']})"
        return f"cancel booking {args['booking_id']}"
    if tool == "raise_complaint":
        category = args["category"]
        article = "an" if category[:1] in "AEIOU" else "a"
        where = args.get("location") or ""
        # The resident confirms which flat the complaint is for and where the problem is.
        if flat_id and flat_id not in where:
            place = f" for flat {flat_id}" + (f" (location: {where})" if where else "")
        else:
            place = f" at {where}" if where else ""
        return f"raise {article} {category} complaint{place}: \"{args['description']}\""
    return f"{tool} {json.dumps(args)}"


def requested(tool: str, args: dict, intents: list) -> bool:
    """A change may only be proposed if the resident asked for it; the agent must not choose on their behalf."""
    if tool == "book_amenity":
        for i in intents:
            s = i.slots
            if i.name == "book_amenity" and s.get("amenity") in (None, args["amenity"]) and \
                    s.get("slot") in (None, args["slot"]) and s.get("date"):
                first = date.fromisoformat(s["date"])
                nights = int(s.get("nights") or 1) if args["amenity"] == "GUEST_ROOM" else 1
                if first <= date.fromisoformat(args["date"]) <= first + timedelta(days=nights - 1):
                    return True
            if i.name == "reschedule_booking" and s.get("new_date") in (None, args["date"]) and \
                    s.get("new_slot") in (None, args["slot"]):
                return True
        # "If X is free, book it; otherwise Y": the understand step may label X as an availability check that the
        # conditional booking of Y depends on. X is then a booking request too.
        return any(i.name == "check_availability" and _same_slot(i.slots, args) for i in first_choices(intents))
    if tool == "cancel_booking":
        return any(i.name in ("cancel_booking", "reschedule_booking") for i in intents)
    if tool == "raise_complaint":
        return any(i.name == "raise_complaint" for i in intents)
    return False


def _same_slot(slots: dict, args: dict) -> bool:
    return slots.get("date") == args.get("date") and slots.get("amenity") in (None, args.get("amenity")) and \
        slots.get("slot") in (None, args.get("slot"))


def _first_choice(intents: list, index: int):
    """The intent a conditional intent depends on (the resident's first choice): depends_on, else the one before."""
    k = intents[index].depends_on if isinstance(intents[index].depends_on, int) else index - 1
    return intents[k] if 0 <= k < len(intents) and k != index else None


def first_choices(intents: list) -> list:
    return [f for n, i in enumerate(intents) if i.condition == "only_if_first_unavailable"
            for f in [_first_choice(intents, n)] if f is not None]


def condition_problems(args: dict, results: list[dict], intents: list) -> list[dict]:
    """A booking the resident wants only if their first choice is not available may be proposed only after the
    first choice was checked and found not free (MS-06, X3-03)."""
    problems = []
    for n, i in enumerate(intents):
        first = _first_choice(intents, n) if i.condition == "only_if_first_unavailable" else None
        if first is None or i.name != "book_amenity" or not _same_slot(i.slots, args) or not first.slots.get("date"):
            continue
        want = {"amenity": first.slots.get("amenity") or args["amenity"], "date": first.slots["date"],
                "slot": first.slots.get("slot") or args["slot"]}
        avail = latest(results, "check_availability", amenity=want["amenity"], date=want["date"])
        if avail is None or avail["status"] == "ERROR":
            problems.append({"code": "PRECONDITION", "message": f"the resident wants this only if {want['slot']} on "
                             f"{want['date']} is not available: check that first",
                             "call": {"tool": "check_availability", "args": want}})
        elif avail["status"] == "OK" and slot_status(avail["result"], want["slot"]) == "FREE" and \
                avail["result"]["booking_window"]["ok"]:
            problems.append({"code": "CONDITION", "message": f"the resident wants {args['date']} only if their first "
                             f"choice is not available, and {want['slot']} on {fmt_day(want['date'])} is FREE: "
                             f"propose book_amenity {json.dumps(want)} instead"})
    return problems


def matches_reference(booking: dict, intents: list, bookings: list[dict]) -> bool:
    """A cancellation must be the booking the resident named (by ID, or by amenity and date). Without a reference it
    is only unambiguous when the resident has exactly one upcoming booking."""
    refs = [i.slots.get("booking_ref") for i in intents if i.name in ("cancel_booking", "reschedule_booking")]
    named = [r for r in refs if r]
    if not named:
        upcoming = [b for b in bookings if "cancellable" in b and b.get("status") != "CANCELLED"]
        return len(upcoming) <= 1
    for ref in named:
        if isinstance(ref, str) and ref.strip().upper() == booking["booking_id"]:
            return True
        if isinstance(ref, dict):
            given = {k: v for k, v in ref.items() if k in ("amenity", "date", "slot") and v}
            if given and all(str(booking.get(k, "")).upper() == str(v).upper() for k, v in given.items()):
                return True
    return False


def incomplete(proposals: list[dict], intents: list) -> list[dict]:
    """Proposals that would do only part of what the resident asked go back to the planner:
    * a guest-room stay of several nights needs one booking per night (else a shorter stay would be confirmed);
    * a move needs the new booking first and then the cancellation of the old one. A cancellation alone would
      leave the resident with no booking; a new booking alone would leave them with two."""
    def problem(message):
        return {"code": "INCOMPLETE", "message": message}

    problems = []
    booked = {p["args"]["date"] for p in proposals if p["tool"] == "book_amenity" and
              p["args"].get("amenity") == "GUEST_ROOM"}
    for i in intents:
        s = i.slots
        if i.name != "book_amenity" or s.get("amenity") != "GUEST_ROOM" or not s.get("date"):
            continue
        try:
            nights = int(s.get("nights") or 1)
            first = date.fromisoformat(s["date"])
        except (TypeError, ValueError):
            continue
        dates = [(first + timedelta(days=k)).isoformat() for k in range(nights)]
        missing = [d for d in dates if d not in booked]
        if nights > 1 and missing and len(missing) < nights:
            problems.append(problem(f"the resident asked for {nights} nights ({', '.join(dates)}); check availability "
                                    f"for each night and propose one book_amenity per night in the same proposal "
                                    f"(missing: {', '.join(missing)})"))
    if any(i.name == "reschedule_booking" for i in intents):
        tools = [p["tool"] for p in proposals]
        books = [k for k, t in enumerate(tools) if t == "book_amenity"]
        cancels = [k for k, t in enumerate(tools) if t == "cancel_booking"]
        if cancels and not books:
            problems.append(problem("a move needs the new booking too: check availability (and dues for a paid "
                                    "amenity) for the new date, then propose book_amenity first and cancel_booking "
                                    "second. If the new slot cannot be booked, do not cancel: finish with final "
                                    "answer"))
        elif books and not cancels:
            problems.append(problem("a move also cancels the old booking: propose cancel_booking for it after the "
                                    "new booking. If the old booking cannot be cancelled, finish with final answer "
                                    "and ask whether to keep both"))
        elif books and cancels and min(cancels) < max(books):
            problems.append(problem("propose the new booking first and the cancellation second, so the resident is "
                                    "never left without a booking"))
    # "Cancel X and book Y instead": Y is wanted only in place of X, so it is never proposed alone (MA-03, where X
    # is past its cancellation cut-off): alone it would leave the resident with two bookings.
    for n, i in enumerate(intents):
        first = _first_choice(intents, n) if i.condition == "instead_of_first" and i.name == "book_amenity" else None
        if first is None or first.name != "cancel_booking":
            continue
        if any(p["tool"] == "book_amenity" and _same_slot(i.slots, p["args"]) for p in proposals) and \
                not any(p["tool"] == "cancel_booking" for p in proposals):
            problems.append(problem("the resident wants this booking only instead of the booking they asked to "
                                    "cancel, and that cancellation is not in the proposal: do not book it alone. If "
                                    "the old booking cannot be cancelled, finish with final answer, say why, and ask "
                                    "whether they still want the new booking as an extra one"))
    return problems


def precheck(tool: str, args: dict, results: list[dict], intents: list,
             unavailable: set[str] = frozenset()) -> list[dict]:
    """Why a proposed change must not be put to the resident (empty list = OK to ask for confirmation).
    PRECONDITION and NOT_REQUESTED are instructions for the planner; the other codes are facts for the reply.
    A PRECONDITION also names the read call that is missing, so code can run it (required_checks())."""
    def problem(code, message, call=None):
        return {"code": code, "message": message, **({"call": call} if call else {})}

    if tool in unavailable:
        return [problem("UNAVAILABLE", f"{tool} failed 3 times in a row, so it will not be called again this "
                                       f"session")]
    if not requested(tool, args, intents):
        return [problem("NOT_REQUESTED", f"the resident did not ask for {tool} {json.dumps(args)}; leave it out (do "
                                         f"not choose for them). If nothing is left to propose, finish with final "
                                         f"answer and offer the options")]
    problems = []
    if tool == "book_amenity":
        amenity, day, slot = args["amenity"], args["date"], args["slot"]
        avail = latest(results, "check_availability", amenity=amenity, date=day)
        if avail is None or avail["status"] == "ERROR":
            # A call rejected for its arguments is not a check: it is run again with the proposal's arguments.
            problems.append(problem("PRECONDITION", f"call check_availability for {amenity} on {day} first",
                                    {"tool": "check_availability", "args": dict(args)}))
        elif avail["status"] != "OK":
            problems.append(problem("AVAILABILITY_UNKNOWN", f"availability for {amenity} on {day} could not be "
                                                            f"checked, so it cannot be booked now"))
        else:
            res = avail["result"]
            status = slot_status(res, slot)
            if status is None:
                problems.append(problem("PRECONDITION", f"call check_availability for {amenity} on {day} with slot "
                                                        f"{slot}", {"tool": "check_availability", "args": dict(args)}))
            elif status != "FREE":
                problems.append(problem(f"SLOT_{status}", f"{slot} on {fmt_day(day)} is {status}"))
            if not res["booking_window"]["ok"]:
                problems.append(problem("OUT_OF_WINDOW", f"{fmt_day(day)} is outside the booking window"))
            if amenity == "CLUBHOUSE" and res.get("monthly_used", 0) >= res.get("monthly_cap", 99):
                problems.append(problem("CAP_REACHED", f"the flat already has {res['monthly_used']} clubhouse "
                                                       f"bookings that month (limit {res['monthly_cap']}), so no "
                                                       f"clubhouse slot on any day of that month can be booked"))
        problems += condition_problems(args, results, intents)
        if amenity in PAID:
            dues = latest(results, "check_dues")
            if dues is None or dues["status"] == "ERROR":
                problems.append(problem("PRECONDITION", "call check_dues first, with no arguments (paid amenity)",
                                        {"tool": "check_dues", "args": {}}))
            elif dues["status"] != "OK":
                problems.append(problem("DUES_UNKNOWN", "dues could not be checked, so a paid booking cannot be made "
                                                        "now"))
            elif dues["result"]["paid_bookings_blocked"]:
                problems.append(problem("DUES_BLOCKED", dues["result"]["summary"]))
    elif tool == "cancel_booking":
        listing = latest(results, "list_my_bookings")
        if listing is None or listing["status"] == "ERROR":
            problems.append(problem("PRECONDITION", "call list_my_bookings first",
                                    {"tool": "list_my_bookings", "args": {}}))
        elif listing["status"] != "OK":
            problems.append(problem("BOOKINGS_UNKNOWN", "the booking list could not be loaded, so nothing can be "
                                                        "cancelled now"))
        else:
            bookings = listing["result"]["bookings"]
            booking = next((b for b in bookings if b["booking_id"] == args["booking_id"]), None)
            if booking is None:
                problems.append(problem("NOT_FOUND", f"{args['booking_id']} is not one of this resident's upcoming "
                                                     f"bookings"))
            elif not matches_reference(booking, intents, bookings):
                problems.append(problem("NOT_REQUESTED", f"the resident did not ask to cancel {args['booking_id']}; "
                                                         f"do not choose for them - finish with final answer that "
                                                         f"lists their bookings and asks which one"))
            elif booking.get("cancellable") is False:
                problems.append(problem("CUTOFF", f"{args['booking_id']} cannot be cancelled: "
                                                  f"{booking.get('cancel_note')}"))
    elif tool == "raise_complaint":
        listing = latest(results, "list_my_complaints")
        if listing is None:
            problems.append(problem("PRECONDITION", "call list_my_complaints first (duplicate check)",
                                    {"tool": "list_my_complaints", "args": {}}))
        elif listing["status"] == "ERROR":
            # A rejected call (for example an unknown argument) is not a duplicate check. Only an unavailable
            # service lets the complaint go ahead unchecked, so a real problem is never left unreported.
            problems.append(problem("PRECONDITION", "the duplicate check failed; call list_my_complaints again "
                                                    "with only the 'status' argument",
                                    {"tool": "list_my_complaints", "args": {}}))
        elif listing["status"] == "OK":
            same = [c for c in listing["result"]["complaints"]
                    if c["category"] == args["category"] and c["status"] in ("OPEN", "IN_PROGRESS")]
            if same:
                problems.append(problem("DUPLICATE_OPEN", f"{same[0]['complaint_id']} is already open for "
                                                          f"{args['category']} ({same[0]['description']})"))
    return problems


def current(results: list[dict]) -> list[dict]:
    """The results that still describe the records. A read made before a change that succeeded later in the session
    (a booking made or cancelled, a complaint raised) may be out of date - the monthly count, a booking list, the
    open complaints - so it no longer counts as a check, and code reads again (required_checks())."""
    last = max((i for i, r in enumerate(results) if r.get("tool") in CHANGE_TOOLS and r.get("status") == "OK"),
               default=-1)
    return results[last + 1:]


def check_proposals(registry, proposals: list, results: list[dict], intents: list,
                    unavailable: set[str]) -> tuple[list[dict], list[dict], list[dict]]:
    """Validate the arguments of every proposed change and run precheck() and incomplete() on the whole proposal,
    against the results that are still current (current()).
    A change the resident did not ask for (NOT_REQUESTED, and nothing else wrong with it) is dropped when the rest
    of the proposal passes every check: the resident is then asked to confirm only what they asked for, instead of
    the whole proposal going back to the planner. Returns (accepted, problems, dropped)."""
    results = current(results)
    accepted, problems, entries = [], [], []
    for p in proposals:
        tool = p.get("tool") if isinstance(p, dict) else None
        spec = registry.get(tool)
        if spec is None or spec.kind != "change":
            problems.append({"code": "INVALID", "message": f"{tool} is not a CHANGE tool"})
            entries.append(None)
            continue
        try:
            args = registry.validate_args(tool, p.get("args"))
        except ToolError as e:
            problems.append({"code": "INVALID", "message": f"{tool}: {e.message}{_id_hint(tool, results)}"})
            entries.append(None)
            continue
        own = precheck(tool, args, results, intents, unavailable)
        problems += own
        accepted.append({"tool": tool, "args": args})
        entries.append((accepted[-1], own))
    problems += incomplete(accepted, intents)
    valid = [i for i, e in enumerate(entries) if e is not None]
    extras = [i for i in valid if entries[i][1] and all(x["code"] == "NOT_REQUESTED" for x in entries[i][1])]
    rest = [i for i in valid if i not in extras]
    if extras and len(valid) == len(entries) and rest and all(not entries[i][1] for i in rest):
        kept = [entries[i][0] for i in rest]
        if not incomplete(kept, intents):
            return kept, [], [{**entries[i][0], "problems": entries[i][1]} for i in extras]
    return accepted, problems, []


def _id_hint(tool: str, results: list[dict]) -> str:
    """A cancellation with an ID that is not a booking ID (MS-04: the planner made up "GR-101"): where the real one
    comes from, so the next step can look it up instead of guessing again."""
    if tool != "cancel_booking":
        return ""
    listing = latest(results, "list_my_bookings")
    if listing is None or listing.get("status") != "OK":
        return "; a booking's ID comes from the resident's booking list: call list_my_bookings first"
    found = [f"{b['booking_id']} ({b['amenity']}, {b.get('day')}, {b.get('slot')})"
             for b in listing["result"].get("bookings", [])]
    return f"; this resident's upcoming bookings are: {', '.join(found) or 'none'}"


def required_checks(problems: list[dict], made: set[str]) -> list[dict]:
    """The read calls a proposal still needs when nothing else stops it. Code runs them instead of spending planner
    steps on a check every booking, cancellation or complaint needs anyway (a call already made is not repeated)."""
    if not problems or any(p["code"] != "PRECONDITION" or "call" not in p for p in problems):
        return []
    calls = []
    for p in problems:
        key = f"{p['call']['tool']}:{json.dumps(p['call']['args'], sort_keys=True)}"
        if key not in made and p["call"] not in calls:
            calls.append(p["call"])
    return calls


def understood(nlu) -> list[dict]:
    """The structured request as the planners see it. The nights of a guest-room stay are worked out in code, so the
    planner does not have to count them (it checked and booked the check-out day too)."""
    intents = nlu.to_dict()["intents"]
    for i in intents:
        s = i.get("slots", {})
        if i["name"] != "book_amenity" or s.get("amenity") != "GUEST_ROOM" or not s.get("date"):
            continue
        try:
            nights, first = int(s.get("nights") or 1), date.fromisoformat(s["date"])
        except (TypeError, ValueError):
            continue
        if nights > 1:
            i["nights_to_book"] = [(first + timedelta(days=k)).isoformat() for k in range(nights)]
            i["check_out_day"] = (first + timedelta(days=nights)).isoformat()
    return intents


class ReActAgent:
    adapts = True  # re-plans after a failed confirmed change or a failed direct read (see seed in run())

    def __init__(self, llm, executor, registry, prompts: dict, settings, log, context, catalog: dict):
        self.llm = llm
        self.executor = executor
        self.registry = registry
        self.system = prompts["system_prompt"]
        self.planner = prompts["planner_prompt"].replace("{tools}", registry.describe())
        self.settings = settings
        self.log = log
        self.context = context
        self.catalog = catalog

    def run(self, *, user_text: str, nlu, state, now: datetime, memory_text: str, flat_id: str,
            seed: list[dict] = (), history: str | None = None, notes: str = "",
            notes_title: str = "Session notes") -> AgentResult:
        """seed: tool results ServiceMate already got in this turn without the planner (a confirmed change that
        failed, or a direct read that returned an error). They become the first steps, so the loop starts from
        them: this is how the plan adapts to an error instead of stopping or repeating the call.
        history, notes: the short-term memory chosen by the conversation manager's strategy (short_term.py)."""
        steps: list[dict] = []
        turn_results: list[dict] = []
        blocked: list[dict] = []
        earlier = [o for o in state.observations if o["turn"] < state.turn][-6:]
        made: dict[str, dict] = {}
        repeats: dict[str, int] = {}
        if history is None:
            history = "\n".join(f"{m['role']}: {m['text']}" for m in
                                state.last_messages(self.settings.history_window_messages + 1)[:-1]) or "none"
        short_term = (notes, notes_title)
        for entry in seed:
            args = entry.get("args", {})
            obs = {k: v for k, v in entry.items() if k not in ("turn", "args")}
            spec = self.registry.get(entry["tool"])
            done_by = "the resident confirmed it and ServiceMate ran it" if spec and spec.kind == "change" else \
                "ServiceMate ran it directly"
            # A hint for the planner only (the reply gets the plain result): what usually comes next.
            if spec and spec.kind == "change" and entry.get("status") == "ERROR":
                obs["next"] = ("nothing was changed; check what is still possible (for example check_availability for "
                               "the same amenity and date), then finish with final answer")
            elif spec and entry.get("error") == "NOT_FOUND":
                lister = "list_my_complaints" if entry["tool"] == "get_complaint_status" else "list_my_bookings"
                obs["next"] = f"that ID is not one of this resident's: call {lister} so the reply can show their own"
            steps.append({"step": len(steps) + 1, "thought": f"({done_by})",
                          "action": {"tool": entry["tool"], "args": args}, "observation": obs})
            turn_results.append(entry)
            if spec and spec.kind == "read":
                made[f"{entry['tool']}:{json.dumps(args, sort_keys=True)}"] = obs

        def result(kind, reason, proposals=()):
            return AgentResult(kind, steps, list(proposals), turn_results, reason, blocked)

        first = len(steps) + 1
        for n in range(first, first + self.settings.max_agent_steps):
            data, raw = self._think(n, user_text, nlu, now, memory_text, flat_id, history, earlier, steps, short_term)
            if data is None:
                steps.append({"step": n, "thought": "", "error": raw})
                continue
            thought = str(data.get("thought", ""))[:300]
            step = {"step": n, "thought": thought}
            if isinstance(data.get("action"), dict):
                tool = data["action"].get("tool")
                spec = self.registry.get(tool)
                if spec is not None and spec.kind == "change":
                    data = {"propose": [data["action"]]}
                else:
                    args = data["action"].get("args") or {}
                    step["action"] = {"tool": tool, "args": args}
                    key = f"{tool}:{json.dumps(args, sort_keys=True)}"
                    if key in made:
                        repeats[key] = repeats.get(key, 0) + 1
                        step["observation"] = {**made[key], "note": "already called; use this result"}
                        self.log.write("observation", stage="observe", component="agent.ReActAgent.run", step=n,
                                       tool=tool, status="REPEAT_BLOCKED", observation=step["observation"],
                                       observation_tokens=0)
                        steps.append(step)
                        if repeats[key] >= 2:
                            return result("answer", "repeated the same call twice")
                        continue
                    outcome = self.executor.call(tool, args, caller="agent.ReActAgent.run")
                    entry = record_observation(self.log, self.llm, state, outcome, component="agent.ReActAgent.run",
                                               step=n)
                    turn_results.append(entry)
                    made[key] = outcome.observation()
                    step["observation"] = made[key]
                    steps.append(step)
                    continue
            if "propose" in data:
                proposals = data["propose"] if isinstance(data["propose"], list) else [data["propose"]]
                if not proposals:
                    # An empty proposal is the planner deciding that nothing should change (Qwen3-1.7B in Task 5,
                    # FT-05 and FT-07): answer from what was found instead of asking to confirm nothing.
                    step["final"] = "answer"
                    step["note"] = "empty proposal: nothing to change"
                    steps.append(step)
                    return result("answer", "empty proposal: nothing to change")
                unavailable = {t for t in self.registry.names() if self.executor.breaker.is_open(t)}
                accepted, problems, dropped = check_proposals(self.registry, proposals, earlier + turn_results,
                                                              nlu.intents, unavailable)
                needed = required_checks(problems, set(made))
                if needed:
                    step["checks_by_code"] = self._run_checks(needed, state, n, made, turn_results)
                    unavailable = {t for t in self.registry.names() if self.executor.breaker.is_open(t)}
                    accepted, problems, dropped = check_proposals(self.registry, proposals, earlier + turn_results,
                                                                  nlu.intents, unavailable)
                if dropped:
                    step["dropped_by_code"] = dropped
                    self.log.write("proposal_trimmed", stage="plan", component="agent.check_proposals", step=n,
                                   kept=accepted, dropped=dropped)
                step["propose"] = accepted or proposals
                if problems:
                    blocked += [p for p in problems if p["code"] not in INTERNAL_CODES]
                    # What the planner proposed, invalid parts included: [book, cancel GR-101] and then [book] are
                    # two different attempts, not one repeated.
                    key = json.dumps(proposals, sort_keys=True, default=str)
                    repeats[key] = repeats.get(key, 0) + 1
                    step["observation"] = {"status": "REJECTED", "problems": [p["message"] for p in problems],
                                           "message": "Do not propose this. Fix it, or finish with final answer."}
                    self.log.write("proposal_rejected", stage="plan", component="agent.precheck", step=n,
                                   proposals=step["propose"], problems=problems)
                    steps.append(step)
                    if repeats[key] >= 2:
                        return result("answer", "the same proposal was rejected twice")
                    continue
                for p in accepted:
                    p["summary"] = summarize(p["tool"], p["args"], self.catalog, earlier + turn_results, flat_id)
                steps.append(step)
                return result("needs_confirmation", "change needs confirmation", accepted)
            final = data.get("final")
            if isinstance(final, str) and final.strip():
                kind = "refuse" if final.strip().lower() == "refuse" else "answer"
                step["final"] = kind
                steps.append(step)
                return result(kind, f"final: {kind}")
            step["observation"] = {"status": "ERROR", "message": "Use one of the allowed JSON forms."}
            steps.append(step)
        return result("gave_up", f"reached {self.settings.max_agent_steps} steps")

    def _run_checks(self, calls: list[dict], state, n: int, made: dict, turn_results: list[dict]) -> list[dict]:
        """Run the read calls a proposal still needs (required_checks()) and record them like any other step."""
        self.log.write("required_checks", stage="act", component="agent.ReActAgent._run_checks", step=n, calls=calls)
        done = []
        for call in calls:
            outcome = self.executor.call(call["tool"], call["args"], caller="agent.ReActAgent._run_checks")
            entry = record_observation(self.log, self.llm, state, outcome, component="agent.ReActAgent._run_checks",
                                       step=n, note="required check run by code before the proposal")
            turn_results.append(entry)
            made[f"{call['tool']}:{json.dumps(call['args'], sort_keys=True)}"] = outcome.observation()
            done.append({"tool": call["tool"], "args": call["args"], "status": entry["status"]})
        return done

    def _think(self, n, user_text, nlu, now, memory_text, flat_id, history, earlier, steps, short_term=("", "")):
        lines = []
        for s in steps:
            parts = [f"{s['step']}. thought: {s.get('thought', '')}"]
            if "action" in s:
                parts.append(f"action: {s['action']['tool']} {json.dumps(s['action']['args'])}")
            if "propose" in s:
                parts.append(f"propose: {json.dumps(s['propose'], ensure_ascii=False)}")
            if "checks_by_code" in s:
                parts.append(f"checks run by code: {json.dumps(s['checks_by_code'], ensure_ascii=False)}")
            if "observation" in s:
                parts.append(f"observation: {json.dumps(s['observation'], ensure_ascii=False)}")
            if "error" in s:
                parts.append(f"error: {s['error']}. Reply with one JSON object in an allowed form.")
            lines.append(" | ".join(parts))
        earlier_text = "\n".join(json.dumps({k: v for k, v in o.items() if k != "turn"}, ensure_ascii=False)
                                 for o in earlier) or "none"
        notes = [Part("notes", short_term[0], short_term[1], cuttable=True)] if short_term[0] else []
        messages, counts, cuts = self.context.build(
            [Part("system", self.system), Part("planner", self.planner)],
            [Part("today", f"{now:%a} {now.date().isoformat()} {now:%H:%M}. Resident's flat: {flat_id}.", "Today"),
             Part("memory", memory_text, "Saved memory", cuttable=True)] + notes +
            [Part("history", history, "Conversation so far", cuttable=True),
             Part("earlier_results", earlier_text, "Tool results from earlier in this session", cuttable=True),
             Part("request", json.dumps(user_text, ensure_ascii=False), "Request"),
             Part("understood", json.dumps(understood(nlu), ensure_ascii=False), "Understood as"),
             Part("steps", "\n".join(lines) or "none yet", "Steps so far"),
             Part("next", "Next step (one JSON object):")])
        result = self.llm.chat(messages, temperature=self.settings.temperature_plan,
                               max_tokens=self.settings.max_tokens_plan, json_only=True)
        data, error, fixed = extract_json(result.text)
        self.log.write("llm_call", stage="plan", component="agent.ReActAgent._think", step=n, model=result.model,
                       prompt_tokens=result.prompt_tokens, cached_tokens=result.cached_tokens,
                       completion_tokens=result.completion_tokens,
                       latency_ms=result.latency_ms, finish_reason=result.finish_reason, parts_tokens=counts,
                       cuts=cuts, budget=self.context.last, output=result.text, parse_error=error, json_repaired=fixed,
                       prompt=messages)
        return data, (error or result.text)
