"""Conversation state kept outside the LLM and saved to disk after every step, so a session survives a restart."""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

AWAITING = "AWAITING_CONFIRMATION"
EXECUTING = "EXECUTING"
FINAL_STATUSES = ("DONE", "FAILED", "UNAVAILABLE", "DECLINED", "SKIPPED")


@dataclass
class PendingAction:
    """A change the resident has to confirm. The idempotency key is created when the resident says yes and is
    saved before the first attempt, so a retry or a post-restart resume reuses it."""

    action_id: str
    tool: str
    args: dict
    summary: str
    status: str = AWAITING
    depends_on_previous: bool = False
    idempotency_key: str | None = None
    result: dict | None = None
    created_turn: int = 0
    context: dict = field(default_factory=dict)


@dataclass
class ConversationState:
    """Everything ServiceMate knows about the current session, kept outside the LLM and saved after every step:
    the transcript (history), the open request still missing details (frame), changes waiting for a yes or being run
    (pending, with idempotency keys), recent tool results (observations), circuit breakers and call counters, a
    preference waiting for consent, the follow-up of an earlier session's failed request offered in this session
    (follow_up, Task 6), and the short-term memory kept by code: session notes about the bookings and tickets of this
    session, the subject in focus, and the running summary (summary strategy only)."""

    session_id: str
    resident_id: str
    flat_id: str
    session_start: str
    turn: int = 0
    history: list[dict] = field(default_factory=list)
    frame: dict | None = None
    pending: list[dict] = field(default_factory=list)
    observations: list[dict] = field(default_factory=list)
    breakers: dict = field(default_factory=dict)
    tool_calls: dict = field(default_factory=dict)
    consent_request: dict | None = None
    action_seq: int = 0
    notes: dict = field(default_factory=dict)
    focus: str | None = None
    summary: str = ""
    summary_upto: int = 0
    follow_up: dict | None = None

    def actions(self, *statuses: str) -> list[PendingAction]:
        items = [PendingAction(**p) for p in self.pending]
        return [a for a in items if not statuses or a.status in statuses]

    def put_action(self, action: PendingAction) -> None:
        for i, p in enumerate(self.pending):
            if p["action_id"] == action.action_id:
                self.pending[i] = asdict(action)
                return
        self.pending.append(asdict(action))

    def new_action_id(self) -> str:
        self.action_seq += 1
        return f"A{self.action_seq}"

    def last_messages(self, n: int) -> list[dict]:
        return self.history[-n:] if n > 0 else []


class StateStore:
    """One JSON file per resident under runtime/state/. Written atomically (temp file + rename)."""

    def __init__(self, directory: Path):
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)

    def path(self, resident_id: str) -> Path:
        return self.directory / f"{resident_id}.json"

    def load(self, resident_id: str, session_id: str) -> ConversationState | None:
        path = self.path(resident_id)
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("session_id") != session_id:
            return None
        return ConversationState(**data)

    def save(self, state: ConversationState) -> None:
        path = self.path(state.resident_id)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(state), indent=1, ensure_ascii=False), encoding="utf-8")
        for attempt in range(1, 6):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                # On Windows a virus scanner or the search indexer can hold the file for a moment just after it
                # was written ("Access is denied"); the replace succeeds when retried a little later.
                if attempt == 5:
                    raise
                time.sleep(0.05 * attempt)

    def scrub(self, state: ConversationState, value: str, replacement: str = "[forgotten]") -> int:
        """Remove a forgotten value from every field of the conversation state (transcript, session notes, summary,
        tool results, open request) and save it at once. Returns the number of places it was found."""
        if not value:
            return 0
        pattern = re.compile(re.escape(value), re.I)
        text = json.dumps(asdict(state), ensure_ascii=False)
        found = len(pattern.findall(text))
        if found:
            for key, item in json.loads(pattern.sub(replacement, text)).items():
                setattr(state, key, item)
            self.save(state)
        return found
