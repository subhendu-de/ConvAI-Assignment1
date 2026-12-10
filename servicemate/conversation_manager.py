"""Conversation manager: owns a resident's session and runs one turn of the agent lifecycle.

handle_turn(text):
    understand -> nlu.Understander.understand      (LLM + code checks)
    route      -> router.route                     (orchestration pattern for this turn)
    plan/act/observe -> _do_<pattern>()            (ReAct agent, direct read tools or a deterministic workflow;
                                                    every tool call goes through reliability.ToolExecutor)
    respond    -> responder.Responder              (LLM + guards, or a template)
    then the conversation state is saved (state.StateStore) and long-term memory updated (memory.MemoryStore).
Task 6 (own improvement, follow_up.py): a request the back-end outage stopped is kept, offered again in the
resident's next session (_follow_up_offer), and a "yes" turns it back into the request (_follow_up_answer).
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from . import __version__, follow_up
from .agent import ReActAgent, findings, record_observation, required_facts, slot_status, summarize
from .baseline import PlanOnceAgent
from .claims import unverified_claims
from .config import ROOT, Settings
from .context import ContextBuilder, load_prompts
from .dates import FrozenClock, find_dates, fmt_day
from .db import connect, create_database
from .event_log import EventLog, Redactor
from .llm import make_llm
from .memory import FACT_LABELS, MemoryStore, short_day
from .nlu import Intent, Understander, complaint_categories
from .reliability import READ_BACK, CircuitBreaker, FaultInjector, ToolExecutor
from .responder import FLAT_PATTERN, ID_PATTERN, Reply, Responder
from .router import SLOT_FILLING_INTENTS, RouteDecision, restates, route
from .short_term import GUEST_COUNT, ShortTermMemory, clean_purpose, notes_for_log, render_note, render_notes
from .state import AWAITING, EXECUTING, ConversationState, PendingAction, StateStore
from .tools import ToolContext, ToolRegistry

CAPABILITIES = ["book, cancel or move clubhouse hall, badminton court and guest room bookings",
                "explain maintenance dues", "raise complaints and track them", "answer society FAQs"]
EXPLICIT_CONSENT = re.compile(r"\b(remember|save|note (?:that|it|down)|store|keep a note|update (?:it|that|my)|"
                              r"send\b.*\bto my)\b", re.I)
PAST_TENSE = {"book ": "Booked ", "cancel ": "Cancelled ", "raise ": "Raised "}
RETRY_REQUEST = re.compile(r"\b(?:try (?:it )?(?:again|once more|one more time)|retry)\b", re.I)
BOOKING_WORDS = re.compile(r"\b(?:book|reserve|another|again|new)\b", re.I)
CANCEL_WORDS = re.compile(r"\bcancel", re.I)
MOVE_WORDS = re.compile(r"\b(?:move|shift|reschedule|postpone|prepone|swap|instead|change)\b", re.I)
INSTEAD_WORD = re.compile(r"\binstead\b", re.I)
# A rule exception about money (BR-01): the refusal says how to pay.
DUES_WORDS = re.compile(r"\b(?:dues?|bills?|overdue|paid|pay|payment|fees?|maintenance)\b", re.I)
GENERIC_RECALL = re.compile(r"\b(?:remember|know|saved|stored|kept|have)\b[\w\s']{0,20}\babout me\b|"
                            r"\bwhat (?:do |did )?you (?:remember|have (?:saved|stored|on me))\b|"
                            r"\bwhat (?:have you|do you have) (?:saved|stored|on me)\b", re.I)
SYSTEM_NAMES = {"book_amenity": ("booking system", "booked"), "cancel_booking": ("booking system", "cancelled"),
                "raise_complaint": ("complaint system", "raised")}
# A read that did not respond: a pattern that shows the reply mentions what could not be checked, and the thing itself.
STILL_DOWN = {"check_dues": (r"\bdues\b|\bbills?\b", "your dues"),
              "check_availability": (r"availab|\bfree\b|\bslots?\b|guest room|clubhouse|\bcourt\b|\bhall\b",
                                     "the availability"),
              "list_my_bookings": (r"\bbookings?\b", "your bookings"),
              "list_my_complaints": (r"complaint", "your complaints"),
              "get_complaint_status": (r"complaint|ticket", "the complaint's status")}
FEE_IN_SUMMARY = re.compile(r"\(₹([\d,]+),")
# The reads a request needs: if one of them did not respond in this turn, the reply says so (FT-05).
ASKED_READS = {"check_dues": ("check_dues",), "check_availability": ("check_availability",),
               "book_amenity": ("check_availability", "check_dues"), "cancel_booking": ("list_my_bookings",),
               "reschedule_booking": ("list_my_bookings", "check_availability"), "list_bookings": ("list_my_bookings",),
               "complaint_status": ("list_my_complaints", "get_complaint_status"),
               "raise_complaint": ("list_my_complaints",)}
NO_ANSWER = "Sorry, I couldn't put that answer together reliably. Please ask again or contact the society office."


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def new_run_id() -> str:
    return f"run-{datetime.now():%Y%m%d-%H%M%S}"


def _git_commit() -> str | None:
    try:
        commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True,
                                timeout=10).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--", "."], cwd=ROOT, capture_output=True, text=True,
                               timeout=10).stdout.strip()
        return f"{commit}{'+uncommitted' if dirty else ''}" if commit else None
    except (OSError, subprocess.SubprocessError):
        return None


def make_log(settings: Settings, run_id: str | None = None) -> EventLog:
    seed = load_json(settings.data_dir / "seed_db.json")
    return EventLog(settings.log_path, run_id or new_run_id(), Redactor([r["name"] for r in seed["residents"]]),
                    settings.log_prompts)


def code_sha256() -> str:
    """One hash over the code that runs a turn (case_eval.py only scores logs, so it is left out)."""
    code = hashlib.sha256()
    for path in sorted((ROOT / "servicemate").glob("*.py")) + [ROOT / "scripts" / "run_case.py"]:
        if path.name != "case_eval.py":
            code.update(path.name.encode() + b"\0" + path.read_bytes())
    return code.hexdigest()


def write_run_header(log: EventLog, settings: Settings, llm, note: str = "") -> None:
    files = {"seed_db": settings.data_dir / "seed_db.json", "business_rules": settings.data_dir / "business_rules.json",
             "faq": settings.data_dir / "faq.json", "fault_profiles": settings.tests_dir / "fault_profiles.json",
             "test_cases": settings.tests_dir / "test_cases.json"}
    log.write("run_header", component="conversation_manager.write_run_header", servicemate=__version__,
              git_commit=_git_commit(), code_sha256=code_sha256(), python=sys.version.split()[0],
              llm=llm.describe(), settings=settings.public(),
              test_data_sha256={k: sha256(p) for k, p in files.items() if p.exists()},
              prompts_sha256={p.name: sha256(p) for p in sorted(settings.prompts_dir.glob("*.md"))}, note=note)


def confirmation_question(actions: list[PendingAction]) -> str:
    if len(actions) == 1:
        return f"Shall I {actions[0].summary}? Please reply yes to confirm or no to cancel."
    items = "; ".join(f"{i}) {a.summary}" for i, a in enumerate(actions, 1))
    # Several paid bookings: their total, and for a stay of several nights the check-out (MS-03).
    fees = [int(m.group(1).replace(",", "")) for a in actions if a.tool == "book_amenity"
            for m in [FEE_IN_SUMMARY.search(a.summary)] if m]
    total = f" The fees come to ₹{sum(fees):,} in total, added to your next maintenance bill." if len(fees) > 1 else ""
    nights = sorted(a.args["date"] for a in actions if a.tool == "book_amenity" and a.args.get("amenity") == "GUEST_ROOM")
    stay = f" Check-out is on {fmt_day(_next_day(nights[-1]))} at 11:00." if len(nights) > 1 else ""
    return f"Shall I do the following: {items}?{total}{stay} Please reply yes to confirm all of it or no to cancel."


def _past(summary: str) -> str:
    for verb, done in PAST_TENSE.items():
        if summary.startswith(verb):
            return done + summary[len(verb):]
    return summary


def _next_day(iso: str) -> str:
    return (date.fromisoformat(iso) + timedelta(days=1)).isoformat()


@dataclass
class TurnResult:
    reply: str
    pattern: str
    reason: str
    stats: dict


class ConversationManager:
    def __init__(self, settings: Settings, resident_id: str, session_start: datetime, *, case_id: str = "manual",
                 fault_plan: dict | None = None, llm=None, log: EventLog | None = None, sleep=time.sleep):
        self.settings = settings
        self.clock = FrozenClock(session_start)
        self.rules = load_json(settings.data_dir / "business_rules.json")
        self.faq = load_json(settings.data_dir / "faq.json")["entries"]
        self.fault_profiles = load_json(settings.tests_dir / "fault_profiles.json")
        runtime = settings.runtime_dir
        runtime.mkdir(parents=True, exist_ok=True)
        db_path = runtime / "society.db"
        if not db_path.exists():
            create_database(db_path, settings.data_dir / "seed_db.json", self.rules)
        self.conn = connect(db_path)
        row = self.conn.execute("SELECT flat_id FROM residents WHERE resident_id = ?", (resident_id,)).fetchone()
        if row is None:
            raise ValueError(f"unknown resident {resident_id}")
        self.resident_id, self.flat_id = resident_id, row["flat_id"]
        self.catalog = self._catalog()
        self.log = log or make_log(settings)
        self.memory = MemoryStore(runtime / "memory.db")
        self.states = StateStore(runtime / "state")
        self.session_id = f"{resident_id}@{session_start:%Y-%m-%dT%H:%M}"
        loaded = self.states.load(resident_id, self.session_id)
        self.restored = loaded is not None
        self.state = loaded or ConversationState(self.session_id, resident_id, self.flat_id,
                                                 session_start.isoformat(timespec="minutes"))
        self.llm = llm or make_llm(settings)
        self.registry = ToolRegistry(self.rules)
        ctx = ToolContext(self.conn, resident_id, self.flat_id, self.clock, self.rules, self.faq)
        scripted = None if fault_plan is None else fault_plan.get("scripted", [])
        injector = FaultInjector(self.fault_profiles, settings.fault_profile, settings.fault_seed, case_id, scripted)
        threshold = self.fault_profiles["circuit_breaker"]["open_after_consecutive_transient_failures"]
        self.breaker = CircuitBreaker(threshold, self.state.breakers)
        retry_policy = dict(self.fault_profiles["retry_policy"])
        if not settings.tool_retries:
            retry_policy["max_attempts_per_call"] = 1  # the E6.2 comparison: one attempt per call
        self.executor = ToolExecutor(self.registry, ctx, injector, self.breaker, self.log, retry_policy,
                                     self.state.tool_calls, sleep=sleep, seed=settings.fault_seed,
                                     persist=self._persist, read_back=settings.read_back_failed_writes)
        context = ContextBuilder(self.llm, settings.context_budget_tokens, settings.reply_reserve_tokens,
                                 settings.budget_cut_strategy, settings.context_allowance_tokens)
        prompts = load_prompts(settings.prompts_dir)
        self.understander = Understander(self.llm, prompts, settings, self.log, context, self.rules, self.faq)
        agent_class = {"react": ReActAgent, "baseline": PlanOnceAgent}[settings.agent]
        self.agent = agent_class(self.llm, self.executor, self.registry, prompts, settings, self.log, context,
                                 self.catalog)
        self.responder = Responder(self.llm, prompts, settings, self.log, context, clock=self.clock)
        self.stm = ShortTermMemory(settings.stm_strategy, settings.history_window_messages, self.catalog,
                                   llm=self.llm, log=self.log, context=context, max_tokens=settings.max_tokens_summary)
        self.log.bind(case_id=case_id, session_id=self.session_id, resident_id=resident_id,
                      session_date=session_start.isoformat(timespec="minutes"), turn=self.state.turn)
        self.log.write("session_start", component="conversation_manager.ConversationManager.__init__",
                       restored=self.restored, fault_profile=settings.fault_profile,
                       fault_mode="scripted" if scripted is not None else "profile",
                       pending=[(a.action_id, a.tool, a.status) for a in self.state.actions()],
                       breakers=self.breaker.to_dict(), stm_strategy=settings.stm_strategy,
                       memory_items={"facts": len(self.memory.facts(resident_id)),
                                     "episodes": len(self.memory.all_episodes(resident_id))})
        if not self.restored:
            # A new session replaces the previous session's state file at once: a session's transcript is kept
            # only until the resident's next session starts (long-term memory keeps what lasts).
            self._persist()

    def _catalog(self) -> dict:
        catalog = {}
        for a in self.conn.execute("SELECT * FROM amenities").fetchall():
            slots = {s["code"]: (s["start"], s["end"]) for s in
                     self.conn.execute("SELECT * FROM amenity_slots WHERE amenity_id = ?", (a["amenity_id"],))}
            catalog[a["amenity_id"]] = {"name": a["name"], "fee_inr": a["fee_inr"], "paid": bool(a["paid"]),
                                        "capacity": a["capacity_people"], "slots": slots}
        return catalog

    def close(self) -> None:
        self.conn.close()
        self.memory.conn.close()

    # ------------------------------------------------------------------ one turn
    def handle_turn(self, text: str) -> TurnResult:
        st = self.state
        st.turn += 1
        self.log.bind(turn=st.turn)
        self.log.reset_turn()
        self.log.write("user_message", stage="input", component="conversation_manager.ConversationManager.handle_turn",
                       text=text)
        st.history.append({"turn": st.turn, "role": "user", "text": text})
        resumed = self._resume_in_flight()
        nlu = self.understander.understand(text, st, self.clock.now(), self.memory.facts(self.resident_id))
        nlu = self._reinterpret(nlu, text)
        answered = self._follow_up_answer(nlu, text)
        self._note_requests_seen(nlu)
        self._note_request(nlu, text)
        decision = route(nlu, st) if answered != "decline" else \
            RouteDecision("follow_up_declined", "answer 'no' to the offer to retry an earlier session's failed request")
        others = self._other_residents(text)
        if others and decision.pattern not in ("confirm_pending", "memory_consent"):
            # Rule R5 in code: a request about another flat or resident is refused before any tool runs.
            decision = RouteDecision("router_refusal", "names another flat or resident: other residents' data is "
                                                       "never looked up or shared (rule R5)")
            self.log.write("privacy_guard", stage="understand",
                           component="conversation_manager.ConversationManager._other_residents", named=others)
        self.turn_reason = decision.reason
        self.log.write("route", stage="understand", component="router.route", pattern=decision.pattern,
                       reason=decision.reason, intents=nlu.names(), confirmation=nlu.confirmation,
                       out_of_scope=nlu.out_of_scope)
        component = "conversation_manager.ConversationManager._follow_up_offer"
        greeting = decision.pattern == "small_talk" and nlu.parse_ok and nlu.confirmation is None and not resumed \
            and all(i.name == "greeting" for i in nlu.intents)
        offer = self._follow_up_offer() if greeting else None
        if offer:
            # A greeting at the start of a session with a request to follow up: the offer is the reply (no LLM call).
            reply = self.responder.template("follow_up", f"Hello! {offer}", component)
        else:
            reply = getattr(self, f"_do_{decision.pattern}")(text, nlu, resumed)
        # Before any offer: this turn's results may show that a request kept as failed has been done after all.
        self._learn_from_results()
        if not offer and "?" not in reply.text:
            # Only after a reply that asks nothing, so a "yes" in the next turn can only answer the offer.
            offer = self._follow_up_offer()
            if offer:
                reply = Reply(f"{reply.text} {offer}", reply.source, reply.guard_problems)
                self.log.write("reply", stage="respond", component=component, kind="follow_up", source=reply.source,
                               text=reply.text, guard_problems=[], appended=offer)
        st.history.append({"turn": st.turn, "role": "assistant", "text": reply.text})
        self.stm.after_turn(st)
        self._save("end_of_turn")
        stats = self._turn_stats()
        self.log.write("turn_summary", stage="summary", component="conversation_manager.ConversationManager.handle_turn",
                       pattern=decision.pattern, reply_source=reply.source, **stats)
        return TurnResult(reply.text, decision.pattern, decision.reason, stats)

    def _turn_stats(self) -> dict:
        s = self.log.turn_stats
        return {"llm_calls": s["llm_calls"], "prompt_tokens": s["prompt_tokens"],
                "cached_tokens": s["cached_tokens"], "completion_tokens": s["completion_tokens"],
                "total_tokens": s["prompt_tokens"] + s["completion_tokens"],
                "llm_latency_ms": round(s["llm_latency_ms"], 1), "tool_attempts": s["tool_attempts"],
                "logical_tool_calls": s["logical_tool_calls"],
                "wall_ms": round((time.perf_counter() - s["started"]) * 1000, 1)}

    def _save(self, reason: str) -> None:
        self._persist()
        st = self.state
        fields = {"pending": [(a.action_id, a.tool, a.status) for a in st.actions()], "frame": st.frame,
                  "breakers": st.breakers}
        if reason == "end_of_turn":
            # A snapshot of the whole conversation state after the turn (personal details are masked by the log).
            fields["snapshot"] = {
                "turn": st.turn, "history_messages": len(st.history),
                "pending": [{"id": a.action_id, "tool": a.tool, "args": a.args, "status": a.status,
                             "idempotency_key": a.idempotency_key} for a in st.actions()],
                "consent_request": {"key": st.consent_request["key"]} if st.consent_request else None,
                "notes": notes_for_log(st), "notes_text": render_notes(st, self.catalog), "focus": st.focus,
                "summary": st.summary or None, "summary_upto": st.summary_upto,
                "observations": [{"turn": o["turn"], "tool": o["tool"], "status": o["status"]}
                                 for o in st.observations],
                "tool_calls": st.tool_calls, "follow_up": st.follow_up}
        self.log.write("state_saved", stage="state", component="state.StateStore.save", reason=reason, **fields)

    def _persist(self) -> None:
        self.state.breakers = self.breaker.to_dict()
        self.states.save(self.state)

    @staticmethod
    def _done_ids(results: list[dict]) -> set[str]:
        return {i for r in results if r["status"] == "DONE" for i in ID_PATTERN.findall(json.dumps(r))}

    def _recent(self) -> list[dict]:
        return self.stm.history(self.state)

    def _stm(self, notes: bool = True) -> dict:
        """The short-term memory for a reply: the earlier messages the strategy keeps, and its notes or summary.
        Replies that only report this turn's changes or ask to confirm one get no notes (the model would recite
        them)."""
        return {"history": self._recent(), "notes": self.stm.notes_text(self.state) if notes else "",
                "notes_title": self.stm.notes_title}

    # ------------------------------------------------------------------ memory kept by code
    def _reinterpret(self, nlu, text: str):
        """Three readings of the understand step that the session context corrects (it sees neither the session
        notes nor what the resident did not say), logged as nlu_reinterpreted:
        * a question whether a slot is free, also read as a booking ("Is the clubhouse free on Saturday? It's for a
          party"): without booking words only the check stays, so ServiceMate answers and offers to book instead of
          asking to confirm a booking the resident did not ask for;
        * a guest count for the booking in focus, read as a new booking request ("we'll be about 40 guests" right
          after the party was booked): a request that adds nothing to the booking in focus becomes information
          about it;
        * a cancellation read as a move ("cancel the one on the 19th then", after a reply that said a booking must
          be cancelled to make room): a message that says cancel, names the booking and has no word for moving or
          booking asks only for the cancellation; a new booking is the resident's next request.
        And one the message itself corrects: "cancel X and book Y instead" with the dependency left out gets it
        (condition instead_of_first, as the understand prompt asks), so Y is never proposed without X (MA-03)."""
        names = [i.name for i in nlu.intents]
        if INSTEAD_WORD.search(text) and "cancel_booking" in names and \
                not any(i.condition or i.depends_on is not None for i in nlu.intents):
            first = names.index("cancel_booking")
            later = [i for i in nlu.intents[first + 1:] if i.name == "book_amenity"]
            if later:
                later[0].condition, later[0].depends_on = "instead_of_first", first
                self.log.write("nlu_reinterpreted", stage="understand",
                               component="conversation_manager.ConversationManager._reinterpret",
                               before=names, after=names, reason="'instead': the booking is wanted only in place of "
                                                                 "the cancelled one (condition instead_of_first)")
        if BOOKING_WORDS.search(text):
            return nlu
        moves = [i for i in nlu.intents if i.name == "reschedule_booking"]
        if moves and CANCEL_WORDS.search(text) and not MOVE_WORDS.search(text):
            ids = [i for i in ID_PATTERN.findall(text.upper()) if i.startswith("BK-")]
            days = find_dates(text, self.clock.today())
            ref = ids[0] if ids else {"date": days[0].isoformat()} if days else None
            if ref:
                kept = [i for i in nlu.intents if i.name != "reschedule_booking"] + \
                       [Intent("cancel_booking", {"booking_ref": ref})]
                self.log.write("nlu_reinterpreted", stage="understand",
                               component="conversation_manager.ConversationManager._reinterpret",
                               before=nlu.names(), after=[i.name for i in kept],
                               reason="a cancellation of the booking named, not a move")
                nlu.intents = kept
                return nlu
        checks = [i for i in nlu.intents if i.name == "check_availability"]
        kept = [i for i in nlu.intents if not (
            i.name == "book_amenity" and any(all(c.slots.get(k) == i.slots.get(k) for k in ("amenity", "date", "slot"))
                                             for c in checks))]
        reason = "a question whether the slot is free, not a booking request"
        focus = self.stm.focus_booking(self.state)
        said = GUEST_COUNT.search(text)
        added = []
        if len(kept) == len(nlu.intents) and focus and said:
            kept = [i for i in nlu.intents if not (
                i.name in ("book_amenity", "check_availability") and i.missing and
                all(i.slots.get(k) in (None, focus.get(k)) for k in ("amenity", "date", "slot")))]
            added = [Intent("provide_info", {"guest_count": int(said.group(1))})]
            reason = "guest count for the booking in focus, not a new booking"
        if len(kept) == len(nlu.intents):
            return nlu
        if "purpose" in next((i.slots for i in nlu.intents if i.name == "book_amenity"), {}):
            for c in checks:
                c.slots.setdefault("purpose", next(i.slots["purpose"] for i in nlu.intents
                                                   if i.name == "book_amenity"))
        self.log.write("nlu_reinterpreted", stage="understand",
                       component="conversation_manager.ConversationManager._reinterpret",
                       before=nlu.names(), after=[i.name for i in kept + added], reason=reason)
        nlu.intents = kept + added
        return nlu

    def _other_residents(self, text: str) -> list[str]:
        """Flats and residents named in the message that are not the logged-in resident's own."""
        flats = set(FLAT_PATTERN.findall(text.upper())) - {self.flat_id}
        words = set(re.findall(r"[a-z]+", text.lower()))
        names = [r["name"] for r in self.conn.execute("SELECT resident_id, name FROM residents")
                 if r["resident_id"] != self.resident_id and
                 any(p.lower() in words for p in r["name"].split() if len(p) > 2)]
        return sorted(flats) + names

    def _note_request(self, nlu, text: str) -> None:
        """Session notes from what the resident said (purpose of a booking, guest count). Details said after the
        booking was made are added to that booking's episode in long-term memory too."""
        changed = self.stm.note_request(self.state, nlu, text)
        if not changed:
            return
        self.log.write("notes_updated", stage="state", component="short_term.ShortTermMemory.note_request",
                       notes=[self.state.notes[k] for k in changed])
        booking = self.stm.focus_booking(self.state)
        episode = self.memory.episode(self.resident_id, booking["booking_id"]) \
            if booking and booking.get("booking_id") else None
        said = {k: booking[k] for k in ("purpose", "guests") if episode and booking.get(k) and
                episode["data"].get(k) != booking[k]}
        if said:
            updated = self.memory.annotate(self.resident_id, booking["booking_id"], **said)
            self.log.write("memory_write", stage="state", component="memory.MemoryStore.annotate",
                           kind="booking", ref=booking["booking_id"], added=sorted(said), text=updated["text"])

    def _learn_from_results(self) -> None:
        """Keep long-term episodes current with what this turn's tool results show about their records: a complaint
        resolved by the society office, a booking cancelled elsewhere. Records ServiceMate never handled are not
        stored; they are read fresh from the society records when needed."""
        today = self.clock.today()
        for o in [o for o in self.state.observations if o["turn"] == self.state.turn and o["status"] == "OK"]:
            result = o.get("result") or {}
            complaints = result.get("complaints") or ([result] if o["tool"] == "get_complaint_status" else [])
            for c in complaints:
                known = self.memory.episode(self.resident_id, c.get("complaint_id") or "")
                if known and known["status"] != "RESOLVED" and c.get("resolved"):
                    done = self.memory.record_event(self.resident_id, today, "complaint", "RESOLVED",
                                                    {"resolved": c["resolved"], "resolution": c.get("resolution")},
                                                    ref=c["complaint_id"])
                    self.log.write("memory_write", stage="state", component="memory.MemoryStore.record_event",
                                   kind="complaint", ref=c["complaint_id"], status="RESOLVED", text=done["text"],
                                   learned_from=o["tool"])
            for b in result.get("bookings") or []:
                known = self.memory.episode(self.resident_id, b.get("booking_id") or "")
                if known and known["status"] == "BOOKED" and b.get("status") == "CANCELLED":
                    done = self.memory.record_event(self.resident_id, today, "booking", "CANCELLED",
                                                    {"cancelled_on": today.isoformat()}, ref=b["booking_id"])
                    self.log.write("memory_write", stage="state", component="memory.MemoryStore.record_event",
                                   kind="booking", ref=b["booking_id"], status="CANCELLED", text=done["text"],
                                   learned_from=o["tool"])
            self._found_requests(o)

    # ------------------------------------------------------------------ follow-up of failed requests (Task 6)
    def _found_requests(self, observation: dict) -> None:
        """A request kept as failed turns out to be done: a read shows the booking, the cancellation or the complaint
        (for example a write whose outcome could not be confirmed had gone through). Its episode is closed with the
        record's ID, so the request is not offered again."""
        if not self.settings.follow_up_failed_requests:
            return
        result = observation.get("result") or {}
        for e in self.memory.all_episodes(self.resident_id):
            data = e["data"]
            if e["kind"] != "failed_request" or e["status"] not in follow_up.OPEN + ("FOLLOWED_UP",) or \
                    not data.get("tool"):
                continue
            tool, args, found = data["tool"], data["args"], None
            if tool == "book_amenity" and observation["tool"] == "check_availability" and \
                    (result.get("amenity"), result.get("date")) == (args["amenity"], args["date"]) and \
                    slot_status(result, args["slot"]) == "YOURS":
                slots = [result.get("requested") or {}] + list(result.get("slots") or [])
                found = next((s.get("booking_id") for s in slots if s.get("slot") == args["slot"] and
                              s.get("booking_id")), "already booked")
            elif observation["tool"] == READ_BACK.get(tool, ("",))[0]:
                _, _, key, matches = READ_BACK[tool]
                record = next((r for r in result.get(key) or [] if matches(r, args)), None)
                found = record and (record.get("booking_id") or record.get("complaint_id"))
            if found:
                self._close_request(e["ref"], "FOUND_DONE", {"found_on": self.clock.today().isoformat(),
                                                             "result_ref": found},
                                    "conversation_manager.ConversationManager._found_requests")

    def _close_request(self, ref: str, status: str, data: dict, component: str) -> None:
        """Record what became of a failed request. Only an open request can be closed, and one that was tried again
        (FOLLOWED_UP) can still end as done."""
        episode = self.memory.episode(self.resident_id, ref)
        if episode is None or episode["kind"] != "failed_request":
            return
        allowed = follow_up.OPEN + (("FOLLOWED_UP",) if status in ("DONE_LATER", "FOUND_DONE") else ())
        if episode["status"] not in allowed:
            return
        done = self.memory.record_event(self.resident_id, self.clock.today(), "failed_request", status, data, ref=ref)
        self.log.write("memory_write", stage="state", component="memory.MemoryStore.record_event",
                       kind="failed_request", ref=ref, status=status, text=done["text"], updated=True, by=component)

    def _follow_up_offer(self) -> str | None:
        """Once per session, when nothing is waiting for the resident's answer: the newest request from an earlier
        session that the back-end stopped and that is still possible, as a question whether to try again. Requests
        whose day has passed are closed as EXPIRED, those offered MAX_OFFERS times as LAPSED."""
        st = self.state
        if not self.settings.follow_up_failed_requests or st.follow_up is not None or st.actions(AWAITING) or \
                st.consent_request or st.frame:
            return None
        component = "conversation_manager.ConversationManager._follow_up_offer"
        today, now, due = self.clock.today(), self.clock.now(), []
        # A request that came up again in this session (proposed, declined, failed again) was dealt with here.
        asked_here = {follow_up.request_ref(a.tool, a.args) for a in st.actions()}
        for e in self.memory.all_episodes(self.resident_id):
            data = e["data"]
            if e["kind"] != "failed_request" or e["status"] not in follow_up.OPEN or not data.get("tool") or \
                    data.get("session") == self.session_id or e["ref"] in asked_here:
                continue
            if not follow_up.still_possible(e, now, self.catalog):
                self._close_request(e["ref"], "EXPIRED", {"expired_on": today.isoformat()}, component)
            elif data.get("offers", 0) >= follow_up.MAX_OFFERS:
                self._close_request(e["ref"], "LAPSED", {}, component)
            elif not any(self.breaker.is_open(t) for t in follow_up.needed_tools(data["tool"], data["args"],
                                                                                  self.catalog)):
                due.append(e)
        if not due:
            st.follow_up = {"status": "nothing_due", "turn": st.turn}
            return None
        e = due[0]
        st.follow_up = {"ref": e["ref"], "tool": e["data"]["tool"], "args": e["data"]["args"], "status": "offered",
                        "turn": st.turn, "outcome": e["data"].get("outcome", "not_done")}
        self.memory.annotate(self.resident_id, e["ref"], offers=e["data"].get("offers", 0) + 1,
                             offered_on=today.isoformat())
        text = follow_up.offer_text(e, short_day)
        self.log.write("follow_up_offered", stage="plan", component=component, ref=e["ref"], tool=e["data"]["tool"],
                       args=e["data"]["args"], request_status=e["status"], offers=e["data"].get("offers", 0) + 1,
                       open_requests=len(due), text=text)
        return text

    def _follow_up_answer(self, nlu, text: str) -> str | None:
        """The turn right after an offer: "yes" or "try again" turns into the saved request (it then runs the normal
        way: checks, a confirmation question, the change); the same request with other details runs as said; "no"
        closes it; anything else leaves it open for a later session. Returns "decline" only for a "no" that asks for
        nothing else (the reply is then a fixed sentence)."""
        offer = self.state.follow_up
        if not offer or offer.get("status") != "offered" or offer.get("turn") != self.state.turn - 1:
            return None
        component = "conversation_manager.ConversationManager._follow_up_answer"
        verdict, others = follow_up.answer(nlu, text, offer)
        today = self.clock.today().isoformat()
        before = nlu.names()
        if verdict == "accept":
            nlu.intents = [follow_up.as_intent(offer)] + others
            nlu.confirmation = None
            if not others:
                nlu.issues = []
            offer["status"] = "accepted"
            self._close_request(offer["ref"], "FOLLOWED_UP", {"followed_up_on": today}, component)
        elif verdict == "change":
            offer["status"] = "changed"
            self._close_request(offer["ref"], "FOLLOWED_UP", {"followed_up_on": today}, component)
        elif verdict == "decline":
            offer["status"] = "declined"
            self._close_request(offer["ref"], "DECLINED", {"declined_on": today}, component)
            if others:
                nlu.intents, nlu.confirmation = others, None
        else:
            offer["status"] = "not_answered"
        self.log.write("follow_up_answer", stage="understand", component=component, ref=offer["ref"],
                       verdict=verdict, before=before, after=nlu.names())
        # A "no" that also asks for something else is routed the normal way for the rest of the message.
        return "decline_and_more" if verdict == "decline" and others else verdict

    def _note_requests_seen(self, nlu) -> None:
        """A request kept from an earlier session that the resident asks for again in this one (whatever happens to
        it: done, refused by a rule, stopped again) is dealt with here, so it is not offered back in this session."""
        if not self.settings.follow_up_failed_requests:
            return
        for intent in nlu.intents:
            request = follow_up.request_of(intent, self.registry, self.catalog)
            if request is None:
                continue
            ref = follow_up.request_ref(*request)
            known = self.memory.episode(self.resident_id, ref)
            if known and known["status"] in follow_up.OPEN and known["data"].get("session") != self.session_id:
                noted = self.memory.annotate(self.resident_id, ref, session=self.session_id)
                self.log.write("memory_write", stage="understand", component="memory.MemoryStore.annotate",
                               kind="failed_request", ref=ref, status=known["status"], text=noted["text"],
                               updated=True, note="asked for again in this session")

    def _note_blocked_requests(self, nlu, result) -> None:
        """A change request that could not go ahead only because a service it needs was down (a required check or
        the change tool itself) is kept like a confirmed change that failed, so a later session can follow it up.
        Not kept: a request a rule refused, one that is waiting for confirmation, one already done in this session
        (for example a booking the read-back found, asked for again while the booking system's breaker is open), or
        one with details missing."""
        if not self.settings.follow_up_failed_requests or \
                any(b.get("code") not in follow_up.OUTAGE_CODES for b in result.blocked):
            return
        down = {o["tool"] for o in result.observations if o.get("status") == "UNAVAILABLE"} | \
            {t for t in self.registry.names() if self.breaker.is_open(t)}
        if not down:
            return
        proposed = {(p["tool"], json.dumps(p["args"], sort_keys=True)) for p in result.proposals}
        finished = {(a.tool, json.dumps(a.args, sort_keys=True)) for a in self.state.actions("DONE")}
        today = self.clock.today()
        for intent in nlu.intents:
            request = follow_up.request_of(intent, self.registry, self.catalog)
            if request is None or (request[0], json.dumps(request[1], sort_keys=True)) in proposed | finished:
                continue
            tool, args = request
            missing = [t for t in follow_up.needed_tools(tool, args, self.catalog) if t in down]
            if not missing or self._refused_by_rule(tool, args, result.observations):
                continue
            ref = follow_up.request_ref(tool, args)
            known = self.memory.episode(self.resident_id, ref)
            if known and known["status"] in ("DONE_LATER", "FOUND_DONE"):
                continue  # it was done: asking for it again while a check is down does not undo that
            if known and known["data"].get("outcome") == "unconfirmed" and \
                    known["status"] in ("UNCONFIRMED", "FOLLOWED_UP"):
                # Whether the first attempt went through is still unknown: keep that (and its date), open for a later
                # session.
                written = self.memory.record_event(self.resident_id, today, "failed_request", "UNCONFIRMED",
                                                   {"session": self.session_id}, ref=ref)
                self.log.write("memory_write", stage="plan", component="memory.MemoryStore.record_event",
                               kind="failed_request", ref=ref, status="UNCONFIRMED", text=written["text"],
                               updated=True, blocked_by=missing)
                continue
            # Kept, or brought up to date if an earlier session kept it: it failed again today, in this session.
            written = self.memory.record_event(
                self.resident_id, today, "failed_request", "NOT_DONE",
                {"action": summarize(tool, args, self.catalog, [], self.flat_id), "on": today.isoformat(),
                 "reason": f"{follow_up.SERVICE_NAMES[missing[0]]} was not responding", "tool": tool, "args": args,
                 "session": self.session_id, "outcome": "not_done", "offers": 0},
                ref=ref, event_date=args.get("date"))
            self.log.write("memory_write", stage="plan", component="memory.MemoryStore.record_event",
                           kind="failed_request", ref=ref, status="NOT_DONE", text=written["text"],
                           updated=written["updated"], blocked_by=missing)

    def _refused_by_rule(self, tool: str, args: dict, observations: list[dict]) -> bool:
        """For a booking: do this turn's successful checks already show that a rule or a taken slot stops it?"""
        if tool != "book_amenity":
            return False
        for o in [o for o in observations if o.get("status") == "OK"]:
            res = o.get("result") or {}
            if o["tool"] == "check_availability" and (res.get("amenity"), res.get("date")) == \
                    (args["amenity"], args["date"]):
                if slot_status(res, args["slot"]) not in (None, "FREE") or \
                        not res.get("booking_window", {}).get("ok", True) or \
                        res.get("monthly_used", 0) >= res.get("monthly_cap", 99):
                    return True
            if o["tool"] == "check_dues" and self.catalog[args["amenity"]]["paid"] and \
                    res.get("paid_bookings_blocked"):
                return True
        return False

    def _do_follow_up_declined(self, text, nlu, resumed):
        return self.responder.template("follow_up", self._with_resumed(
            "Okay, I won't try it again. Is there anything else I can help with?", resumed),
            "conversation_manager.ConversationManager._do_follow_up_declined")

    def _when(self, amenity: str, slot: str) -> str:
        start, end = self.catalog[amenity]["slots"].get(slot, ("", ""))
        if amenity == "GUEST_ROOM":
            return f"night (check-in {start})"
        return f"{start}-{end}" if amenity == "BADMINTON" else f"{slot} {start}-{end}"

    # ------------------------------------------------------------------ changes
    def _resume_in_flight(self) -> list[dict]:
        """After a crash, finish confirmed actions that were in flight, reusing their saved idempotency keys. The
        whole confirmed batch is marked in flight before its first change, so a crash between two changes (for
        example after the new booking of a move and before the cancellation) still finishes the rest."""
        in_flight = self.state.actions(EXECUTING)
        if not in_flight:
            return []
        self.log.write("resume", stage="plan", component="conversation_manager.ConversationManager._resume_in_flight",
                       actions=[(a.action_id, a.tool, a.idempotency_key) for a in in_flight])
        return self._execute(in_flight, caller="_resume_in_flight")

    def _previous_ok(self, action: PendingAction) -> bool:
        """Did the action before this one (in the order they were proposed) succeed? Used when a resumed batch
        starts part-way through and its first action depends on one that finished before the crash."""
        actions = self.state.actions()
        index = next((i for i, a in enumerate(actions) if a.action_id == action.action_id), 0)
        return index == 0 or actions[index - 1].status not in ("FAILED", "UNAVAILABLE", "SKIPPED", "DECLINED")

    def _execute(self, actions: list[PendingAction], caller: str) -> list[dict]:
        for a in actions:
            a.idempotency_key = a.idempotency_key or f"{self.session_id}/{a.action_id}"
            a.status = EXECUTING
            self.state.put_action(a)
        self._save("before_change")
        results, previous_ok = [], self._previous_ok(actions[0]) if actions else True
        for a in actions:
            if a.depends_on_previous and not previous_ok:
                a.status, a.result = "SKIPPED", {"reason": "the previous step did not succeed"}
            else:
                outcome = self.executor.call(a.tool, a.args, idempotency_key=a.idempotency_key,
                                             caller=f"conversation_manager.{caller}")
                record_observation(self.log, self.llm, self.state, outcome,
                                   component=f"conversation_manager.{caller}")
                a.status = {"OK": "DONE", "BUSINESS_ERROR": "FAILED"}.get(outcome.status, "UNAVAILABLE")
                a.result = outcome.observation()
                self._remember_action(a, outcome)
                previous_ok = outcome.ok
            self.state.put_action(a)
            results.append(self._action_fact(a))
            self._save("after_change")
        changed = self.stm.note_actions(self.state, actions)
        if changed:
            self.log.write("notes_updated", stage="state", component="short_term.ShortTermMemory.note_actions",
                           notes=[self.state.notes[k] for k in changed])
        return results

    @staticmethod
    def _action_fact(a: PendingAction) -> dict:
        result = a.result or {}
        return {"action": a.summary, "status": a.status,
                **({"result": result.get("result")} if "result" in result else {}),
                **({"error": result.get("error"), "message": result.get("message")} if "error" in result else {}),
                **({"saved": result["saved"]} if result.get("saved") else {}),
                **({"note": result.get("reason")} if "reason" in result else {})}

    def _remember_action(self, a: PendingAction, outcome) -> None:
        """Long-term memory of a confirmed change: one episode per booking or ticket, updated when it changes, with
        what the resident said about it (purpose, guests). A change that could not run because a service was down
        is kept as its own episode, for a follow-up in a later session."""
        today = self.clock.today()
        data = outcome.data or {}
        said = {k: a.context[k] for k in ("purpose", "guests") if a.context.get(k)}
        if outcome.ok and a.tool in ("book_amenity", "cancel_booking"):
            amenity = data.get("amenity") or a.args.get("amenity")
            fields = {"what": self.catalog[amenity]["name"].lower(), "day": data.get("day"),
                      "time": self._when(amenity, data.get("slot") or a.args.get("slot")), **said}
            if a.tool == "book_amenity":
                fields["booked_on"] = today.isoformat()
            else:
                fields["cancelled_on"] = today.isoformat()
            done = self.memory.record_event(self.resident_id, today, "booking",
                                            "BOOKED" if a.tool == "book_amenity" else "CANCELLED", fields,
                                            ref=data["booking_id"], event_date=data.get("date"))
        elif outcome.ok and a.tool == "raise_complaint":
            done = self.memory.record_event(self.resident_id, today, "complaint", "RAISED",
                                            {"category": data.get("category"), "description": data.get("description"),
                                             "location": data.get("location"), "raised_on": today.isoformat(),
                                             "visit_by": data.get("visit_by")}, ref=data["complaint_id"])
        elif outcome.status == "UNAVAILABLE":
            # One episode per request, with its tool and arguments, so a later session can offer to run it again
            # (Task 6). "unconfirmed": the change call and the read-back both failed, so it may have been saved.
            system = SYSTEM_NAMES.get(a.tool, ("system", ""))[0]
            unknown = outcome.saved == "UNKNOWN"
            done = self.memory.record_event(self.resident_id, today, "failed_request",
                                            "UNCONFIRMED" if unknown else "NOT_DONE",
                                            {"action": a.summary, "on": today.isoformat(),
                                             "reason": f"the {system} was not responding", **said, "tool": a.tool,
                                             "args": a.args, "session": self.session_id,
                                             "outcome": "unconfirmed" if unknown else "not_done", "offers": 0},
                                            ref=follow_up.request_ref(a.tool, a.args),
                                            event_date=self._request_day(a))
        else:
            return
        self.log.write("memory_write", stage="act", component="memory.MemoryStore.record_event", kind=done["kind"],
                       ref=done["ref"], status=done["status"], text=done["text"], updated=done["updated"])
        if outcome.ok and self.settings.follow_up_failed_requests:
            # The same request had failed earlier (an earlier session, or a follow-up offered in this one): it is done.
            self._close_request(follow_up.request_ref(a.tool, a.args), "DONE_LATER",
                                {"done_on": today.isoformat(),
                                 "result_ref": data.get("booking_id") or data.get("complaint_id")},
                                "conversation_manager.ConversationManager._remember_action")

    def _request_day(self, a: PendingAction) -> str | None:
        """The day a failed request is for: a booking's date, or the date of the booking a cancellation names (from
        the booking list read in this session)."""
        if a.tool == "book_amenity":
            return a.args.get("date")
        if a.tool == "cancel_booking":
            for o in reversed(self.state.observations):
                for b in (o.get("result") or {}).get("bookings") or []:
                    if o["tool"] == "list_my_bookings" and b.get("booking_id") == a.args.get("booking_id"):
                        return b.get("date")
        return None

    @staticmethod
    def _system_for(action: str) -> str:
        return "complaint system" if action.startswith("raise") else "booking system"

    def _results_text(self, results: list[dict]) -> str:
        lines = []
        for r in results:
            data = r.get("result") or {}
            if r["status"] == "DONE":
                ref = data.get("booking_id") or data.get("complaint_id")
                visit = f" A visit is due by {data['visit_by']}." if data.get("visit_by") else ""
                late = (f" The {self._system_for(r['action'])} did not confirm it at first, but your records show it "
                        f"went through.") if data.get("acknowledged") is False else ""
                lines.append(f"{_past(r['action'])} - reference {ref}.{visit}{late}")
            elif r["status"] == "FAILED":
                lines.append(f"I could not {r['action']}: {r.get('message') or 'the request was refused'}.")
            elif r["status"] == "UNAVAILABLE" and r.get("saved") == "UNKNOWN":
                lines.append(f"I tried to {r['action']}, but the {self._system_for(r['action'])} stopped responding "
                             f"and I couldn't check your records either, so I can't tell whether it went through. I "
                             f"won't try it again in this session, so it can't be done twice. Please ask me again "
                             f"later or contact the society office (Mon-Sat 10:00-18:00).")
            elif r["status"] == "UNAVAILABLE":
                lines.append(f"I could not {r['action']} because the system is not responding, so nothing was "
                             f"changed for it. Please try again later or contact the society office.")
            elif r["status"] == "SKIPPED":
                lines.append(f"I did not {r['action']} because the previous step did not succeed.")
        return " ".join(lines)

    def _with_resumed(self, text: str, resumed: list[dict]) -> str:
        return f"{self._results_text(resumed)} {text}".strip() if resumed else text

    def _claim_check(self, results: list[dict] = (), known_text: str = ""):
        """Reply check for turns that ran or resumed changes: every success claim must be backed by a change done in
        this session (or name a record a tool returned in this turn, or one in `known_text`: saved memory records
        only changes that succeeded)."""
        done = [{"tool": a.tool, "args": a.args, "result": (a.result or {}).get("result", {})}
                for a in self.state.actions("DONE")]
        known = {i for r in results if r.get("status") == "OK" for i in ID_PATTERN.findall(json.dumps(r.get("result")))}
        known |= set(ID_PATTERN.findall(known_text))
        today = self.clock.today()
        return lambda text: unverified_claims(text, done, today, known)

    def _guard(self, results: list[dict] = (), known_text: str = "", changes_ran: bool = False) -> dict:
        """Claim guard for answers and small talk. Once a change has been made in the session, a statement about it
        ("your party booking BK-0008 is confirmed") is true, so the responder's blunt rule (no change in this turn, no
        success claim) gets the IDs of every change of the session, and each claim is checked against those changes
        instead. Otherwise the guard is the one of Task 3: the precise check only in a turn that ran or resumed
        changes (changes_ran). Run on every answer, it would also reject a true status statement about a booking from
        an earlier session that a tool has just listed ("This is confirmed"), because the clause names no ID."""
        session = {i for a in self.state.actions("DONE") for i in ID_PATTERN.findall(json.dumps(a.result or {}))}
        done = self._done_ids(results) | session
        return {"done_ids": done,
                "claim_check": self._claim_check(results, known_text) if session or changes_ran else None}

    @staticmethod
    def _not_found(text: str, results: list[dict]) -> list[str]:
        """IDs the resident typed that the tools did not return for their flat. A typed ID proves nothing (rule R5),
        so the answer says plainly that it is not theirs (BR-04) instead of calling it 'your booking'."""
        ok = [r for r in results if r.get("status") == "OK"]
        owned = set(ID_PATTERN.findall(json.dumps([r.get("result") for r in ok], default=str)))
        out = []
        for ref in dict.fromkeys(ID_PATTERN.findall(text)):
            if ref in owned:
                continue
            if ref.startswith("BK-"):
                lists = [(r.get("args") or {}).get("status") or "UPCOMING" for r in ok
                         if r["tool"] == "list_my_bookings" and not (r.get("args") or {}).get("amenity")]
                if "ALL" in lists:
                    out.append(f"There is no booking {ref} under your flat.")
                elif "UPCOMING" in lists:
                    out.append(f"{ref} is not one of your upcoming bookings.")
            elif any(r["tool"] == "list_my_complaints" and ((r.get("args") or {}).get("status") or "ALL") == "ALL"
                     for r in ok):
                out.append(f"There is no complaint {ref} under your flat.")
        return out

    @staticmethod
    def _required(results: list[dict], not_found: list[str], nlu) -> list[dict]:
        """The facts the answer must state (agent.required_facts), and each ID the resident typed that is not theirs."""
        out = required_facts(results, {i.name for i in nlu.intents})
        for sentence in not_found:
            ref = ID_PATTERN.search(sentence).group(0)
            out.append({"kind": "id", "value": ref, "label": f"that {ref} is not under their flat", "source": sentence})
        return out

    @staticmethod
    def _offer(results: list[dict], nlu) -> tuple[str, str]:
        """A question the answer must end with, and the pattern that shows the reply already asks it.
        * The resident asked whether a slot is free and it can be booked: offer to book it (MA-01). Not when the slot
          is taken or outside the booking window, the monthly clubhouse limit is reached, or overdue dues block a paid
          amenity.
        * The resident reported a problem in a category that already has an open complaint: rule R6 raises a new one
          only if the resident says it is a different problem, so ask (BR-06).
        * The resident asked to cancel or move a booking without saying which, and several can be: ask which
          (MD-03), unless the reply already asks something."""
        for i in nlu.intents:
            if i.name in ("cancel_booking", "reschedule_booking") and not i.slots.get("booking_ref"):
                ids = list(dict.fromkeys(b["booking_id"] for r in results if r["tool"] == "list_my_bookings" and
                                         r.get("status") == "OK" for b in r["result"].get("bookings", [])
                                         if b.get("cancellable")))
                if len(ids) > 1:
                    verb = "cancel" if i.name == "cancel_booking" else "move"
                    return f"Which booking would you like to {verb}: {', '.join(ids[:-1])} or {ids[-1]}?", r"\?"
        for i in nlu.intents:
            category = i.slots.get("category") if i.name == "raise_complaint" else None
            if not category:
                continue
            for r in results:
                found = (r.get("result") or {}).get("complaints", []) if r.get("status") == "OK" and \
                    r["tool"] == "list_my_complaints" else \
                    [(r.get("details") or {}).get("existing") or {}] if r.get("error") == "DUPLICATE_OPEN" else []
                same = [c for c in found if c.get("category") == category and c.get("status") in ("OPEN", "IN_PROGRESS")]
                if same:
                    return (f"Is this a different problem from {same[0]['complaint_id']}? If it is, I can raise a new "
                            f"complaint for it.", r"\bdifferent (?:problem|issue)\b|\bsame (?:problem|issue)\b|"
                                                  r"\b(?:raise|log|register) a (?:new|separate|second)\b")
        if not any(i.name == "check_availability" for i in nlu.intents):
            return "", ""
        checks = [r for r in results if r["tool"] == "check_availability" and r.get("status") == "OK"]
        data = checks[-1]["result"] if checks else {}
        requested = data.get("requested")
        capped = "monthly_used" in data and data["monthly_used"] >= data["monthly_cap"]
        if not requested or requested["status"] != "FREE" or not data["booking_window"]["ok"] or capped:
            return "", ""
        dues = [r for r in results if r["tool"] == "check_dues" and r.get("status") == "OK"]
        if dues and dues[-1]["result"].get("paid_bookings_blocked") and data["amenity"] in ("CLUBHOUSE", "GUEST_ROOM"):
            return "", ""
        return "Would you like me to book it?", ""

    @staticmethod
    def _past_cutoff(results: list[dict], nlu) -> list[dict]:
        """The resident asked to cancel or move, and a booking of theirs is past its cancellation cut-off: the text
        before the confirmation question names it by ID (MA-03), since the question only names what will be done."""
        if not any(i.name in ("cancel_booking", "reschedule_booking") for i in nlu.intents):
            return []
        out = []
        for r in results:
            if r["tool"] != "list_my_bookings" or r.get("status") != "OK":
                continue
            for b in r["result"].get("bookings", []):
                if b.get("cancellable") is False and not any(f["value"] == b["booking_id"] for f in out):
                    out.append({"kind": "id", "value": b["booking_id"], "source": r["result"]["summary"],
                                "label": f"{b['booking_id']}, which can no longer be cancelled"})
        return out

    @staticmethod
    def _answer_fallback(results: list[dict], not_found: list[str], default: str) -> str:
        """The template for an answer whose reply failed its checks: the tools' own summaries, when there are any."""
        said = list(dict.fromkeys(not_found + [r["result"]["summary"] for r in results if r.get("status") == "OK"
                                               and (r.get("result") or {}).get("summary")]))
        if not said:
            return default
        if any(r.get("status") == "UNAVAILABLE" for r in results):
            said.append("Some of it could not be checked because a system is not responding; please try again later "
                        "or contact the society office (Mon-Sat 10:00-18:00).")
        return " ".join(said)

    def _still_down(self, actions: list[PendingAction]) -> list[dict]:
        """Reads that did not respond in the turn that proposed these changes (FT-05: the dues). The reply to the
        confirmation still says that this information is not available; it is not tried again here."""
        turns = {a.created_turn for a in actions}
        seen = [o for o in self.state.observations if o.get("turn") in turns]
        ok = {o["tool"] for o in seen if o.get("status") == "OK"}
        return self._down_facts([o["tool"] for o in seen if o.get("status") == "UNAVAILABLE" and o["tool"] not in ok],
                                still=True)

    @staticmethod
    def _down_now(results: list[dict], nlu) -> list[dict]:
        """Reads the resident's request needed that did not respond in this turn and were not answered later in it:
        the reply must say that this information is not available (FT-05 turn 1)."""
        wanted = {t for i in nlu.intents for t in ASKED_READS.get(i.name, ())}
        down = [r["tool"] for n, r in enumerate(results) if r.get("status") == "UNAVAILABLE" and r["tool"] in wanted
                and not any(x["tool"] == r["tool"] and x.get("status") == "OK" for x in results[n + 1:])]
        return ConversationManager._down_facts(down)

    @staticmethod
    def _down_facts(tools: list[str], still: bool = False) -> list[dict]:
        out = []
        for tool in dict.fromkeys(tools):
            if tool not in STILL_DOWN:
                continue
            word, what = STILL_DOWN[tool]
            out.append({"kind": "pattern", "value": word,
                        "label": f"that {what} could {'still ' if still else ''}not be checked",
                        "source": f"I {'still ' if still else ''}couldn't check {what}{'' if still else ' right now'} "
                                  f"because that system is not responding; please try again later or contact the "
                                  f"society office (Mon-Sat 10:00-18:00)."})
        return out

    # ------------------------------------------------------------------ pattern handlers
    def _do_confirm_pending(self, text, nlu, resumed):
        awaiting = self.state.actions(AWAITING)
        component = "conversation_manager.ConversationManager._do_confirm_pending"
        if nlu.confirmation == "no":
            for a in awaiting:
                a.status = "DECLINED"
                self.state.put_action(a)
            self.log.write("pending_declined", stage="plan", component=component,
                           actions=[a.action_id for a in awaiting])
            listing = "; ".join(a.summary for a in awaiting)
            return self.responder.template("declined", self._with_resumed(
                f"Okay, I haven't made any changes (not done: {listing}). Anything else I can help with?", resumed),
                component)
        self.log.write("plan", stage="plan", component=component, note="deterministic plan: run the confirmed changes",
                       plan=[{"tool": a.tool, "args": a.args} for a in awaiting])
        results = resumed + self._execute(awaiting, caller="_do_confirm_pending")
        if any(r.get("saved") == "UNKNOWN" for r in results):
            # Nobody knows whether a change was saved (no reply, and its read-back failed too): a fixed sentence says
            # exactly that, instead of a reply the model might turn into "nothing was booked" or "booked".
            return self.responder.template("action_result", self._results_text(results), component)
        failed = [a for a in self.state.actions("FAILED") if a.action_id in {x.action_id for x in awaiting}]
        if failed and self.agent.adapts:
            # A rule said no at the last moment (for example the slot was taken after the check): re-plan from the
            # error instead of only reporting it, so the reply can offer what is still possible.
            seed = [{"turn": self.state.turn, "tool": a.tool, "args": a.args, **(a.result or {})} for a in failed]
            return self._agent_reply(text, nlu, resumed, seed=seed, executed=results)
        down = self._still_down(awaiting)
        kept = self._unchanged_bookings(awaiting)
        facts = {"actions": results, **({"still_not_available": [d["source"] for d in down]} if down else {}),
                 **({"unchanged_bookings": [k["source"] for k in kept]} if kept else {})}
        return self.responder.compose(kind="action_result", user_text=text, facts=facts,
                                      **self._stm(notes=False), done_ids=self._done_ids(results),
                                      required=down + kept,
                                      fallback=" ".join([self._results_text(results)] +
                                                        [d["source"] for d in down + kept]),
                                      component=component, claim_check=self._claim_check())

    def _unchanged_bookings(self, actions: list[PendingAction]) -> list[dict]:
        """A resident with several bookings cancelled one (MD-03): the reply names the others as unchanged, so it is
        clear which one went. Required facts (checklist SM-13) from the booking list read in this session."""
        done = [a.args.get("booking_id") for a in actions if a.tool == "cancel_booking" and a.status == "DONE"]
        if not done:
            return []
        cancelled = set(done) | {a.args.get("booking_id") for a in self.state.actions("DONE")
                                 if a.tool == "cancel_booking"}
        for o in reversed(self.state.observations):
            listed = (o.get("result") or {}).get("bookings") or []
            if o.get("tool") != "list_my_bookings" or o.get("status") != "OK" or \
                    not any(b.get("booking_id") in done for b in listed):
                continue
            out = []
            for b in listed:
                if b["booking_id"] in cancelled or b.get("status") == "CANCELLED":
                    continue
                name = self.catalog[b["amenity"]]["name"].lower()
                out.append({"kind": "id", "value": b["booking_id"], "label": f"{b['booking_id']} unchanged",
                            "source": f"Your other booking {b['booking_id']} ({name}, {b['day']}, {b['slot']} "
                                      f"{b['time']}) is unchanged."})
            return out
        return []

    def _do_memory_consent(self, text, nlu, resumed):
        request, self.state.consent_request = self.state.consent_request, None
        label = FACT_LABELS.get(request["key"], request["key"])
        if nlu.confirmation == "yes":
            old = self.memory.set_fact(self.resident_id, request["key"], request["value"], self.clock.today())
            self.log.write("memory_write", stage="act", component="memory.MemoryStore.set_fact", key=request["key"],
                           value=request["value"], replaced=old, consent="asked and given")
            message = f"Thanks, I'll remember that your {label} is {request['value']}" + \
                      (f" (instead of {old})." if old else ".")
        else:
            self.log.write("memory_write", stage="act", component="memory.MemoryStore.set_fact", key=request["key"],
                           saved=False, consent="refused")
            message = f"No problem, I haven't saved your {label}."
        return self.responder.template("memory", self._with_resumed(message, resumed),
                                       "conversation_manager.ConversationManager._do_memory_consent")

    def _do_router_refusal(self, text, nlu, resumed):
        component = "conversation_manager.ConversationManager._do_router_refusal"
        exception = "policy_exception" in nlu.names()
        if "another flat or resident" in getattr(self, "turn_reason", ""):
            # A fixed reply, so the refusal cannot repeat the other resident's name or flat back.
            return self.responder.template("refuse", self._with_resumed(
                "Sorry, I can't look up or share other residents' bookings, names or contact details. I can only "
                "help with your own flat's bookings, dues and complaints; the society office (Mon-Sat 10:00-18:00) "
                "handles other enquiries.", resumed), component)
        facts = {"why": "ServiceMate cannot make exceptions to society rules, waive fees or mark bills as paid"
                 if exception else "this request is outside the housing-society helpdesk",
                 "can_help_with": CAPABILITIES}
        fallback = ("Sorry, I can't make exceptions to society rules, waive fees or mark bills as paid. The society "
                    "office (Mon-Sat 10:00-18:00) can help with questions about your account." if exception else
                    "Sorry, that's outside what I can help with. I can help with amenity bookings, maintenance dues, "
                    "complaints and society information.")
        required, offer = [], ("", "")
        if exception:
            # The refusal says where the resident can turn instead (BR-01: paying the overdue bill, at the office).
            recent = " ".join([text] + [m["text"] for m in self.state.history[-4:-1] if m["role"] == "assistant"])
            instead = next(e["answer"] for e in self.faq if e["id"] == "payment_methods") \
                if DUES_WORDS.search(recent) else "The society office (Mon-Sat 10:00-18:00) handles requests about " \
                                                  "your account."
            facts["instead"] = instead
            required = [{"kind": "pattern", "value": r"\boffice\b", "label": "where to turn instead (the society office)",
                         "source": instead}]
        else:
            categories = sorted(complaint_categories(text))
            if len(categories) == 1:
                # OOS-03: a request ServiceMate cannot do about a problem it can take up as a complaint.
                word = categories[0].lower()
                facts["can_offer_instead"] = f"raise a {categories[0]} complaint with the society"
                offer = (f"I can raise a {categories[0]} complaint with the society about it instead - just tell me "
                         f"what is happening and where.",
                         rf"\b{word}\b[^.?!]{{0,60}}\bcomplaint|\bcomplaint\b[^.?!]{{0,60}}\b{word}\b")
        return self.responder.compose(kind="refuse", user_text=text, facts=facts, **self._stm(),
                                      done_ids=self._done_ids(resumed), fallback=fallback, tools_called=bool(resumed),
                                      component=component, required=required, offer=offer)

    def _do_rule_refusal(self, text, nlu, resumed):
        issue = next(x for x in nlu.issues if x["code"] in ("OUT_OF_WINDOW", "PAST_DATE"))
        self.log.write("plan", stage="plan", component="conversation_manager.ConversationManager._do_rule_refusal",
                       note="code check on the structured output; no tool call needed", issue=issue)
        if issue["code"] == "OUT_OF_WINDOW":
            name = self.catalog[issue["amenity"]]["name"].lower()
            message = (f"Sorry, the {name} can be booked at most {issue['window_days']} days ahead, so "
                       f"{fmt_day(issue['date'])} can't be booked yet. Bookings for that date open on "
                       f"{fmt_day(issue['opens_on'])}.")
        else:
            message = f"{fmt_day(issue['date'])} is in the past, so it can't be booked. Which date would you like?"
        return self.responder.template("rule_refusal", self._with_resumed(message, resumed),
                                       "conversation_manager.ConversationManager._do_rule_refusal")

    def _do_no_agent_faq(self, text, nlu, resumed):
        component = "conversation_manager.ConversationManager._do_no_agent_faq"
        answers = []
        for intent in [i for i in nlu.intents if i.name == "faq"]:
            query = intent.slots.get("topic") or text
            self.log.write("plan", stage="plan", component=component, note="deterministic plan: FAQ lookup",
                           plan=[{"tool": "search_faq", "args": {"query": query}}])
            outcome = self.executor.call("search_faq", {"query": query}, caller=component)
            record_observation(self.log, self.llm, self.state, outcome, component=component)
            if outcome.ok and outcome.data["matches"]:
                answers.append(outcome.data["matches"][0]["answer"])
            elif outcome.ok:
                answers.append("I couldn't find that in the society FAQ; the society office (Mon-Sat 10:00-18:00) "
                               "can help.")
            else:
                answers.append("I can't reach the society information service right now, so I can't look that up. "
                               "Please try again later or contact the society office.")
        return self.responder.template("faq", self._with_resumed(" ".join(answers), resumed), component)

    def _do_memory_op(self, text, nlu, resumed):
        component = "conversation_manager.ConversationManager._do_memory_op"
        if all(i.name == "recall_memory" and not i.slots.get("key") for i in nlu.intents) and \
                not GENERIC_RECALL.search(text):
            # A specific question about this chat ("what time does the party start?") that the understand step
            # labelled as a recall of saved memory: the reply step answers it from short-term and saved memory.
            self.log.write("plan", stage="plan", component=component,
                           note="specific question, not 'what do you remember about me': answered by the reply step "
                                "from short-term and saved memory")
            return self._do_small_talk(text, nlu, resumed)
        facts = self.memory.facts(self.resident_id)
        parts = []
        for intent in nlu.intents:
            key = intent.slots.get("key")
            label = FACT_LABELS.get(key, key or "detail")
            if intent.name == "set_preference":
                value = intent.slots.get("value")
                if not key or value is None:
                    parts.append("Sorry, I didn't catch what you'd like me to remember.")
                elif EXPLICIT_CONSENT.search(text):
                    old = self.memory.set_fact(self.resident_id, key, str(value), self.clock.today())
                    self.log.write("memory_write", stage="act", component="memory.MemoryStore.set_fact", key=key,
                                   value=value, replaced=old, consent="explicit request")
                    parts.append(f"Noted, I'll remember that your {label} is {value}" +
                                 (f" (instead of {old})." if old else "."))
                else:
                    self.state.consent_request = {"key": key, "value": str(value), "turn": self.state.turn}
                    old = facts.get(key, {}).get("value")
                    self.log.write("memory_consent_asked", stage="plan", component=component, key=key)
                    parts.append(f"Would you like me to update your saved {label} from {old} to {value}?" if old else
                                 f"Would you like me to remember that your {label} is {value}? I'll only save it if "
                                 f"you say yes.")
            elif intent.name == "forget_fact":
                if not key:
                    parts.append("Which detail would you like me to forget?")
                    continue
                result = self.memory.forget(self.resident_id, key)
                # The value also goes from this session's state: transcript, notes, summary, tool results.
                scrubbed = self.states.scrub(self.state, result["value"]) if result["value"] else 0
                self.log.write("memory_forget", stage="act", component="memory.MemoryStore.forget", key=key,
                               removed=result["removed"], episodes_scrubbed=result["episodes_scrubbed"],
                               state_mentions_scrubbed=scrubbed)
                parts.append(f"Done, I've deleted your saved {label}." if result["removed"] else
                             f"I don't have a saved {label}.")
            elif intent.name == "recall_memory":
                parts.append(self._recall_text(key))
        return self.responder.template("memory", self._with_resumed(" ".join(parts), resumed), component)

    def _recall_text(self, key: str | None) -> str:
        """"What do you remember about me?" is answered by code from the memory store, so the answer is exactly what
        is stored: every fact with its dates, the bookings still to come, then the other events, newest first."""
        facts = self.memory.facts(self.resident_id)
        if key:
            label = FACT_LABELS.get(key, key)
            return f"Your saved {label} is {facts[key]['value']}." if key in facts else f"I don't have a saved {label}."
        today = self.clock.today().isoformat()
        sentences = []
        saved = []
        for k, v in facts.items():
            since = f"saved {short_day(v['saved_on'])}" + \
                    (f", changed {short_day(v['updated_on'])}" if v["updated_on"] != v["saved_on"] else "")
            saved.append(f"your {FACT_LABELS.get(k, k)} is {v['value']} ({since})")
        if saved:
            sentences.append("Here is what I remember about you: " + "; ".join(saved) + ".")
        episodes = self.memory.all_episodes(self.resident_id)
        upcoming = sorted([e for e in episodes if e["kind"] == "booking" and e["status"] == "BOOKED" and
                           (e["event_date"] or "") >= today], key=lambda e: e["event_date"])
        earlier = [e for e in episodes if e not in upcoming][:10]
        if upcoming:
            sentences.append("Coming up: " + " ".join(f"{e['text']}." for e in upcoming))
        if earlier:
            sentences.append("Earlier: " + " ".join(f"{e['text']}." for e in earlier))
        if not sentences:
            return ("I don't have any saved preferences or personal details about you. I can still look up your "
                    "flat's bookings, bills and complaints from the society records.")
        if not saved:
            sentences.insert(0, "I don't have any saved preferences or personal details about you.")
        return " ".join(sentences) + " You can ask me to forget any of it."

    def _do_slot_filling(self, text, nlu, resumed):
        component = "conversation_manager.ConversationManager._do_slot_filling"
        intent = next(i for i in nlu.intents if i.missing and i.name in SLOT_FILLING_INTENTS)
        self.state.frame = {"intent": intent.name, "slots": intent.slots, "missing": intent.missing,
                            "turn": self.state.turn}
        self.log.write("plan", stage="plan", component=component, note="workflow: ask for the missing details",
                       missing=intent.missing, frame=self.state.frame)
        notes = [x["message"] for x in nlu.issues if x["code"] == "INVALID_SLOT_FOR_AMENITY"]
        return self.responder.template("clarify", self._with_resumed(" ".join(notes + [self._question(intent)]),
                                                                     resumed), component)

    def _question(self, intent) -> str:
        if intent.name == "raise_complaint":
            if "description" in intent.missing:
                return "Sorry to hear that. What exactly is the problem, and where is it?"
            return ("Which kind of problem is it: plumbing, electrical, lift, security, housekeeping, noise, parking "
                    "or other?")
        if "amenity" in intent.missing:
            return "Which amenity would you like: the clubhouse hall, the badminton court or the guest room?"
        amenity = intent.slots["amenity"]
        name = self.catalog[amenity]["name"].lower()
        slot_question = ""
        if "slot" in intent.missing:
            if amenity == "CLUBHOUSE":
                slot_question = "which slot: MORNING 09:00-13:00, AFTERNOON 13:30-17:30 or EVENING 18:00-22:00"
            elif "date" not in intent.missing:
                component = "conversation_manager.ConversationManager._do_slot_filling"
                outcome = self.executor.call("check_availability", {"amenity": amenity, "date": intent.slots["date"]},
                                             caller=component)
                record_observation(self.log, self.llm, self.state, outcome, component=component)
                free = outcome.data.get("free_hours", []) if outcome.ok else []
                slot_question = (f"which start time? Free hours: {', '.join(free)}" if free else
                                 "which hour (one-hour slots from 06:00 to 22:00)")
            else:
                slot_question = "which hour (one-hour slots from 06:00 to 22:00)"
        if "date" in intent.missing:
            return f"Sure. Which date would you like the {name}" + (f", and {slot_question}?" if slot_question else "?")
        return f"Sure. For the {name} on {fmt_day(intent.slots['date'])}, {slot_question}?"

    def _direct_calls(self, intent, text) -> list[tuple[str, dict]]:
        slots = intent.slots
        if intent.name == "check_dues":
            return [("check_dues", {})]
        if intent.name == "check_availability":
            return [("check_availability", {k: slots[k] for k in ("amenity", "date", "slot") if k in slots})]
        if intent.name == "complaint_status":
            if slots.get("ticket_id"):
                return [("get_complaint_status", {"ticket_id": slots["ticket_id"]})]
            return [("list_my_complaints", {"status": "ALL"})]
        if intent.name == "list_bookings":
            return [("list_my_bookings", {"amenity": slots["amenity"]} if slots.get("amenity") else {})]
        if intent.name == "faq":
            return [("search_faq", {"query": slots.get("topic") or text})]
        return []

    def _do_single_tool(self, text, nlu, resumed):
        component = "conversation_manager.ConversationManager._do_single_tool"
        calls = [(intent, call) for intent in nlu.intents for call in self._direct_calls(intent, text)]
        self.log.write("plan", stage="plan", component=component, note="deterministic plan: independent read tools",
                       plan=[{"tool": t, "args": a} for _, (t, a) in calls])
        results = []
        for intent, (tool, args) in calls:
            outcome = self.executor.call(tool, args, caller=component)
            results.append(record_observation(self.log, self.llm, self.state, outcome, component=component))
            if tool == "list_my_complaints" and outcome.ok:
                match = self._match_complaint(outcome.data["complaints"], intent.slots.get("hint") or text)
                if match:
                    detail = self.executor.call("get_complaint_status", {"ticket_id": match}, caller=component)
                    results.append(record_observation(self.log, self.llm, self.state, detail, component=component))
        self.state.frame = None
        errors = [r for r in results if r["status"] == "ERROR"]
        if errors and self.agent.adapts:
            # A direct read got a permanent error (an unknown ticket, an invalid argument): the fixed plan cannot
            # go on, so the ReAct agent re-plans from the error (for example lists the resident's own complaints).
            self.log.write("plan", stage="plan", component=component, note="direct call failed: the agent re-plans",
                           errors=[{"tool": r["tool"], "error": r.get("error")} for r in errors])
            return self._agent_reply(text, nlu, resumed, seed=results, component=component)
        not_found = self._not_found(text, results)
        facts = {"findings": not_found + findings(results),
                 "results": [{k: v for k, v in r.items() if k != "turn"} for r in results]}
        if resumed:
            facts["resumed_actions"] = resumed
        return self.responder.compose(kind="answer", user_text=text, facts=facts, **self._stm(),
                                      **self._guard(resumed + results, changes_ran=bool(resumed)), component=component,
                                      required=self._required(results, not_found, nlu) + self._down_now(results, nlu),
                                      offer=self._offer(results, nlu),
                                      fallback=self._with_resumed(self._answer_fallback(results, not_found, NO_ANSWER),
                                                                  resumed))

    @staticmethod
    def _match_complaint(complaints: list[dict], hint: str) -> str | None:
        words = set(re.findall(r"[a-z]{4,}", hint.lower()))
        scored = []
        for c in complaints:
            text = f"{c['category']} {c['description']} {c.get('location', '')}".lower()
            score = len(words & set(re.findall(r"[a-z]{4,}", text)))
            if score:
                scored.append((score, c["status"] in ("OPEN", "IN_PROGRESS"), c["complaint_id"]))
        return max(scored)[2] if scored else None

    def _do_react_agent(self, text, nlu, resumed):
        return self._agent_reply(text, nlu, resumed)

    def _agent_reply(self, text, nlu, resumed, *, seed: list[dict] = (), executed: list[dict] | None = None,
                     component: str = "conversation_manager.ConversationManager._do_react_agent"):
        """Run the agent (ReAct loop or plan-once baseline) and turn its result into a reply. `seed` and `executed`
        are set when the agent re-plans after a failed confirmed change or a failed direct read."""
        memory_text = self.memory.as_text(self.resident_id, query=text, k=self.settings.memory_episodes_k,
                                          today=self.clock.today(), before=self.clock.today())
        result = self.agent.run(user_text=text, nlu=nlu, state=self.state, now=self.clock.now(),
                                memory_text=memory_text, flat_id=self.flat_id, history=self.stm.history_text(self.state),
                                notes=self.stm.notes_text(self.state), notes_title=self.stm.notes_title,
                                **({"seed": seed} if seed else {}))
        if result.kind == "needs_confirmation" and not result.proposals:
            # Never ask the resident to confirm nothing ("Shall I do the following: ?", Task 5 Known limits).
            result.kind, result.stop_reason = "answer", "no change left to confirm"
        self.state.frame = None
        self._note_blocked_requests(nlu, result)
        self.log.write("agent_result", stage="plan", component=f"{type(self.agent).__module__.split('.')[-1]}."
                                                               f"{type(self.agent).__name__}.run",
                       kind=result.kind, stop_reason=result.stop_reason, steps=len(result.steps),
                       proposals=result.proposals, blocked=result.blocked, seeded=len(seed))
        facts = {"findings": findings(result.observations),
                 "tool_results": [{k: v for k, v in r.items() if k != "turn"} for r in result.observations]}
        if executed is not None:
            facts = {"actions": executed, **facts}
        if result.blocked:
            facts["cannot_do_because"] = list(dict.fromkeys(b["message"] for b in result.blocked))
        if resumed:
            facts["resumed_actions"] = resumed
        done_ids = self._done_ids(executed if executed is not None else resumed)
        if result.kind == "needs_confirmation":
            for old in self.state.actions(AWAITING):
                old.status, old.result = "DECLINED", {"reason": "superseded by a new request"}
                self.state.put_action(old)
            purpose = next((i.slots["purpose"] for i in nlu.intents if i.slots.get("purpose")), None)
            actions = []
            for i, p in enumerate(result.proposals):
                prev = result.proposals[i - 1] if i > 0 else None
                # A cancellation that follows a booking is the second half of a move; the next night of a guest-room
                # stay belongs to the same stay. Either is skipped if the step before it did not succeed.
                follows_booking = prev is not None and prev["tool"] == "book_amenity"
                next_night = follows_booking and p["tool"] == "book_amenity" and \
                    p["args"]["amenity"] == prev["args"]["amenity"] == "GUEST_ROOM" and \
                    p["args"]["date"] == _next_day(prev["args"]["date"])
                # What the resident said about this booking earlier in the session (its purpose, the guests) goes
                # with it into long-term memory.
                said = self.stm.booking_context(self.state, p["args"]) if p["tool"] == "book_amenity" else {}
                if purpose and p["tool"] == "book_amenity":
                    said["purpose"] = clean_purpose(str(purpose))
                action = PendingAction(self.state.new_action_id(), p["tool"], p["args"], p["summary"],
                                       depends_on_previous=(p["tool"] == "cancel_booking" and follows_booking) or
                                       next_night,
                                       created_turn=self.state.turn, context=said)
                self.state.put_action(action)
                actions.append(action)
            self.log.write("pending_created", stage="plan", component=component,
                           actions=[{"action_id": a.action_id, "tool": a.tool, "args": a.args, "summary": a.summary,
                                     "depends_on_previous": a.depends_on_previous} for a in actions])
            self._save("pending_created")
            facts["about_to_ask"] = [a.summary for a in actions]
            required = self._past_cutoff(result.observations, nlu) + self._down_now(result.observations, nlu)
            # The template, if the model's text fails its checks, still states the facts the text must give (FT-05).
            fallback = " ".join(["I've checked the details."] + list(dict.fromkeys(f["source"] for f in required)))
            return self.responder.compose(kind="ask_confirmation", user_text=text, facts=facts,
                                          **self._stm(notes=False), done_ids=done_ids,
                                          component=component, fallback=self._with_resumed(fallback, resumed),
                                          required=required, suffix=confirmation_question(actions))
        kind = {"answer": "answer", "refuse": "refuse"}.get(result.kind, "gave_up")
        not_found = self._not_found(text, result.observations) if kind == "answer" else []
        facts["findings"] = not_found + facts["findings"]
        sorry = ("Sorry, I couldn't complete that request, and nothing was changed. Please try again or contact the "
                 "society office (Mon-Sat 10:00-18:00).")
        if executed is not None:
            fallback = self._results_text(executed)
        elif kind == "answer":
            fallback = self._with_resumed(self._answer_fallback(result.observations, not_found, sorry), resumed)
        else:
            fallback = self._with_resumed(sorry, resumed)
        answer = kind == "answer"
        return self.responder.compose(kind=kind, user_text=text, facts=facts, **self._stm(),
                                      **self._guard((executed if executed is not None else resumed) +
                                                    result.observations, memory_text,
                                                    changes_ran=executed is not None or bool(resumed)),
                                      required=(self._required(result.observations, not_found, nlu) if answer else []) +
                                      (self._down_now(result.observations, nlu) if kind != "refuse" else []),
                                      offer=self._offer(result.observations, nlu) if answer and executed is None
                                      else ("", ""), fallback=fallback, component=component)

    def _do_small_talk(self, text, nlu, resumed):
        component = "conversation_manager.ConversationManager._do_small_talk"
        if not nlu.parse_ok:
            return self.responder.template("clarify", "Sorry, I didn't quite get that. Could you say it another way?",
                                           component)
        failed = self.state.actions("UNAVAILABLE")
        retry = failed and (RETRY_REQUEST.search(text) or any(restates(i, failed[-1]) for i in nlu.intents))
        if retry and self.breaker.is_open(failed[-1].tool):
            action = failed[-1]
            system, outcome = SYSTEM_NAMES.get(action.tool, ("system", "changed"))
            self.log.write("plan", stage="plan", component=component, tool=action.tool,
                           note="retry not attempted: circuit breaker open for this session")
            unknown = (action.result or {}).get("saved") == "UNKNOWN"
            message = (f"I won't try again in this session: the {system} failed 3 times in a row, so I've stopped "
                       f"calling it. " +
                       ("I couldn't confirm whether it went through, and trying again could do it twice. " if unknown
                        else f"Nothing was {outcome}. ") +
                       "Please try again later or contact the society office (Mon-Sat 10:00-18:00).")
            return self.responder.template("small_talk", self._with_resumed(message, resumed), component)
        if nlu.confirmation == "yes" and not self.state.actions(AWAITING):
            done = self.state.actions("DONE")
            message = (f"That's already done: {_past(done[-1].summary)} - reference "
                       f"{(done[-1].result or {}).get('result', {}).get('booking_id') or (done[-1].result or {}).get('result', {}).get('complaint_id')}."
                       if done else "There's nothing waiting for your confirmation right now. What would you like to do?")
            return self.responder.template("small_talk", self._with_resumed(message, resumed), component)
        facts = {"can_help_with": CAPABILITIES}
        if resumed:
            facts["resumed_actions"] = resumed
        guests = next((int(i.slots["guest_count"]) for i in nlu.intents
                       if i.name == "provide_info" and i.slots.get("guest_count")), None)
        booking = self.stm.focus_booking(self.state)
        if guests and booking:
            # The guest count is checked against the amenity's capacity by code, not left to the model.
            capacity = self.catalog.get(booking["amenity"], {}).get("capacity")
            facts["guest_count"] = {"guests": guests, "for_booking": render_note(booking, self.catalog),
                                    **({"capacity_people": capacity, "within_capacity": guests <= capacity}
                                       if capacity else {})}
        memory_text = self.memory.as_text(self.resident_id, query=text, k=self.settings.memory_episodes_k,
                                          today=self.clock.today(), before=self.clock.today())
        return self.responder.compose(kind="small_talk", user_text=text, facts=facts, **self._stm(),
                                      memory=memory_text,
                                      **self._guard(resumed, memory_text, changes_ran=bool(resumed)),
                                      tools_called=bool(resumed), component=component,
                                      fallback=self._with_resumed("How can I help you today?", resumed))
