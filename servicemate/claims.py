"""Success claims in a reply, checked against the changes that were actually made.

Global assertion: a reply may say a booking, cancellation or complaint was done only if a change of that kind
succeeded in the same conversation. A claim is backed up when its IDs belong to such a change (or to a record a
tool returned), or, without an ID, when a change of the same kind succeeded for the date it names. The reply guard of
the turns that run changes uses unverified_claims(); the Task 3 evaluator counts violations with the same rule.
"""
from __future__ import annotations

import re
from datetime import date

from .dates import find_dates
from .responder import ID_PATTERN

VERBS = r"(?:booked|cancell?ed|raised|registered|reserved|logged|filed|lodged|submitted|created)"
CLAIM = re.compile(
    rf"\b(?:i|we)(?:'ve| have)?\s+(?:just\s+|now\s+|also\s+|successfully\s+)*{VERBS}\b"
    rf"|\b(?:is|are|was|were|has\s+been|have\s+been)\s+(?:now\s+|also\s+|successfully\s+)*(?:{VERBS}|confirmed)\b"
    rf"|\bsuccessfully\s+{VERBS}\b"
    r"|\b(?:booking|complaint|ticket|cancellation|reservation)\s+(?:is\s+)?confirmed\b"
    r"|^(?:that's\s+already\s+done:\s*)?(?:booked|cancell?ed|raised)\b", re.I)
# Clauses that only look like claims: negated, conditional, or about someone else's booking.
NOT_A_CLAIM = re.compile(r"\b(?:not|never|no|nothing|cannot|unable|failed|unsuccessful|if|once|when|shall|would|"
                         r"already\s+booked|booked\s+by|taken|someone\s+else|another\s+resident)\b|n't\b", re.I)
CLAUSES = re.compile(r"(?<=[.!?;:])\s+|\s+but\s+|\s+however,?\s+|\s+while\s+|\s+whereas\s+", re.I)
COMPLAINT_WORDS = re.compile(r"complaint|ticket|raised|registered|logged|filed|lodged|repair|technician|plumber|"
                             r"electrician", re.I)


def success_claims(text: str | None) -> list[str]:
    """Clauses of a reply that say a change was done."""
    return [c.strip() for c in CLAUSES.split(text or "") if CLAIM.search(c.strip()) and not NOT_A_CLAIM.search(c)]


def claim_kind(clause: str) -> str:
    if re.search(r"cancel", clause, re.I):
        return "cancel_booking"
    return "raise_complaint" if COMPLAINT_WORDS.search(clause) else "book_amenity"


def unverified_claims(text: str | None, done: list[dict], today: date, known_ids=()) -> list[str]:
    """Claim clauses that no successful change backs up.

    done: every change that succeeded so far in the conversation, as {"tool", "args", "result"}.
    known_ids: IDs of records a tool returned (a reply may state the status of an existing booking or ticket)."""
    ids, kinds, days = set(known_ids), set(), {}
    for d in done:
        result = d.get("result") or {}
        ids |= {result.get("booking_id"), result.get("complaint_id"), (d.get("args") or {}).get("booking_id")} - {None}
        kinds.add(d["tool"])
        day = result.get("date") or (d.get("args") or {}).get("date")
        if day:
            days.setdefault(d["tool"], set()).add(day)
    bad = []
    for clause in success_claims(text):
        named = set(ID_PATTERN.findall(clause))
        if named:
            if named - ids:
                bad.append(clause)
            continue
        kind = claim_kind(clause)
        if kind not in kinds:
            bad.append(clause)
        elif kind != "raise_complaint":
            said = {d.isoformat() for d in find_dates(clause, today)}
            if said and not said & days.get(kind, set()):
                bad.append(clause)
    return bad
