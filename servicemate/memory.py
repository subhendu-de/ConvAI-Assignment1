"""Long-term memory: what ServiceMate remembers about each resident across sessions (runtime/memory.db).

What is stored, and why
  * facts - preferences and contact details the resident agreed to save, one current value per key. A new value
    replaces the old one; only the dates it was first saved and last changed are kept, never the old value, so a
    changed fact cannot come back.
  * episodes - important past events, one per real-world record: a booking or a complaint ticket. The episode is
    updated when the record changes (booked -> cancelled, raised -> resolved), so memory never holds two versions of
    the same booking. It keeps what the resident said about it (purpose, guests) and the dates that matter: when it
    happened and the day it is for. A request that failed because a service was down has no record, so it is kept
    as its own episode (one per request, ref from follow_up.request_ref()), and a later session can follow it up
    (Task 6): its status then records what became of it (done later, declined, no longer possible).
  Not stored: transcripts, other residents' data, anything the society records hold and that must be read fresh
  (dues, availability, a complaint's live status), and personal details the resident did not agree to save.

How: SQLite, two tables; every row carries resident_id and every query filters on it.

Retrieval and ranking: a prompt gets the facts (few, and always relevant) and the k best episodes by rank_episodes():
terms and entities shared with the request (words, day, booking or ticket ID) count most, then time relevance: a
booking still to come stays fully relevant until its day, and past events fade with age. "What do you remember about
me?" gets everything (recall()).

Forget: forget() deletes the fact and removes its value from every episode. secure_delete makes SQLite overwrite the
freed bytes, so the value cannot be read back from the database file either.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import date
from pathlib import Path

from .dates import find_dates

FACT_LABELS = {
    "preferred_slot": "preferred clubhouse slot",
    "preferred_badminton_time": "usual badminton time",
    "alt_contact_email": "email for complaint updates",
}
SENSITIVE_KEYS = {"alt_contact_email"}
ID_PATTERN = re.compile(r"\b(?:BK|C)-\d{4}\b", re.I)
STOPWORDS = {"the", "and", "for", "you", "your", "what", "did", "was", "with", "can", "this", "that", "have", "has",
             "are", "about", "from", "please", "also", "then", "there", "they", "them", "will", "would", "could",
             "should", "okay", "yes", "now", "too", "any", "all", "one", "get", "got", "how", "when", "which", "who",
             "its", "it's", "i'm", "i've", "my", "me", "our", "booked", "booking", "book", "remember", "still"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS facts (
    resident_id TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL, saved_on TEXT NOT NULL,
    updated_on TEXT NOT NULL, PRIMARY KEY (resident_id, key));
CREATE TABLE IF NOT EXISTS episodes (
    episode_id INTEGER PRIMARY KEY AUTOINCREMENT, resident_id TEXT NOT NULL, ref TEXT, kind TEXT NOT NULL,
    status TEXT NOT NULL, happened_on TEXT NOT NULL, event_date TEXT, text TEXT NOT NULL,
    data_json TEXT NOT NULL DEFAULT '{}');
CREATE UNIQUE INDEX IF NOT EXISTS one_episode_per_record ON episodes(resident_id, ref) WHERE ref IS NOT NULL;
"""


def short_day(iso: str) -> str:
    d = date.fromisoformat(iso[:10])
    return f"{d.day} {d:%b}"


