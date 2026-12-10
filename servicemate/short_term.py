"""Short-term memory: what the planner and the reply step see of the current session.

The whole session stays in the conversation state (state.history); a strategy decides what goes into each prompt
(settings.stm_strategy):
  window  - the last k messages (k = settings.history_window_messages)
  full    - every message of the session
  notes   - the last k messages plus the session notes: the facts of this session the resident may refer back to,
            kept by code in the conversation state (bookings with their time, ID, purpose and guests; tickets with
            their visit time; cancellations; changes that failed). No extra LLM call.
  summary - the last k messages plus a running summary of the older ones, which the LLM rewrites when messages
            leave the window (one extra call per turn once the window is full).
The understand step always sees only the last assistant message and the open request (nlu.Understander), so its
prompt does not grow with the session.

The notes are kept in every strategy, because long-term memory takes the purpose and guest count of a booking from
them; only the notes strategy shows them to the LLM.
"""
from __future__ import annotations

import json
import re

from .context import Part
from .dates import fmt_day

STRATEGIES = ("window", "full", "notes", "summary")
GUEST_COUNT = re.compile(r"\b(\d{1,3})\s+(?:guests|people|persons|of us)\b", re.I)
SUMMARY_INSTRUCTIONS = (
    "You keep a running summary of a chat between a resident and ServiceMate, the helpdesk of a housing society. "
    "Rewrite the summary so it also covers the new messages. Keep every booking and ticket ID, day, time, amount, "
    "purpose and number the resident gave, what was done and what was not done. Do not add anything that is not in "
    "the messages. Plain sentences, at most 120 words.")


class ShortTermMemory:
    def __init__(self, strategy: str, window: int, catalog: dict, *, llm=None, log=None, context=None,
                 max_tokens: int = 200):
        if strategy not in STRATEGIES:
            raise ValueError(f"unknown short-term memory strategy '{strategy}' (use {', '.join(STRATEGIES)})")
        self.strategy = strategy
        self.window = window
        self.catalog = catalog
        self.llm = llm
        self.log = log
        self.context = context
        self.max_tokens = max_tokens

    # ------------------------------------------------------------------ what the prompts get
    def history(self, state) -> list[dict]:
        """Earlier messages of this session shown in prompts (the current message is passed separately)."""
        earlier = state.history[:-1]
        if self.strategy == "full":
            return earlier
        return earlier[-self.window:] if self.window > 0 else []

    def history_text(self, state) -> str:
        return "\n".join(f"{m['role']}: {m['text']}" for m in self.history(state)) or "none"

    @property
    def notes_title(self) -> str:
        return "Summary of the earlier conversation" if self.strategy == "summary" else "Session notes"

    def notes_text(self, state) -> str:
        """The notes part of a prompt: the session notes (notes) or the running summary (summary), else empty."""
        if self.strategy == "notes":
            return render_notes(state, self.catalog)
        if self.strategy == "summary":
            return state.summary or ""
        return ""

    # ------------------------------------------------------------------ keeping the session notes
    def note_request(self, state, nlu, text: str = "") -> list[str]:
        """Record what the resident said about a booking (amenity, day, slot, purpose) and the guest count; the
        booking last talked about is the one in focus. A guest count in the message is noted even when the understand
        step did not label it (it often reads "we'll be about 40 guests" as a new booking)."""
        changed = []
        counted = next((int(i.slots["guest_count"]) for i in nlu.intents
                        if i.name == "provide_info" and i.slots.get("guest_count")), None)
        if counted is None and (said := GUEST_COUNT.search(text)):
            counted = int(said.group(1))
        for intent in nlu.intents:
            s = intent.slots
            if intent.name in ("book_amenity", "check_availability") and s.get("amenity") and s.get("date"):
                key = _subject(state, s["amenity"], s["date"], s.get("slot"), state.turn)
                note = state.notes[key]
                if s.get("purpose"):
                    note["purpose"] = clean_purpose(str(s["purpose"]))
                note["turn"] = state.turn
                state.focus = key
                changed.append(key)
        if counted:
            note = state.notes.get(state.focus or "")
            if note and note["kind"] == "booking":
                note["guests"] = counted
                note["turn"] = state.turn
                changed.append(state.focus)
            else:
                state.notes["said:guests"] = {"kind": "said", "text": f"about {counted} guests expected",
                                              "turn": state.turn}
                changed.append("said:guests")
        return list(dict.fromkeys(changed))

    def note_actions(self, state, actions) -> list[str]:
        """Record the outcome of confirmed changes (with the IDs the tools returned)."""
        changed = []
        for a in actions:
            result = (a.result or {}).get("result") or {}
            if a.tool in ("book_amenity", "cancel_booking"):
                args = {**a.args, **{k: result[k] for k in ("amenity", "date", "slot") if result.get(k)}}
                if not args.get("amenity") or not args.get("date"):
                    continue
                key = _subject(state, args["amenity"], args["date"], args.get("slot"), state.turn)
                note = state.notes[key]
                if a.status == "DONE":
                    note["status"] = "booked" if a.tool == "book_amenity" else "cancelled"
                    note["booking_id"] = result.get("booking_id") or note.get("booking_id")
                else:
                    verb = "book" if a.tool == "book_amenity" else "cancel"
                    note["status"] = f"could not {verb}: {(a.result or {}).get('message') or a.status.lower()}"
                note["turn"] = state.turn
                state.focus = key
                changed.append(key)
            elif a.tool == "raise_complaint":
                key = f"complaint:{result.get('complaint_id') or a.action_id}"
                state.notes[key] = {"kind": "complaint", "turn": state.turn,
                                    "complaint_id": result.get("complaint_id"),
                                    "category": a.args.get("category"), "description": a.args.get("description"),
                                    "location": result.get("location") or a.args.get("location"),
                                    "visit_by": result.get("visit_by"),
                                    "status": "raised" if a.status == "DONE" else
                                    f"not raised: {(a.result or {}).get('message') or a.status.lower()}"}
                changed.append(key)
        return changed

    def booking_context(self, state, args: dict) -> dict:
        """What the resident said about this booking earlier in the session (purpose, guests), for long-term memory."""
        note = state.notes.get(_find_subject(state, args.get("amenity"), args.get("date"), args.get("slot")) or "")
        return {k: note[k] for k in ("purpose", "guests") if note and note.get(k)}

    def focus_booking(self, state) -> dict | None:
        note = state.notes.get(state.focus or "")
        return note if note and note["kind"] == "booking" else None

    # ------------------------------------------------------------------ the running summary
    def after_turn(self, state) -> None:
        """Summary strategy: fold the messages that just left the window into the running summary (one LLM call)."""
        if self.strategy != "summary":
            return
        start = max(0, len(state.history) - self.window)
        if start <= state.summary_upto:
            return
        leaving = state.history[state.summary_upto:start]
        messages, counts, cuts = self.context.build(
            [Part("instructions", SUMMARY_INSTRUCTIONS)],
            [Part("summary", state.summary or "none yet", "Summary so far"),
             Part("new", "\n".join(f"{m['role']}: {m['text']}" for m in leaving), "New messages"),
             Part("task", "The updated summary:")])
        result = self.llm.chat(messages, temperature=0.0, max_tokens=self.max_tokens)
        self.log.write("llm_call", stage="summarize", component="short_term.ShortTermMemory.after_turn",
                       model=result.model, prompt_tokens=result.prompt_tokens, cached_tokens=result.cached_tokens,
                       completion_tokens=result.completion_tokens, latency_ms=result.latency_ms,
                       finish_reason=result.finish_reason, parts_tokens=counts, cuts=cuts, output=result.text,
                       prompt=messages, messages_added=len(leaving))
        state.summary = result.text.strip()
        state.summary_upto = start


