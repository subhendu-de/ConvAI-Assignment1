"""Own improvement (Task 6): follow up, in the resident's next session, a request the unreliable back-end stopped.

Why: under special challenge 4 a request can fail even though ServiceMate handled the failure correctly (an honest
reply, nothing changed twice). The resident then has to remember it, come back and start again, repeating every
detail: the first complaint in the brief ("they have to repeat the same details again and again"). ServiceMate
already keeps such a request as an episode in long-term memory (kind failed_request, Task 4); this module turns that
memory into a follow-up:

  record -> ConversationManager keeps the request with its tool and arguments: a confirmed change that ended
            unavailable, or a change request a required check could not run for (request_of(), needed_tools()).
            One episode per request (request_ref()).
  offer  -> in a later session, while the request is still possible (still_possible()), ServiceMate says what failed
            and asks whether to try again (offer_text()); at most once per session and in at most MAX_OFFERS sessions.
  accept -> "yes" or "try again" becomes the saved request again (as_intent()), which then runs the normal way: the
            checks first, then the confirmation question, then the change. Nothing changes without a new "yes".
  close  -> the episode records the end: DONE_LATER (with the new record's ID), FOUND_DONE (it had been done after
            all, for example an unconfirmed write that had gone through), FOLLOWED_UP (tried again, not done),
            DECLINED, EXPIRED (its day has passed) or LAPSED (offered MAX_OFFERS times without an answer).

A request holds nothing personal beyond the request itself, and is kept per resident like every other episode.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime

from .nlu import Intent
from .tools import ToolError

OPEN = ("NOT_DONE", "UNCONFIRMED")
MAX_OFFERS = 2
COMPLAINT_DAYS = 14
TALK = ("greeting", "goodbye", "provide_info", "recall_conversation")
ACCEPT_WORDS = re.compile(r"\b(?:try (?:it |that )?(?:again|once more|one more time)|retry|go ahead|please do|do it|"
                          r"check (?:it|that|again|now))\b", re.I)
# Words that make a second request of the same kind an addition ("and the next night too") or a replacement ("book the
# badminton court instead") of the offered one.
ADD_WORDS = re.compile(r"\b(?:also|too|as well|another|add|plus|in addition)\b", re.I)
INSTEAD_WORDS = re.compile(r"\b(?:instead|rather|make it|change (?:it|that)|move (?:it|that))\b", re.I)
SERVICE_NAMES = {"check_availability": "the availability check", "check_dues": "the dues service",
                 "list_my_bookings": "the booking list", "list_my_complaints": "the complaint list",
                 "book_amenity": "the booking system", "cancel_booking": "the booking system",
                 "raise_complaint": "the complaint system"}
# Codes of a proposal blocked because a service was down, as opposed to a rule saying no.
OUTAGE_CODES = {"UNAVAILABLE", "AVAILABILITY_UNKNOWN", "DUES_UNKNOWN", "BOOKINGS_UNKNOWN"}
BOOKING_ID = re.compile(r"BK-\d{4}", re.I)


def request_ref(tool: str, args: dict) -> str:
    """One episode per request: the same tool and arguments always give the same reference."""
    digest = hashlib.sha256(json.dumps({"tool": tool, "args": args}, sort_keys=True).encode("utf-8")).hexdigest()
    return f"REQ-{digest[:10]}"


def request_of(intent: Intent, registry, catalog: dict) -> tuple[str, dict] | None:
    """The change a request asks for, as (tool, checked arguments), if it is complete enough to run again later:
    one booking with amenity, date and slot (a stay of several nights is left out), a cancellation that names its
    booking ID, or a complaint with category and description. A request that depends on another one or has a
    condition ("book the 20th if the 19th is taken") means nothing on its own, so it is left out too."""
    s = intent.slots
    if intent.condition or intent.depends_on is not None:
        return None
    if intent.name == "book_amenity":
        try:
            nights = int(s.get("nights") or 1)
        except (TypeError, ValueError):
            return None
        if nights > 1 or not all(s.get(k) for k in ("amenity", "date", "slot")):
            return None
        tool, args = "book_amenity", {k: s[k] for k in ("amenity", "date", "slot")}
    elif intent.name == "cancel_booking" and isinstance(s.get("booking_ref"), str) and \
            BOOKING_ID.fullmatch(s["booking_ref"].strip()):
        tool, args = "cancel_booking", {"booking_id": s["booking_ref"].strip().upper()}
    elif intent.name == "raise_complaint" and s.get("category") and s.get("description"):
        tool, args = "raise_complaint", {k: s[k] for k in ("category", "description", "location") if s.get(k)}
    else:
        return None
    try:
        args = registry.validate_args(tool, args)
    except ToolError:
        return None
    if tool == "book_amenity" and args["slot"] not in catalog.get(args["amenity"], {}).get("slots", {}):
        return None
    return tool, args


def needed_tools(tool: str, args: dict, catalog: dict) -> list[str]:
    """The tools a change cannot go ahead without (a complaint goes ahead even if its duplicate check is down)."""
    if tool == "book_amenity":
        return ["check_availability"] + (["check_dues"] if catalog[args["amenity"]]["paid"] else []) + ["book_amenity"]
    if tool == "cancel_booking":
        return ["list_my_bookings", "cancel_booking"]
    return ["raise_complaint"]


def still_possible(episode: dict, now: datetime, catalog: dict) -> bool:
    """A booking only before its slot starts, a cancellation only before the booking's day, a complaint for two
    weeks. (Rules such as the booking window or the cancellation cut-off are checked again when it runs.)"""
    data = episode["data"]
    tool, args = data.get("tool"), data.get("args") or {}
    if tool == "book_amenity":
        slots = catalog.get(args.get("amenity"), {}).get("slots", {})
        if args.get("slot") not in slots:
            return False
        return datetime.fromisoformat(f"{args['date']}T{slots[args['slot']][0]}") > now
    if tool == "cancel_booking":
        day = episode.get("event_date")
        return day is None or date.fromisoformat(day) > now.date()
    if tool == "raise_complaint":
        return (now.date() - date.fromisoformat(data["on"])).days <= COMPLAINT_DAYS
    return False


def offer_text(episode: dict, short_day) -> str:
    data = episode["data"]
    on = short_day(data["on"])
    if data.get("outcome") == "unconfirmed":
        return (f"Last time, on {on}, I tried to {data['action']}, but {data['reason']} and I couldn't confirm "
                f"whether it went through. Would you like me to check now, and try again if it isn't there?")
    return (f"Last time, on {on}, I couldn't {data['action']} because {data['reason']}, so nothing was done. "
            f"Would you like me to try again now?")


def as_intent(offer: dict) -> Intent:
    """The saved request as the understand step would have written it."""
    tool, args = offer["tool"], offer["args"]
    if tool == "book_amenity":
        return Intent("book_amenity", {k: args[k] for k in ("amenity", "date", "slot")})
    if tool == "cancel_booking":
        return Intent("cancel_booking", {"booking_ref": args["booking_id"]})
    return Intent("raise_complaint", {k: args[k] for k in ("category", "description", "location") if args.get(k)})


def restates(intent: Intent, offer: dict) -> bool:
    expected = as_intent(offer)
    return intent.name == expected.name and all(intent.slots.get(k) in (None, v) for k, v in expected.slots.items())


def same_target(intent: Intent, offer: dict) -> bool:
    """The same kind of request for the same thing, details aside: a booking of the same amenity, a complaint of the
    same category. (Another booking ID is another cancellation, not a change of this one.)"""
    expected = as_intent(offer)
    if intent.name != expected.name or intent.name == "cancel_booking":
        return False
    key = "amenity" if intent.name == "book_amenity" else "category"
    return intent.slots.get(key) in (None, expected.slots.get(key))


def answer(nlu, text: str, offer: dict) -> tuple[str, list[Intent]]:
    """How the resident answered the offer, and the other requests in the message:
      change  - the offered request with other details ("yes, but the 13th"): it runs as the resident said it;
      decline - "no", or another request of the same kind in its place ("book the badminton court instead");
      accept  - "yes", "try again", or the offered request repeated; a request of the same kind said to come in
                addition ("and the next night too") runs with it;
      other   - anything else (the offer stays open for a later session).
    A "yes" that the understand step's checks set aside because nothing was pending in the session
    (STRAY_CONFIRMATION) still answers the offer, and an exception request read into an answer to the offer is dropped
    as noise of the understand step: the offer asks for nothing a rule could bend (seen in the Task 6 smoke run, where
    "Yes, please try again." came back with a policy_exception "waive the late fee")."""
    said = nlu.confirmation or next((x.get("value") for x in nlu.issues if x.get("code") == "STRAY_CONFIRMATION"),
                                    None)
    expected = as_intent(offer)
    tasks = [i for i in nlu.intents if i.name not in TALK]
    restated = [i for i in tasks if restates(i, offer)]
    same_kind = [i for i in tasks if i not in restated and i.name == expected.name]
    rest = [i for i in tasks if i not in restated + same_kind and i.name != "policy_exception"]
    if same_kind and not ADD_WORDS.search(text):
        if any(same_target(i, offer) for i in same_kind):
            return "change", [i for i in same_kind if not same_target(i, offer)] + rest
        if INSTEAD_WORDS.search(text):
            return "decline", same_kind + rest
    if said == "no":
        return "decline", same_kind + rest
    if said == "yes" or ACCEPT_WORDS.search(text) or restated:
        return "accept", same_kind + rest
    return "other", same_kind + rest