def render_episode(kind: str, status: str, data: dict, ref: str | None) -> str:
    """The one line a prompt or a recall shows for an episode, built from its structured fields."""
    if kind == "booking":
        text = f"{data.get('what', 'amenity').capitalize()} on {data.get('day')}, {data.get('time')}"
        if data.get("purpose"):
            text += f" for {data['purpose']}"
        if data.get("guests"):
            text += f", about {data['guests']} guests"
        changes = [ref] + ([f"booked on {short_day(data['booked_on'])}"] if data.get("booked_on") else [])
        if status == "CANCELLED":
            changes.append(f"cancelled on {short_day(data['cancelled_on'])}" if data.get("cancelled_on") else
                           "cancelled")
        return f"{text} ({', '.join(c for c in changes if c)})"
    if kind == "complaint":
        text = f"{data.get('category', '')} complaint {ref} raised on {short_day(data['raised_on'])}: " \
               f"{data.get('description', '')}"
        if data.get("location"):
            text += f" ({data['location']})"
        if status == "RESOLVED":
            text += f"; resolved on {data['resolved']}" if data.get("resolved") else "; resolved"
            if data.get("resolution"):
                text += f": {data['resolution']}"
        elif data.get("visit_by"):
            text += f"; visit by {data['visit_by']}"
        return text
    return render_request(status, data)


def render_request(status: str, data: dict) -> str:
    """A request the back-end outage stopped (kind failed_request), and what became of it (Task 6 follow-up). The
    first clause says what happened at the time: nothing was changed, or it could not be confirmed (the change call
    and the read-back both failed)."""
    action, on = data.get("action", "complete a request"), short_day(data["on"])
    reason = data.get("reason", "the service was unavailable")
    if data.get("outcome") == "unconfirmed":
        text = f"Tried to {action} on {on}, but {reason} and it could not be confirmed whether it went through"
    else:
        text = f"Could not {action} on {on}: {reason}. Nothing was changed"
    if status == "DONE_LATER":
        text += f"; done on {short_day(data['done_on'])} ({data.get('result_ref')})"
    elif status == "FOUND_DONE":
        text += f"; by {short_day(data['found_on'])} it had been done ({data.get('result_ref')})"
    elif status == "FOLLOWED_UP":
        text += f"; tried again on {short_day(data['followed_up_on'])}"
    elif status == "DECLINED":
        text += f"; on {short_day(data['declined_on'])} the resident chose not to try again"
    elif status == "EXPIRED":
        text += "; no longer possible"
    elif status == "LAPSED":
        text += "; offered again twice without an answer"
    return text