def clean_purpose(text: str) -> str:
    """The purpose as ServiceMate repeats it: "for my daughter's party" or "daughter's party" -> "your daughter's
    party"."""
    text = re.sub(r"^\s*(?:it'?s\s+|it\s+is\s+)?(?:for\s+)?", "", text.strip().rstrip("."), flags=re.I)
    text = re.sub(r"^my\b", "your", text, flags=re.I)
    return re.sub(r"^(?=(?:daughter|son|wife|husband|mother|father|mum|mom|dad|kids?|child|children|parents|"
                  r"friend|family|grand\w+)'s\b)", "your ", text, flags=re.I)


def _find_subject(state, amenity: str | None, day: str | None, slot: str | None) -> str | None:
    """The booking note for this amenity and day; a note without a slot matches any slot (and is completed later)."""
    for key, note in reversed(list(state.notes.items())):
        if note["kind"] == "booking" and note["amenity"] == amenity and note["date"] == day and \
                (slot is None or note.get("slot") in (None, slot)):
            return key
    return None


def _subject(state, amenity: str, day: str, slot: str | None, turn: int) -> str:
    key = _find_subject(state, amenity, day, slot)
    if key is None:
        key = f"booking:{amenity}:{day}:{slot or '-'}"
        state.notes[key] = {"kind": "booking", "amenity": amenity, "date": day, "slot": slot,
                            "status": "asked about", "turn": turn}
    elif slot and not state.notes[key].get("slot"):
        state.notes[key]["slot"] = slot
    return key


def render_note(note: dict, catalog: dict) -> str:
    """One note as a line: a booking with its time, status, ID, purpose and guests; a complaint with its visit."""
    if note["kind"] == "booking":
        amenity = catalog.get(note["amenity"], {})
        name = amenity.get("name", note["amenity"]).lower()
        when = fmt_day(note["date"])
        if note.get("slot") and note["slot"] in amenity.get("slots", {}):
            start, end = amenity["slots"][note["slot"]]
            when += f", {note['slot']} {start}-{end}" if note["amenity"] != "BADMINTON" else f", {start}-{end}"
        line = f"{name} on {when}: {note['status']}"
        if note.get("booking_id"):
            line += f" ({note['booking_id']})"
        if note.get("purpose"):
            line += f"; purpose: {note['purpose']}"
        if note.get("guests"):
            line += f"; about {note['guests']} guests"
        return line
    if note["kind"] == "complaint":
        line = f"complaint {note.get('complaint_id') or ''} ({note.get('category')}): {note.get('description')}"
        if note.get("location"):
            line += f", {note['location']}"
        line += f"; {note['status']}"
        if note.get("visit_by") and note["status"] == "raised":
            line += f", visit by {note['visit_by']}"
        return line
    return note["text"]


def render_notes(state, catalog: dict) -> str:
    """One line per note, oldest first, so a budget cut drops the oldest notes first."""
    return "\n".join(render_note(n, catalog) for n in sorted(state.notes.values(), key=lambda n: n["turn"]))


def notes_for_log(state) -> list[dict]:
    """The notes as data for the state snapshot in the log (the redactor masks personal details)."""
    return [json.loads(json.dumps(n)) for n in sorted(state.notes.values(), key=lambda n: n["turn"])]