# ------------------------------------------------------------------------------------------------ ranking
def _stem(word: str) -> str:
    for suffix in ("ing", "ed", "es", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[:-len(suffix)]
    return word


def terms(text: str, today: date | None = None) -> set[str]:
    """Words (3+ letters, no stop words, crudely stemmed), booking and ticket IDs, and days as ISO dates."""
    words = set()
    for word in re.findall(r"[a-z][a-z']{2,}", text.lower()):
        if word.endswith("'s") and len(word) > 4:
            word = word[:-2]  # "daughter's" matches "daughter"
        stem = _stem(word)
        if word not in STOPWORDS and stem not in STOPWORDS:
            words.add(stem)
    ids = {i.upper() for i in ID_PATTERN.findall(text)}
    days = {d.isoformat() for d in find_dates(text, today)} if today else set()
    return words | ids | days


def episode_terms(episode: dict) -> set[str]:
    found = terms(episode["text"]) | {episode.get("ref") or ""}
    if episode.get("event_date"):
        found.add(episode["event_date"])
    return found - {""}


def time_relevance(episode: dict, today: date) -> float:
    """1.0 for a booking still to come; otherwise it fades with the age of the last change (half after a week)."""
    if episode["kind"] == "booking" and episode["status"] == "BOOKED" and episode.get("event_date") and \
            date.fromisoformat(episode["event_date"]) >= today:
        return 1.0
    age = (today - date.fromisoformat(episode["happened_on"])).days
    return 1 / (1 + max(age, 0) / 7)


def rank_score(episode: dict, query_terms: set[str], today: date) -> float:
    return 2 * len(query_terms & episode_terms(episode)) + time_relevance(episode, today)


def rank_episodes(episodes: list[dict], query: str, today: date, k: int) -> list[dict]:
    """The k most relevant episodes for a request: shared terms and entities first, then time relevance; ties go
    to the most recent change."""
    wanted = terms(query, today)
    ranked = sorted(episodes, key=lambda e: (-round(rank_score(e, wanted, today), 6),
                                             -date.fromisoformat(e["happened_on"]).toordinal(), -e["episode_id"]))
    return ranked[:k]


def value_hash(value: str) -> str:
    return hashlib.sha256(value.strip().lower().encode()).hexdigest()[:16]


class MemoryStore:
    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.path = db_path
        self.conn = sqlite3.connect(db_path)
        self.conn.row_factory = sqlite3.Row
        # Deleted or overwritten content is zeroed in the file, so a forgotten value cannot be read back from it.
        self.conn.execute("PRAGMA secure_delete = ON")
        with self.conn:
            self.conn.executescript(SCHEMA)

    # ------------------------------------------------------------------ facts
    def facts(self, resident_id: str) -> dict[str, dict]:
        rows = self.conn.execute("SELECT * FROM facts WHERE resident_id = ? ORDER BY key", (resident_id,))
        return {r["key"]: {"value": r["value"], "saved_on": r["saved_on"], "updated_on": r["updated_on"]}
                for r in rows}

    def set_fact(self, resident_id: str, key: str, value: str, on: date) -> str | None:
        """Save or replace a fact. Returns the old value if one was replaced; the old value is not kept anywhere."""
        old = self.facts(resident_id).get(key, {}).get("value")
        with self.conn:
            self.conn.execute("INSERT INTO facts VALUES (?,?,?,?,?) ON CONFLICT(resident_id, key) DO UPDATE SET "
                              "value = excluded.value, updated_on = excluded.updated_on WHERE value <> excluded.value",
                              (resident_id, key, value, on.isoformat(), on.isoformat()))
        return old if old != value else None

    def forget(self, resident_id: str, key: str) -> dict:
        old = self.facts(resident_id).get(key, {}).get("value")
        scrubbed = 0
        with self.conn:
            self.conn.execute("DELETE FROM facts WHERE resident_id = ? AND key = ?", (resident_id, key))
            if old:
                pattern = re.compile(re.escape(old), re.I)
                for row in self.conn.execute("SELECT episode_id, text, data_json FROM episodes WHERE resident_id = ?",
                                             (resident_id,)).fetchall():
                    if pattern.search(row["text"]) or pattern.search(row["data_json"]):
                        self.conn.execute("UPDATE episodes SET text = ?, data_json = ? WHERE episode_id = ?",
                                          (pattern.sub("[forgotten]", row["text"]),
                                           pattern.sub("[forgotten]", row["data_json"]), row["episode_id"]))
                        scrubbed += 1
        return {"removed": old is not None, "value": old, "episodes_scrubbed": scrubbed}

    # ------------------------------------------------------------------ episodes
    def record_event(self, resident_id: str, on: date, kind: str, status: str, data: dict, *,
                     ref: str | None = None, event_date: str | None = None) -> dict:
        """Add an episode, or update the one for the same record (ref), keeping what is already known about it."""
        row = self.conn.execute("SELECT * FROM episodes WHERE resident_id = ? AND ref = ?",
                                (resident_id, ref)).fetchone() if ref else None
        merged = {**(json.loads(row["data_json"]) if row else {}),
                  **{k: v for k, v in data.items() if v not in (None, "", [])}}
        event_date = event_date or (row["event_date"] if row else None)
        text = render_episode(kind, status, merged, ref)
        with self.conn:
            if row:
                self.conn.execute("UPDATE episodes SET kind = ?, status = ?, happened_on = ?, event_date = ?, text = ?, "
                                  "data_json = ? WHERE episode_id = ?",
                                  (kind, status, on.isoformat(), event_date, text, json.dumps(merged),
                                   row["episode_id"]))
            else:
                self.conn.execute("INSERT INTO episodes (resident_id, ref, kind, status, happened_on, event_date, text, "
                                  "data_json) VALUES (?,?,?,?,?,?,?,?)",
                                  (resident_id, ref, kind, status, on.isoformat(), event_date, text,
                                   json.dumps(merged)))
        return {"ref": ref, "kind": kind, "status": status, "text": text, "updated": row is not None}

    def annotate(self, resident_id: str, ref: str, **data) -> dict | None:
        """Add details to an existing episode (for example the guest count, said after the booking was made). The
        episode keeps its status and the date of its last change."""
        row = self.conn.execute("SELECT * FROM episodes WHERE resident_id = ? AND ref = ?",
                                (resident_id, ref)).fetchone()
        if row is None:
            return None
        merged = {**json.loads(row["data_json"]), **{k: v for k, v in data.items() if v not in (None, "", [])}}
        text = render_episode(row["kind"], row["status"], merged, ref)
        with self.conn:
            self.conn.execute("UPDATE episodes SET text = ?, data_json = ? WHERE episode_id = ?",
                              (text, json.dumps(merged), row["episode_id"]))
        return {"ref": ref, "text": text}

    def episode(self, resident_id: str, ref: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM episodes WHERE resident_id = ? AND ref = ?",
                                (resident_id, ref)).fetchone()
        return self._row(row) if row else None

    @staticmethod
    def _row(r: sqlite3.Row) -> dict:
        return {"episode_id": r["episode_id"], "ref": r["ref"], "kind": r["kind"], "status": r["status"],
                "happened_on": r["happened_on"], "event_date": r["event_date"], "text": r["text"],
                "data": json.loads(r["data_json"])}

    def all_episodes(self, resident_id: str) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM episodes WHERE resident_id = ? ORDER BY happened_on DESC, "
                                 "episode_id DESC", (resident_id,)).fetchall()
        return [self._row(r) for r in rows]

    def episodes(self, resident_id: str, query: str = "", k: int = 4, today: date | None = None) -> list[dict]:
        found = self.all_episodes(resident_id)
        return rank_episodes(found, query, today, k) if today else found[:k]

    # ------------------------------------------------------------------ views
    def as_text(self, resident_id: str, query: str = "", k: int = 3, today: date | None = None,
                include_sensitive: bool = False, before: date | None = None) -> str:
        """Saved memory for a prompt: one line per fact, then one line per episode, best first. Sensitive facts (an
        email address) are left out of prompts; only the resident's own recall shows them. With `before` (the
        session's day), only episodes from earlier sessions are shown: this session's events are in its short-term
        memory, so they are not repeated."""
        lines = [f"{FACT_LABELS.get(key, key)}: {v['value']}" for key, v in self.facts(resident_id).items()
                 if include_sensitive or key not in SENSITIVE_KEYS]
        found = self.all_episodes(resident_id)
        if before:
            found = [e for e in found if e["happened_on"] < before.isoformat()]
        lines += [e["text"] for e in (rank_episodes(found, query, today, k) if today else found[:k])]
        return "\n".join(lines) if lines else "none"

    def residents(self) -> list[str]:
        rows = self.conn.execute("SELECT resident_id FROM facts UNION SELECT resident_id FROM episodes ORDER BY 1")
        return [r[0] for r in rows]

    def snapshot(self) -> dict:
        """Everything in the store, per resident, for the log. Sensitive values appear only as a hash, so the log
        can show which value is stored without holding it."""
        out = {}
        for resident in self.residents():
            facts = {}
            for key, v in self.facts(resident).items():
                facts[key] = {"saved_on": v["saved_on"], "updated_on": v["updated_on"],
                              **({"value_sha256": value_hash(v["value"])} if key in SENSITIVE_KEYS else
                                 {"value": v["value"]})}
            out[resident] = {"facts": facts,
                             "episodes": [{k: e[k] for k in ("ref", "kind", "status", "happened_on", "event_date",
                                                             "text")} for e in self.all_episodes(resident)]}
        return out
