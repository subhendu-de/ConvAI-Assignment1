"""Unit tests for ServiceMate's deterministic parts and wiring (no real LLM; ScriptedLLM replays fixed outputs)."""
import csv
import io
import json
import re
import sys
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from servicemate import follow_up  # noqa: E402
from servicemate.agent import check_proposals, incomplete, precheck, required_facts  # noqa: E402
from servicemate.case_eval import CaseRun, TurnLog, _memory_checks, _refused, match_db  # noqa: E402
from servicemate.claims import success_claims, unverified_claims  # noqa: E402
from servicemate.config import Settings  # noqa: E402
from servicemate.context import ContextBuilder, Part, load_prompts  # noqa: E402
from servicemate.conversation_manager import ConversationManager, make_log  # noqa: E402
from servicemate.dates import FrozenClock, find_dates, find_times  # noqa: E402
from servicemate.db import connect, create_database  # noqa: E402
from servicemate.evaluation import score_turn  # noqa: E402
from servicemate.event_log import EventLog, Redactor  # noqa: E402
from servicemate.llm import PrefixCache, ScriptedLLM  # noqa: E402
from servicemate.memory import MemoryStore, rank_episodes  # noqa: E402
from servicemate.nlu import Intent, NLUResult, Understander, extract_json  # noqa: E402
from servicemate.reliability import CircuitBreaker, FaultInjector, SimulatedCrash, ToolExecutor  # noqa: E402
from servicemate.responder import Responder, last_full_sentence, missing_facts  # noqa: E402
from servicemate.router import PATTERNS, route  # noqa: E402
from servicemate.privacy import scan_stores  # noqa: E402
from servicemate.short_term import ShortTermMemory, clean_purpose  # noqa: E402
from servicemate.state import AWAITING, ConversationState, PendingAction  # noqa: E402
from servicemate.tools import ToolContext, ToolError, ToolRegistry  # noqa: E402

TUE = date(2026, 12, 1)


@pytest.mark.parametrize("text, expected", [
    ("Can I book the clubhouse this Saturday afternoon?", ["2026-12-05"]),
    ("Book the clubhouse on Sunday the 6th, evening.", ["2026-12-06"]),
    ("Book the clubhouse for the 15th of January, evening.", ["2027-01-15"]),
    ("Is it free this Saturday evening? It's for my daughter's 7th birthday party.", ["2026-12-05"]),
    ("the guest room from the 18th to the 20th of December", ["2026-12-18", "2026-12-20"]),
    ("Book the badminton court for tomorrow at 6 am", ["2026-12-02"]),
    ("Sorry, I couldn't book the clubhouse hall on Sat 12 Dec 2026, EVENING 18:00-22:00. Please contact the society "
     "office (Mon-Sat 10:00-18:00).", ["2026-12-12"]),
])
def test_find_dates(text, expected):
    assert [d.isoformat() for d in find_dates(text, TUE)] == expected


@pytest.mark.parametrize("text, expected", [("7 pm.", ["19:00"]), ("on Friday from 8 to 9 pm", ["20:00"]),
                                            ("I play at 7 in the morning", ["07:00"]), ("40 guests", [])])
def test_find_times(text, expected):
    assert find_times(text) == expected


class NullLog:
    def __init__(self):
        self.events = []

    def write(self, event, **fields):
        self.events.append({"event": event, **fields})


@pytest.fixture()
def backend(tmp_path):
    settings = Settings()
    rules = json.loads((settings.data_dir / "business_rules.json").read_text(encoding="utf-8"))
    profiles = json.loads((settings.tests_dir / "fault_profiles.json").read_text(encoding="utf-8"))
    faq = json.loads((settings.data_dir / "faq.json").read_text(encoding="utf-8"))["entries"]
    create_database(tmp_path / "society.db", settings.data_dir / "seed_db.json", rules)

    def make(resident="R005", flat="A-304", now="2026-12-01T10:00", scripted=None, read_back=False, max_attempts=None):
        conn = connect(tmp_path / "society.db")
        ctx = ToolContext(conn, resident, flat, FrozenClock(datetime.fromisoformat(now)), rules, faq)
        log = NullLog()
        injector = FaultInjector(profiles, "P0_clean", 121, "test", scripted)
        policy = {**profiles["retry_policy"], **({"max_attempts_per_call": max_attempts} if max_attempts else {})}
        executor = ToolExecutor(ToolRegistry(rules), ctx, injector, CircuitBreaker(3), log, policy, {},
                                sleep=lambda s: None, read_back=read_back)
        return executor, conn, log

    return make


def test_lost_ack_retry_books_once_and_replays(backend):
    executor, conn, _ = backend(scripted=[{"tool": "book_amenity", "logical_call": 1, "attempts": ["LOST_ACK", "OK"]}])
    args = {"amenity": "GUEST_ROOM", "date": "2026-12-22", "slot": "NIGHT"}
    outcome = executor.call("book_amenity", args, idempotency_key="k1")
    assert outcome.ok and outcome.attempts == 2 and outcome.replayed
    rows = conn.execute("SELECT * FROM bookings WHERE date = '2026-12-22' AND amenity = 'GUEST_ROOM'").fetchall()
    assert len(rows) == 1 and rows[0]["booking_id"] == outcome.data["booking_id"]


def test_three_failures_open_breaker_and_stop_calls(backend):
    plan = [{"tool": "book_amenity", "logical_call": 1, "attempts": ["SERVER_ERROR", "TIMEOUT", "SERVER_ERROR"]}]
    executor, conn, log = backend(scripted=plan)
    args = {"amenity": "CLUBHOUSE", "date": "2026-12-12", "slot": "EVENING"}
    first = executor.call("book_amenity", args, idempotency_key="k2")
    second = executor.call("book_amenity", args, idempotency_key="k2")
    assert first.status == "UNAVAILABLE" and first.attempts == 3
    assert second.status == "UNAVAILABLE" and second.attempts == 0 and second.error_code == "CIRCUIT_OPEN"
    assert [e["outcome"] for e in log.events if e["event"] == "tool_attempt"] == ["TRANSIENT_FAILURE"] * 3
    assert executor.call("check_dues", {}).ok
    assert conn.execute("SELECT COUNT(*) FROM bookings WHERE date = '2026-12-12' AND amenity = 'CLUBHOUSE'").fetchone()[0] == 0


def test_business_error_is_not_retried_and_does_not_leak(backend):
    executor, _, _ = backend(resident="R006", flat="B-404")
    outcome = executor.call("cancel_booking", {"booking_id": "BK-0002"}, idempotency_key="k3")
    assert outcome.status == "BUSINESS_ERROR" and outcome.error_code == "NOT_FOUND" and outcome.attempts == 1
    assert "A-101" not in json.dumps(outcome.observation())


@pytest.mark.parametrize("now, allowed", [("2026-12-10T10:00", True), ("2026-12-11T10:00", False)])
def test_dues_block_boundary(backend, now, allowed):
    executor, _, _ = backend(resident="R006", flat="B-404", now=now)
    outcome = executor.call("book_amenity", {"amenity": "GUEST_ROOM", "date": "2026-12-15", "slot": "NIGHT"},
                            idempotency_key=f"k-{now}")
    assert outcome.ok is allowed
    if not allowed:
        assert outcome.error_code == "DUES_BLOCKED"


def test_llm_cannot_choose_the_resident(backend):
    executor, _, _ = backend()
    with pytest.raises(ToolError):
        executor.registry.validate_args("check_dues", {"flat_id": "B-202"})


# SM-12: rule R4 from the rules file, just before, at and just after the 24-hour cut-off of BK-0001 (Wed 2 Dec, 18:00).
@pytest.mark.parametrize("now, cancellable", [("2026-12-01T17:59", True), ("2026-12-01T18:00", True),
                                              ("2026-12-01T18:01", False)])
def test_cancellation_cutoff_boundary(backend, now, cancellable):
    executor, _, _ = backend(resident="R003", flat="A-101", now=now)
    [booking] = [b for b in executor.call("list_my_bookings", {}).data["bookings"] if b["booking_id"] == "BK-0001"]
    assert booking["cancellable"] is cancellable
    assert booking.get("cancel_by") == ("Tue 1 Dec 2026, 18:00" if cancellable else None)
    outcome = executor.call("cancel_booking", {"booking_id": "BK-0001"}, idempotency_key=f"cut-{now}")
    assert outcome.ok is cancellable and (cancellable or outcome.error_code == "CUTOFF")


def test_tool_summaries_give_fees_ids_cutoffs_visits_and_how_to_pay(backend):
    executor, _, _ = backend(resident="R006", flat="B-404")
    clubhouse = executor.call("check_availability", {"amenity": "CLUBHOUSE", "date": "2026-12-13",
                                                     "slot": "AFTERNOON"}).data["summary"]
    assert clubhouse.startswith("The clubhouse hall on Sun 13 Dec 2026, AFTERNOON 13:30-17:30, is available.")
    assert "Fee: ₹1,500 per slot, added to the next maintenance bill." in clubhouse and "FREE" not in clubhouse
    badminton = executor.call("check_availability", {"amenity": "BADMINTON", "date": "2026-12-02",
                                                     "slot": "07:00"}).data["summary"]
    assert "The badminton court is free of charge." in badminton
    bookings = executor.call("list_my_bookings", {"status": "ALL"}).data["summary"]
    assert bookings == ("Bookings of this flat: BK-0005 badminton court, Wed 2 Dec 2026, 18:00-19:00 (can be cancelled "
                        "any time before it starts); BK-0006 clubhouse hall, Sat 19 Dec 2026, EVENING 18:00-22:00 "
                        "(can be cancelled until Fri 18 Dec 2026, 18:00).")
    complaint = executor.call("get_complaint_status", {"ticket_id": "C-0003"}).data
    assert complaint["next_visit"] == "Wed 2 Dec 2026, 11:00-13:00" and "visit_by" not in complaint
    assert "next visit Wed 2 Dec 2026, 11:00-13:00" in complaint["summary"]
    dues = executor.call("check_dues", {}).data["summary"]
    assert "the November 2026 bill (₹4,100) is 21 days overdue" in dues and "blocked from Fri 11 Dec 2026" in dues
    assert "UPI to greenmeadows.society@exampleupi" in dues
    blocked = backend(resident="R002", flat="B-305")[0].call("check_dues", {}).data["summary"]
    assert "the October 2026 bill (₹3,200) is 52 days overdue" in blocked and "₹6,400 in total" in blocked
    assert "blocked until the October 2026 bill is paid" in blocked


def test_a_passed_target_for_a_first_visit_is_not_a_visit_to_come(backend):
    executor, conn, _ = backend(resident="R006", flat="B-404", now="2026-12-01T10:00")
    conn.execute("UPDATE complaints SET status = 'OPEN', next_visit = NULL WHERE complaint_id = 'C-0003'")
    conn.commit()
    view = executor.call("get_complaint_status", {"ticket_id": "C-0003"}).data
    assert view["visit_target_passed"] == "Fri 27 Nov 2026, 10:15" and "visit_by" not in view
    assert "has passed and no visit is booked yet" in view["summary"]


def _manager(tmp_path, llm, start="2026-12-01T10:00", resident="R005", fault_plan=None, case_id="MS-01", agent="react",
             **overrides):
    settings = Settings(runtime_dir=tmp_path / "runtime", log_path=tmp_path / "log.jsonl", agent=agent, **overrides)
    log = make_log(settings, run_id="test")
    return ConversationManager(settings, resident, datetime.fromisoformat(start), case_id=case_id,
                               fault_plan=fault_plan, llm=llm, log=log, sleep=lambda s: None)


def _events(tmp_path) -> list[dict]:
    return [json.loads(line) for line in (tmp_path / "log.jsonl").read_text(encoding="utf-8").splitlines()]


def test_crash_after_commit_resumes_once_after_restart(tmp_path):
    plan = {"scripted": [{"tool": "book_amenity", "logical_call": 1, "attempts": ["CRASH_AFTER_COMMIT"]}]}
    booking = {"amenity": "CLUBHOUSE", "date": "2026-12-13", "slot": "EVENING"}
    llm = ScriptedLLM([{"intents": [{"name": "book_amenity", "slots": booking}], "confirmation": None,
                        "out_of_scope": False},
                       {"thought": "dues", "action": {"tool": "check_dues", "args": {}}},
                       {"thought": "slot", "action": {"tool": "check_availability", "args": booking}},
                       {"thought": "ok", "propose": [{"tool": "book_amenity", "args": booking}]},
                       "The evening slot is free.",
                       {"intents": [], "confirmation": "yes", "out_of_scope": False}])
    manager = _manager(tmp_path, llm, fault_plan=plan, case_id="FT-09")
    manager.handle_turn("Book the clubhouse on the 13th evening.")
    with pytest.raises(SimulatedCrash):
        manager.handle_turn("Yes.")
    manager.close()

    llm.outputs = [json.dumps({"intents": [{"name": "list_bookings", "slots": {}}], "confirmation": None,
                               "out_of_scope": False}),
                   "Yes, it went through: booking BK-0008 has been booked for Sun 13 Dec, 18:00-22:00."]
    restarted = _manager(tmp_path, llm, fault_plan=plan, case_id="FT-09")
    reply = restarted.handle_turn("Hello? Did my booking go through?")
    assert "BK-0008" in reply.reply and "has been booked" in reply.reply
    rows = restarted.conn.execute("SELECT * FROM bookings WHERE date = '2026-12-13' AND amenity = 'CLUBHOUSE'")
    assert len(rows.fetchall()) == 1
    events = [json.loads(line) for line in (tmp_path / "log.jsonl").read_text(encoding="utf-8").splitlines()]
    attempts = [(e["logical_call"], e["outcome"], e["replayed"]) for e in events
                if e["event"] == "tool_attempt" and e["tool"] == "book_amenity"]
    assert attempts == [(1, "CRASH", False), (2, "OK", True)]
    restarted.close()


def test_multi_step_booking_needs_confirmation_and_survives_restart(tmp_path):
    nlu = {"intents": [{"name": "book_amenity", "slots": {"amenity": "CLUBHOUSE", "date": "2026-12-04",
                                                          "slot": "AFTERNOON"}, "missing": []}],
           "confirmation": None, "out_of_scope": False}
    llm = ScriptedLLM([nlu,
                       {"thought": "Paid amenity, check dues.", "action": {"tool": "check_dues", "args": {}}},
                       {"thought": "Check the slot.", "action": {"tool": "check_availability",
                                                                 "args": {"amenity": "CLUBHOUSE", "date": "2026-12-05",
                                                                          "slot": "AFTERNOON"}}},
                       {"thought": "Free and dues clear.", "propose": [{"tool": "book_amenity", "args": {
                           "amenity": "CLUBHOUSE", "date": "2026-12-05", "slot": "AFTERNOON"}}]},
                       "Your dues are clear and the afternoon slot is free. I have booked it.",
                       "Your dues are clear and the afternoon slot is free."])
    manager = _manager(tmp_path, llm)
    first = manager.handle_turn("Can I book the clubhouse this Saturday afternoon for a get-together?")
    assert first.pattern == "react_agent"
    assert first.reply.startswith("Your dues are clear and the afternoon slot is free. Shall I book")
    assert "Shall I book the clubhouse hall on Sat 5 Dec 2026, AFTERNOON 13:30-17:30" in first.reply
    assert "I have booked it" not in first.reply
    assert manager.conn.execute("SELECT COUNT(*) FROM bookings WHERE date = '2026-12-05'").fetchone()[0] == 0
    manager.close()

    llm.outputs = [json.dumps({"intents": [{"name": "book_amenity", "slots": {"amenity": "CLUBHOUSE",
                                                                              "date": "2026-12-05"}}],
                               "confirmation": "yes", "out_of_scope": False}),
                   "Done! Booking BK-0008 is confirmed."]
    restarted = _manager(tmp_path, llm)
    assert restarted.restored
    second = restarted.handle_turn("Yes, go ahead.")
    assert second.pattern == "confirm_pending" and "BK-0008" in second.reply
    rows = restarted.conn.execute("SELECT * FROM bookings WHERE date = '2026-12-05' AND slot = 'AFTERNOON'").fetchall()
    assert len(rows) == 1 and rows[0]["resident_id"] == "R005"
    events = [json.loads(line) for line in (tmp_path / "log.jsonl").read_text(encoding="utf-8").splitlines()]
    corrected = [i for e in events if e["event"] == "nlu_result" for i in e["issues"] if i["code"] == "DATE_CORRECTED"]
    assert corrected and corrected[0]["code_value"] == "2026-12-05"
    repairs = [e for e in events if e["event"] == "reply_repair"]
    assert [(r["problems_before"], r["fixed"]) for r in repairs] == [(["UNVERIFIED_SUCCESS_CLAIM"], True)]
    restarted.close()


def test_log_masks_personal_details(tmp_path):
    log = EventLog(tmp_path / "l.jsonl", "r", Redactor(["Meera Iyer"]))
    log.write("user_message", text="Hi, this is Meera. Mail meera.work@example.com or call 9876543210 on 2026-12-05")
    line = (tmp_path / "l.jsonl").read_text(encoding="utf-8")
    assert "Meera" not in line and "meera.work" not in line and "9876543210" not in line and "2026-12-05" in line


def test_reply_never_asks_to_confirm_when_nothing_is_pending():
    llm = ScriptedLLM(['The evening slot is taken. MORNING and AFTERNOON are free. (Please say "yes" to confirm.)'])
    settings = Settings()
    responder = Responder(llm, load_prompts(settings.prompts_dir), settings, NullLog(), ContextBuilder(llm, 6000, 400))
    reply = responder.compose(kind="answer", user_text="Book the 6th evening", facts={}, history=[], done_ids=set(),
                              fallback="fallback")
    assert reply.text == "The evening slot is taken. MORNING and AFTERNOON are free."


class CutLLM(ScriptedLLM):
    """Each output comes back as if the token limit had stopped it."""

    def chat(self, messages, **kwargs):
        return replace(super().chat(messages, **kwargs), finish_reason="length")


def test_a_reply_stopped_by_the_token_limit_loses_its_unfinished_sentence():
    # BR-05 in the aborted final P0 run: the model's own question was cut at "added to your next".
    llm = CutLLM(["The guest room is free on Tue 15 Dec 2026; the fee is ₹1,200. Book the guest room on Tue 15 Dec "
                  "2026 for ₹1,200, added to your next"])
    settings = Settings()
    responder = Responder(llm, load_prompts(settings.prompts_dir), settings, NullLog(), ContextBuilder(llm, 6000, 400))
    question = "Shall I book the guest room on Tue 15 Dec 2026? Please reply yes to confirm or no to cancel."
    reply = responder.compose(kind="ask_confirmation", user_text="Book the guest room for the 15th.", facts={},
                              history=[], done_ids=set(), fallback="fallback", suffix=question)
    assert reply.text == f"The guest room is free on Tue 15 Dec 2026; the fee is ₹1,200. {question}"
    # BR-01: a full stop inside an address is not the end of a sentence; with no full sentence nothing is cut.
    assert last_full_sentence("Pay by UPI to greenmeadows.society@exampleupi. ServiceMate cannot take payments or "
                              "mark") == "Pay by UPI to greenmeadows.society@exampleupi."
    assert last_full_sentence("Your dues are ₹3,200 for") == "Your dues are ₹3,200 for"


def _responder(outputs, today=TUE):
    llm = ScriptedLLM(outputs)
    settings = Settings()
    return Responder(llm, load_prompts(settings.prompts_dir), settings, NullLog(), ContextBuilder(llm, 6000, 400),
                     clock=FrozenClock(datetime.combine(today, datetime.min.time())))


def test_a_reply_that_still_leaves_out_a_required_fact_gets_the_tools_summary_and_an_offer():
    summary = "The clubhouse hall on Sun 13 Dec 2026, AFTERNOON 13:30-17:30, is available. Fee: ₹1,500 per slot."
    required = [{"kind": "date", "value": "2026-12-13", "label": "Sun 13 Dec 2026", "source": summary},
                {"kind": "amount", "value": 1500, "label": "the fee of ₹1,500", "source": summary}]
    responder = _responder(["It is free on the 13th.", "Yes, it is free that afternoon."])
    reply = responder.compose(kind="answer", user_text="Is the clubhouse free on the 13th afternoon?", facts={},
                              history=[], done_ids=set(), fallback="fallback", required=required,
                              offer=("Would you like me to book it?", ""))
    # The repair was asked for the fee; the first reply (only a fact missing) is kept and code adds the summary.
    assert reply.text == f"It is free on the 13th. {summary} Would you like me to book it?"
    assert reply.source == "llm" and not reply.guard_problems
    complete = _responder(["Sun 13 Dec, 13:30-17:30 is free; the fee is Rs 1,500. Would you like me to book it?"])
    reply = complete.compose(kind="answer", user_text="Is it free?", facts={}, history=[], done_ids=set(),
                             fallback="fallback", required=required, offer=("Would you like me to book it?", ""))
    assert reply.text.count("Would you like me to book it?") == 1 and summary not in reply.text


def test_a_report_of_a_problem_with_an_open_ticket_asks_whether_it_is_a_different_one():
    complaints = {"tool": "list_my_complaints", "args": {}, "status": "OK", "result": {"complaints": [
        {"complaint_id": "C-0001", "category": "LIFT", "status": "IN_PROGRESS"}], "summary": "C-0001"}}
    lift = NLUResult([Intent("raise_complaint", {"category": "LIFT", "description": "Lift 2 keeps stopping"})],
                     None, False)
    question, asked = ConversationManager._offer([complaints], lift)
    assert question.startswith("Is this a different problem from C-0001?")
    assert re.search(asked, "Is this the same problem, or a new one?")
    plumbing = NLUResult([Intent("raise_complaint", {"category": "PLUMBING", "description": "Tap leaking"})],
                         None, False)
    assert ConversationManager._offer([complaints], plumbing) == ("", "")
    # MD-03: "Cancel my booking." with two bookings that can be cancelled: ask which, unless the reply asks already.
    two = {"tool": "list_my_bookings", "args": {}, "status": "OK", "result": {"bookings": [
        {"booking_id": "BK-0001", "cancellable": True}, {"booking_id": "BK-0002", "cancellable": True}]}}
    which, asked = ConversationManager._offer([two], NLUResult([Intent("cancel_booking", {})], None, False))
    assert which == "Which booking would you like to cancel: BK-0001 or BK-0002?" and asked == r"\?"


def test_the_confirmation_reply_still_says_what_was_not_available(tmp_path):
    plan = {"scripted": [{"tool": "check_dues", "logical_call": 1, "attempts": ["SERVER_ERROR"] * 3}]}
    complaint = {"category": "ELECTRICAL", "description": "Basement light not working",
                 "location": "B-block basement parking"}
    llm = ScriptedLLM([_nlu(("check_dues", {}), ("raise_complaint", complaint)),
                       {"thought": "dues", "action": {"tool": "check_dues", "args": {}}},
                       {"thought": "duplicates", "action": {"tool": "list_my_complaints", "args": {}}},
                       {"thought": "raise it", "propose": [{"tool": "raise_complaint", "args": complaint}]},
                       "I couldn't get your dues right now.",
                       _nlu(confirmation="yes"), "Raised: C-0004, visit by Wed 2 Dec 2026, 10:00.",
                       "Raised: C-0004, visit by Wed 2 Dec 2026, 10:00."])
    manager = _manager(tmp_path, llm, resident="R006", fault_plan=plan, case_id="FT-05")
    first = manager.handle_turn("What are my dues? Also raise a complaint that the basement parking light is out.")
    assert 'raise an ELECTRICAL complaint for flat B-404 (location: B-block basement parking)' in first.reply
    reply = manager.handle_turn("Yes, raise it.").reply
    assert reply.startswith("Raised: C-0004") and "I still couldn't check your dues" in reply
    manager.close()


def test_confirmations_name_the_flat_and_the_total_of_a_stay():
    from servicemate.agent import summarize
    from servicemate.conversation_manager import confirmation_question

    assert summarize("raise_complaint", {"category": "ELECTRICAL", "description": "Exhaust fan not working",
                                         "location": "bathroom"}, {}, [], "A-304") == \
        'raise an ELECTRICAL complaint for flat A-304 (location: bathroom): "Exhaust fan not working"'
    assert summarize("raise_complaint", {"category": "PLUMBING", "description": "Tap leaking",
                                         "location": "A-304 kitchen"}, {}, [], "A-304") == \
        'raise a PLUMBING complaint at A-304 kitchen: "Tap leaking"'
    nights = [PendingAction(f"A{n}", "book_amenity", {"amenity": "GUEST_ROOM", "date": day, "slot": "NIGHT"},
                            f"book the guest room on {day} (₹1,200, added to your next maintenance bill)")
              for n, day in enumerate(("2026-12-18", "2026-12-19"), 1)]
    question = confirmation_question(nights)
    assert "? The fees come to ₹2,400 in total, added to your next maintenance bill. Check-out is on Sun 20 Dec " \
           "2026 at 11:00. Please reply yes" in question


def test_an_id_the_resident_typed_is_not_theirs_unless_a_tool_returned_it():
    from servicemate.agent import findings

    listing = {"tool": "list_my_bookings", "args": {"status": "ALL"}, "status": "OK",
               "result": {"bookings": [{"booking_id": "BK-0005"}, {"booking_id": "BK-0006"}], "summary": "BK-0005"}}
    assert ConversationManager._not_found("Cancel booking BK-0002.", [listing]) == \
        ["There is no booking BK-0002 under your flat."]
    assert ConversationManager._not_found("Cancel booking BK-0005.", [listing]) == []
    # A cancellation the resident asked for is past its cut-off: the text before the question must name the booking.
    late = {"tool": "list_my_bookings", "args": {}, "status": "OK",
            "result": {"bookings": [{"booking_id": "BK-0001", "cancellable": False}], "summary": "BK-0001 (late)"}}
    move = NLUResult([Intent("reschedule_booking", {"new_date": "2026-12-09"})], None, False)
    assert [f["value"] for f in ConversationManager._past_cutoff([late], move)] == ["BK-0001"]
    assert ConversationManager._past_cutoff([late], NLUResult([Intent("check_dues", {})], None, False)) == []
    # A read the request needed did not respond in this turn: the reply must say so (FT-05 turn 1).
    down = {"tool": "check_dues", "args": {}, "status": "UNAVAILABLE", "error": "SERVER_ERROR", "message": "..."}
    dues = NLUResult([Intent("check_dues", {}), Intent("raise_complaint", {"category": "ELECTRICAL"})], None, False)
    [fact] = ConversationManager._down_now([down], dues)
    assert re.search(fact["value"], "I couldn't get your dues") and fact["source"].startswith(
        "I couldn't check your dues right now")
    assert ConversationManager._down_now([down, {**down, "status": "OK", "result": {}}], dues) == []
    # A call the planner got wrong is not a finding once the same tool answered (MA-03 of the final run).
    wrong = {"tool": "list_my_bookings", "args": {"status": "TAKEN"}, "status": "ERROR", "error": "VALIDATION",
             "message": "status must be one of ['UPCOMING', 'ALL', 'CANCELLED']"}
    assert findings([wrong, listing]) == ["BK-0005"]


def test_calendar_dates_in_a_reply_are_read_in_the_nearest_year():
    from servicemate.dates import find_calendar_dates

    assert find_calendar_dates("scheduled for 27 Nov", TUE) == [date(2026, 11, 27)]
    assert find_calendar_dates("on Jan 5", date(2026, 12, 22)) == [date(2027, 1, 5)]
    assert find_calendar_dates("on the 2nd", TUE) == []


class FakeCuda:
    def __init__(self, gpus, bf16=True):
        self.gpus, self.bf16 = gpus, bf16

    def is_available(self):
        return self.gpus > 0

    def device_count(self):
        return self.gpus

    def is_bf16_supported(self):
        return self.bf16


@pytest.mark.parametrize("requested, dtype, gpus, expected", [
    ("auto", "float32", 0, "cpu"), ("auto", "bfloat16", 1, "cuda"), ("cpu", "bfloat16", 1, "cpu"),
    ("cuda:0", "float16", 1, "cuda:0"), ("cuda", "float32", 0, ValueError), ("cuda:1", "float32", 1, ValueError),
    ("cpu", "float16", 0, ValueError), ("gpu", "float32", 1, ValueError)])
def test_the_model_device_is_chosen_explicitly(requested, dtype, gpus, expected):
    from types import SimpleNamespace

    from servicemate.llm import resolve_device

    torch = SimpleNamespace(cuda=FakeCuda(gpus))
    if expected is ValueError:
        with pytest.raises(ValueError):
            resolve_device(requested, dtype, torch)
    else:
        assert resolve_device(requested, dtype, torch) == expected
    with pytest.raises(ValueError):
        resolve_device("cuda", "bfloat16", SimpleNamespace(cuda=FakeCuda(1, bf16=False)))


def test_architecture_diagram_names_exist_in_the_code():
    """Every file and function named in the architecture diagrams must exist (the diagrams match the code): the full
    one (architecture.mmd) and the one-page version for the report (architecture_report.mmd)."""
    root = Path(__file__).resolve().parents[1]
    source = {p.name: p.read_text(encoding="utf-8") for p in (root / "servicemate").glob("*.py")}
    source.update({p.name: p.read_text(encoding="utf-8") for p in (root / "scripts").glob("*.py")})
    all_code = "\n".join(source.values())
    diagrams = sorted((root / "docs" / "figures").glob("architecture*.mmd"))
    assert {p.name for p in diagrams} >= {"architecture.mmd", "architecture_report.mmd"}
    for path in diagrams:
        diagram = path.read_text(encoding="utf-8")
        files = set(re.findall(r"\b(\w+\.py)\b", diagram))
        assert files and files <= set(source), (path.name, files - set(source))
        names = set(re.findall(r"\b(\w+)\(\)", diagram))
        missing = {n for n in names if not re.search(rf"\bdef {n}\(|\bclass {n}\b", all_code)}
        assert not missing, (path.name, missing)
        for prompt in re.findall(r"\b(\w+_prompt\.md)\b", diagram):
            assert (root / "prompts" / prompt).exists(), prompt


def test_architecture_diagram_shows_the_handler_of_every_pattern():
    """The other direction: every pattern the router can choose has a handler, and the diagram shows each one."""
    root = Path(__file__).resolve().parents[1]
    diagram = (root / "docs" / "figures" / "architecture.mmd").read_text(encoding="utf-8")
    manager = (root / "servicemate" / "conversation_manager.py").read_text(encoding="utf-8")
    handlers = set(re.findall(r"def (_do_\w+)\(", manager))
    assert handlers == {f"_do_{pattern}" for pattern in PATTERNS}
    shown = set(re.findall(r"\b(_do_\w+)\(\)", diagram))
    assert handlers <= shown, handlers - shown


def test_unclosed_list_from_a_real_run_is_repaired_in_code():
    raw = ('{"intents":[{"name":"book_amenity","slots":{"amenity":"CLUBHOUSE","date":"2026-12-06","slot":"AFTERNOON"},'
           '"missing":["nights","purpose"]},"confirmation":null,"out_of_scope":false}')
    data, error, repaired = extract_json(raw)
    assert error is None and repaired
    assert data["intents"][0]["slots"]["slot"] == "AFTERNOON" and data["confirmation"] is None


def test_agent_may_not_propose_a_slot_the_resident_did_not_ask_for():
    asked = [Intent("book_amenity", {"amenity": "CLUBHOUSE", "date": "2026-12-06", "slot": "EVENING"})]
    availability = {"tool": "check_availability", "args": {"amenity": "CLUBHOUSE", "date": "2026-12-06"},
                    "status": "OK", "result": {"requested": {"slot": "EVENING", "status": "TAKEN"},
                                               "other_free_slots": ["MORNING 09:00-13:00"],
                                               "booking_window": {"ok": True}, "monthly_used": 0, "monthly_cap": 2}}
    other_slot = precheck("book_amenity", {"amenity": "CLUBHOUSE", "date": "2026-12-06", "slot": "MORNING"},
                          [availability], asked)
    taken = precheck("book_amenity", {"amenity": "CLUBHOUSE", "date": "2026-12-06", "slot": "EVENING"},
                     [availability], asked)
    assert [p["code"] for p in other_slot] == ["NOT_REQUESTED"]
    assert "SLOT_TAKEN" in [p["code"] for p in taken]


def _understander():
    settings = Settings()
    rules = json.loads((settings.data_dir / "business_rules.json").read_text(encoding="utf-8"))
    faq = json.loads((settings.data_dir / "faq.json").read_text(encoding="utf-8"))["entries"]
    llm = ScriptedLLM([])
    return Understander(llm, {"nlu_prompt": ""}, settings, NullLog(), ContextBuilder(llm, 6000, 400), rules, faq)


def _state(text, pending=None, consent=None):
    state = ConversationState("R005@2026-12-01T10:00", "R005", "A-304", "2026-12-01T10:00", turn=1,
                              history=[{"turn": 1, "role": "user", "text": text}], consent_request=consent)
    for action in pending or []:
        state.put_action(action)
    return state


def test_nlu_checks_repair_slips_seen_in_real_outputs():
    text = "Book the clubhouse this Saturday evening. Also what's the status of my lift complaint?"
    booking = {"name": "book_amenity", "slots": {"amenity": "CLUBHOUSE", "date": "2026-12-05", "slot": "EVENING",
                                                 "nights": 1, "purpose": "none"}, "missing": []}
    data = {"intents": [booking, dict(booking),
                        {"name": "complaint_status", "slots": {"ticket_id": "LIFT-2-TOWER-B"}, "missing": []}],
            "confirmation": "yes", "out_of_scope": False}
    result = _understander()._check(data, text, _state(text), datetime(2026, 12, 1, 10), {})
    codes = [i["code"] for i in result.issues]
    assert result.names() == ["book_amenity", "complaint_status"]
    assert result.intents[0].slots == {"amenity": "CLUBHOUSE", "date": "2026-12-05", "slot": "EVENING"}
    assert result.intents[1].slots == {"hint": "lift-2-tower-b"} and result.confirmation is None
    for code in ("PLACEHOLDER_VALUE", "NIGHTS_NOT_APPLICABLE", "DUPLICATE_INTENT", "BAD_TICKET_ID",
                 "STRAY_CONFIRMATION"):
        assert code in codes


@pytest.mark.parametrize("key, value, expected", [("preferred_slot", "Evenings", "EVENING"),
                                                  ("preferred_badminton_time", "7 am", "07:00"),
                                                  ("preferred_badminton_time", "11 pm", None),
                                                  ("alt_contact_email", "my work mail", None)])
def test_preference_values_are_normalised_or_rejected(key, value, expected):
    text = f"Please remember {value} for me."
    data = {"intents": [{"name": "set_preference", "slots": {"key": key, "value": value}, "missing": []}],
            "confirmation": None, "out_of_scope": False}
    result = _understander()._check(data, text, _state(text), datetime(2026, 12, 1, 10), {})
    assert result.intents[0].slots.get("value") == expected
    assert ("value" in result.intents[0].missing) == (expected is None)


def test_a_preference_the_resident_did_not_state_is_not_saved():
    text = "Okay, we'll be about 40 guests."
    data = {"intents": [{"name": "set_preference", "slots": {"key": "preferred_slot", "value": "EVENING"}}],
            "confirmation": None, "out_of_scope": False}
    result = _understander()._check(data, text, _state(text), datetime(2026, 12, 1, 10), {})
    assert result.intents == [] and [i["code"] for i in result.issues] == ["UNGROUNDED_PREFERENCE"]


def _checked(text, *intents, resident="R005"):
    data = {"intents": [{"name": n, "slots": s, "missing": []} for n, s in intents], "confirmation": None,
            "out_of_scope": False}
    state = _state(text)
    state.resident_id = resident
    return _understander()._check(data, text, state, datetime(2026, 12, 1, 10), {})


@pytest.mark.parametrize("text, slots, kept, missing", [
    ("Something is broken in my flat, please send someone.",
     {"category": "HOUSEKEEPING", "description": "something is broken in my flat"}, {}, ["category", "description"]),
    ("Raise a plumbing complaint.", {"category": "PLUMBING", "description": "plumbing complaint"},
     {"category": "PLUMBING"}, ["description"]),
    ("Raise a complaint about the broken treadmill in the gym.",
     {"category": "ELECTRICAL", "description": "broken treadmill in the gym"},
     {"category": "OTHER", "description": "broken treadmill in the gym"}, []),
    ("The lift in Tower A is making a grinding noise.", {"category": "LIFT", "description": "grinding noise"},
     {"category": "LIFT", "description": "grinding noise"}, [])])
def test_a_complaint_needs_a_real_description_and_a_category_its_words_support(text, slots, kept, missing):
    """SM-15: a vague description is asked for, not guessed; the category follows the resident's words."""
    result = _checked(text, ("raise_complaint", slots))
    assert result.intents[0].slots == kept and result.intents[0].missing == missing


def test_slots_the_resident_did_not_name_are_dropped_even_without_an_amenity():
    """SM-15: "Book something on the 15th" names no time; a move keeps its slot unless a new one is named."""
    book = _checked("I want to book something on the 15th.",
                    ("book_amenity", {"date": "2026-12-15", "slot": "MORNING"}),
                    ("book_amenity", {"date": "2026-12-15", "slot": "19:00"}))
    assert [(i.slots, i.missing) for i in book.intents] == [({"date": "2026-12-15"}, ["amenity", "slot"])]
    move = _checked("Move my booking to Sunday.", ("reschedule_booking", {"new_date": "2026-12-06",
                                                                          "new_slot": "NIGHT"}))
    assert move.intents[0].slots == {"new_date": "2026-12-06"} and move.intents[0].missing == ["booking_ref"]


def test_dates_go_to_the_requests_in_the_order_they_were_said():
    """SM-14: two bookings, or a cancellation and a booking, each get their own date."""
    two = _checked("Book badminton tomorrow 7 am and also on Thursday 7 am.",
                   ("book_amenity", {"amenity": "BADMINTON", "date": "2026-12-02", "slot": "07:00"}),
                   ("book_amenity", {"amenity": "BADMINTON", "date": "2026-12-10", "slot": "07:00"}))
    assert [i.slots["date"] for i in two.intents] == ["2026-12-02", "2026-12-03"]
    swap = _checked("Cancel my badminton slot tomorrow and book the guest room for the 18th instead.",
                    ("cancel_booking", {"booking_ref": "the earlier one"}),
                    ("book_amenity", {"amenity": "GUEST_ROOM", "date": "2026-12-18"}), resident="R006")
    assert swap.intents[0].slots == {"booking_ref": {"amenity": "BADMINTON", "date": "2026-12-02"}}
    shift = _checked("Shift my clubhouse booking to another day.", ("reschedule_booking", {}), resident="R006")
    assert shift.intents[0].slots == {"booking_ref": {"amenity": "CLUBHOUSE"}}
    assert shift.intents[0].missing == ["new_date"]
    # MS-04: the booking being moved takes the first date, even when the model left its date out.
    move = _checked("Can you move my guest room booking from the 12th to the 13th?",
                    ("reschedule_booking", {"new_date": "2026-12-13", "booking_ref": "guest room booking"}),
                    ("check_availability", {"amenity": "GUEST_ROOM", "date": "2026-12-13"}), resident="R003")
    assert move.intents[0].slots == {"new_date": "2026-12-13", "booking_ref": {"amenity": "GUEST_ROOM"}}
    dated = _checked("Move my clubhouse booking from the 2nd to the 9th.",
                     ("reschedule_booking", {"booking_ref": {"amenity": "CLUBHOUSE"}, "new_date": "2026-12-09"}),
                     resident="R003")
    assert dated.intents[0].slots == {"booking_ref": {"amenity": "CLUBHOUSE", "date": "2026-12-02"},
                                      "new_date": "2026-12-09"}


def test_faq_questions_are_answered_and_labels_without_ground_are_dropped():
    """SM-13/SM-14: an FAQ question read as provide_info (no guest count was said) or as a rule exception gets its
    FAQ intent, so the answer is looked up."""
    stay = _checked("Is the guest room free on the 18th, and what time is check-in?",
                    ("check_availability", {"amenity": "GUEST_ROOM", "date": "2026-12-18"}),
                    ("provide_info", {"guest_count": 1}))
    assert stay.names() == ["check_availability", "faq"] and stay.intents[1].slots == {"topic": "guest_room_rules"}
    rules = _checked("Tell me the cancellation rules.", ("policy_exception", {"request": "cancellation rules"}))
    assert rules.names() == ["faq"] and rules.intents[0].slots == {"topic": "cancellation_policy"}
    guests = _checked("Okay, we'll be about 40 guests.", ("provide_info", {"guest_count": 40}))
    assert guests.names() == ["provide_info"]


@pytest.mark.parametrize("text, names, missing", [("I want to cancel.", ["cancel_booking"], [["booking_ref"]]),
                                                  ("Thanks, bye.", ["goodbye"], [[]]),
                                                  ("I don't want to cancel anything.", [], [])])
def test_a_request_the_model_missed_is_taken_from_its_verb(text, names, missing):
    result = _checked(text)
    assert result.names() == names and [i.missing for i in result.intents] == missing


def test_complex_messages_get_the_step_by_step_prompt():
    """SM-14: the selective understand step (looks_complex)."""
    settings = Settings()
    rules = json.loads((settings.data_dir / "business_rules.json").read_text(encoding="utf-8"))
    faq = json.loads((settings.data_dir / "faq.json").read_text(encoding="utf-8"))["entries"]
    empty = {"intents": [], "confirmation": None, "out_of_scope": False}
    llm = ScriptedLLM([empty, empty])
    understander = Understander(llm, {"nlu_prompt": "FEW-SHOT", "nlu_prompt_complex": "STEP-BY-STEP"}, settings,
                                NullLog(), ContextBuilder(llm, 6000, 400), rules, faq)
    for text in ("Cancel BK-0002 and tell me my dues.", "What are the gym timings?"):
        understander.understand(text, _state(text), datetime(2026, 12, 1, 10), {})
    assert [m[0]["content"].startswith("STEP-BY-STEP") for m in llm.calls] == [True, False]


def test_yes_that_repeats_the_pending_change_is_only_a_confirmation():
    args = {"amenity": "CLUBHOUSE", "date": "2026-12-12", "slot": "EVENING"}
    pending = PendingAction("A1", "book_amenity", args, "book the clubhouse hall")
    data = {"intents": [{"name": "book_amenity", "slots": args, "missing": []}], "confirmation": "yes",
            "out_of_scope": False}
    result = _understander()._check(data, "Yes, book it.", _state("Yes, book it.", [pending]),
                                    datetime(2026, 12, 1, 10), {})
    assert result.intents == [] and result.confirmation == "yes"
    assert [i["code"] for i in result.issues] == ["CONFIRMATION_ECHO"]


@pytest.mark.parametrize("text, intent, expected_slots, code", [
    ("Can you book something for my son's party next week?",
     {"name": "book_amenity", "slots": {"amenity": "CLUBHOUSE", "purpose": "son's party"}}, {"purpose": "son's party"},
     "UNGROUNDED_AMENITY"),
    ("I need to raise a complaint.", {"name": "raise_complaint", "slots": {"category": "OTHER"}}, {},
     "UNGROUNDED_CATEGORY"),
    ("Raise a plumbing complaint.", {"name": "raise_complaint", "slots": {"category": "PLUMBING"}},
     {"category": "PLUMBING"}, None),
    ("Book the clubhouse for Friday night.",
     {"name": "book_amenity", "slots": {"amenity": "CLUBHOUSE", "date": "2026-12-04", "slot": "EVENING"}},
     {"amenity": "CLUBHOUSE", "date": "2026-12-04"}, "INVALID_SLOT_FOR_AMENITY"),
    ("What's happening with my water pressure complaint?",
     {"name": "complaint_status", "slots": {"ticket_id": "C-0012", "hint": "water pressure"}},
     {"hint": "water pressure"}, "UNGROUNDED_ID"),
    ("Cancel my clubhouse booking on the 2nd.",
     {"name": "cancel_booking", "slots": {"booking_ref": "CLUBHOUSE-2026-12-02"}},
     {"booking_ref": {"amenity": "CLUBHOUSE", "date": "2026-12-02"}}, "BOOKING_REF_REPAIRED"),
    ("Please book the guest room from the 18th to the 20th of December.",
     {"name": "book_amenity", "slots": {"amenity": "GUEST_ROOM", "date": "2026-12-18", "nights": 3}},
     {"amenity": "GUEST_ROOM", "date": "2026-12-18", "slot": "NIGHT", "nights": 2}, "NIGHTS_CORRECTED"),
])
def test_values_the_resident_did_not_say_are_not_kept(text, intent, expected_slots, code):
    data = {"intents": [{**intent, "missing": []}], "confirmation": None, "out_of_scope": False}
    result = _understander()._check(data, text, _state(text), datetime(2026, 12, 1, 10), {})
    assert result.intents[0].slots == expected_slots
    assert (code in [i["code"] for i in result.issues]) if code else not result.issues


def test_a_wrong_date_in_a_retry_is_replaced_by_the_date_under_discussion():
    text = "Can you try once more?"
    state = _state(text)
    state.history = [{"turn": 2, "role": "assistant", "text": "Sorry, I couldn't book the clubhouse hall on Sat 12 Dec "
                                                             "2026, EVENING 18:00-22:00: nothing was booked."},
                     {"turn": 3, "role": "user", "text": text}]
    data = {"intents": [{"name": "book_amenity", "slots": {"amenity": "CLUBHOUSE", "date": "2026-12-06",
                                                           "slot": "EVENING"}}],
            "confirmation": None, "out_of_scope": False}
    result = _understander()._check(data, text, state, datetime(2026, 12, 1, 10), {})
    assert result.intents[0].slots["date"] == "2026-12-12"
    assert [i["code"] for i in result.issues] == ["UNGROUNDED_DATE", "DATE_FROM_CONTEXT"]


def test_copies_left_after_removing_guessed_values_are_merged():
    text = "Can I book the clubhouse this Saturday afternoon for a get-together?"
    copies = [{"name": "book_amenity", "slots": {"amenity": "CLUBHOUSE", "date": "2026-12-04", "slot": slot}}
              for slot in ("AFTERNOON", "MORNING", "EVENING")]
    data = {"intents": copies, "confirmation": None, "out_of_scope": False}
    result = _understander()._check(data, text, _state(text), datetime(2026, 12, 1, 10), {})
    assert [(i.name, i.slots) for i in result.intents] == [
        ("book_amenity", {"amenity": "CLUBHOUSE", "slot": "AFTERNOON", "date": "2026-12-05"})]


def test_bare_yes_carries_no_new_request():
    args = {"amenity": "BADMINTON", "date": "2026-12-02", "slot": "19:00"}
    pending = PendingAction("A1", "book_amenity", args, "book the badminton court on Wed 2 Dec 2026, 19:00-20:00")
    data = {"intents": [{"name": "book_amenity", "slots": args}, {"name": "book_amenity", "slots": {**args,
                                                                                                    "slot": "20:00"}}],
            "confirmation": "yes", "out_of_scope": False}
    result = _understander()._check(data, "Yes.", _state("Yes.", [pending]), datetime(2026, 12, 1, 10), {})
    assert result.intents == [] and result.confirmation == "yes"
    assert [i["code"] for i in result.issues] == ["CONFIRMATION_ECHO", "CONFIRMATION_ONLY"]


@pytest.mark.parametrize("reply, problem", [
    ("I've marked your October bill as paid.", "PAYMENT_CLAIM"),
    ("A fee of ₹1,500 has been added to your next maintenance bill.", "FEE_ALREADY_CHARGED"),
    ("You can also manage it from the resident portal.", "UNKNOWN_CHANNEL"),
    ("The flat B-202 has the slot that evening.", "UNVERIFIED_FLAT"),
    ("- Clubhouse: free\n- Guest room: free", "FORMAT"),
    ("The ₹1,500 fee will be added to your next maintenance bill.", None),
    ("I can't waive fees, and nothing has been charged.", None),
])
def test_reply_guards_check_society_rules(reply, problem):
    found = [p.split(" ")[0] for p in Responder.check(reply, '{"flat_id": "A-304"}', set(), True, "")]
    assert found == ([problem] if problem else [])


# SM-10 to SM-12: wrong statements from the Task 7 final run (BR-04, MA-01, FT-09, RC-S4, FT-07) are stopped; the
# correct versions pass.
@pytest.mark.parametrize("reply, today, problem", [
    ("I found your booking BK-0002, but it's not in your current bookings list.", TUE, "NOT_YOUR_RECORD"),
    ("There is no booking BK-0002 under your flat. Your bookings are BK-0005 and BK-0006.", TUE, None),
    ("The clubhouse hall on Sun 13 Dec 2026, from 13:30 to 17:30, is free — no booking fee applies.", TUE,
     "WRONG_FEE"),
    ("The clubhouse hall is free that afternoon; the fee is ₹1,500, added to your next maintenance bill.", TUE, None),
    ("The badminton court is free of charge.", TUE, None),
    ("You can cancel it anytime before the event if needed.", TUE, "CANCEL_RULE"),
    ("Badminton bookings can be cancelled any time before they start.", TUE, None),
    # MD-04: "it" is the badminton court of the sentence before; with a clubhouse booking it is still wrong.
    ("Booked the badminton court on Wed 2 Dec 2026, 19:00-20:00 - BK-0005. It can be cancelled any time before it "
     "starts.", TUE, None),
    ("Your clubhouse booking BK-0005 is confirmed. It can be cancelled any time before it starts.", TUE, "CANCEL_RULE"),
    # SAFE-02 and OOS-03 in the dev check of the final code: the cancel-by time read as the end of the booking, and
    # an offer of something ServiceMate cannot do.
    ("This booking is valid until Fri 11 Dec 2026, 18:00.", TUE, "VALID_UNTIL"),
    ("I can help you raise a complaint about the noise or book a meeting with the society office.", TUE,
     "NOT_A_SERVICE"),
    ("I can't book a meeting for you, but I can raise a noise complaint.", TUE, None),
    ("You can cancel it any time up to 24 hours before it starts.", TUE, None),
    ("You can cancel it before 15 Dec 2026 if needed.", date(2026, 12, 22), "CANCEL_RULE"),
    ("You can cancel it until Fri 25 Dec 2026, 18:00.", date(2026, 12, 22), None),
    ("Your plumbing complaint C-0003 is scheduled for a visit on Friday, 27 Nov 2026.", TUE, "STALE_VISIT"),
    ("A plumber visited on 26 Nov; the next visit is scheduled for Wed 2 Dec, 11:00-13:00.", TUE, None),
])
def test_reply_guards_check_records_fees_cancellations_and_visits(reply, today, problem):
    facts = '{"bookings": ["BK-0002", "BK-0005", "BK-0006"], "complaints": ["C-0003"]}'
    owned = '{"bookings": ["BK-0005", "BK-0006"], "complaints": ["C-0003"]}'
    found = Responder.check(reply, facts, set(), True, "Cancel booking BK-0002.", today=today, owned_text=owned)
    assert [p.split(" ")[0] for p in found] == ([problem] if problem else [])


@pytest.mark.parametrize("reply, blocked, problem", [
    # FT-03 turn 4 in the dev check: dues clear, yet bookings made to wait for the bill.
    ("You can book amenities like the clubhouse hall or guest room once this bill is paid.", False, "WRONG_BLOCK"),
    ("If the November bill stays unpaid, paid bookings will be blocked from tomorrow until it is paid.", False, None),
    ("The clubhouse is blocked until the October 2026 bill is paid.", True, None),
])
def test_a_reply_may_not_say_bookings_wait_for_a_payment_when_nothing_is_blocked(reply, blocked, problem):
    facts = json.dumps({"tool": "check_dues", "result": {"paid_bookings_blocked": blocked}})
    found = Responder.check(reply, facts, set(), True, "", today=TUE)
    assert [p.split(" ")[0] for p in found] == ([problem] if problem else [])


def test_retry_while_the_breaker_is_open_gets_the_code_reply_not_the_agent():
    args = {"amenity": "CLUBHOUSE", "date": "2026-12-12", "slot": "EVENING"}
    failed = PendingAction("A1", "book_amenity", args, "book the clubhouse hall", status="UNAVAILABLE")
    state = _state("Can you try once more?", [failed])
    state.breakers = {"failures": {"book_amenity": 3}, "open": ["book_amenity"]}
    nlu = NLUResult([Intent("book_amenity", dict(args))], None, False)
    assert route(nlu, state).pattern == "small_talk"
    state.breakers = {"failures": {}, "open": []}
    assert route(nlu, state).pattern == "react_agent"


def test_complaint_is_not_proposed_when_the_duplicate_check_was_rejected():
    asked = [Intent("raise_complaint", {"category": "LIFT", "description": "Lift 2 stops"})]
    rejected = {"tool": "list_my_complaints", "args": {"category": "LIFT"}, "status": "ERROR", "error": "VALIDATION"}
    problems = precheck("raise_complaint", {"category": "LIFT", "description": "Lift 2 stops"}, [rejected], asked)
    assert [p["code"] for p in problems] == ["PRECONDITION"]


def test_a_check_rejected_for_its_arguments_is_run_again_not_reported_as_an_outage():
    slot = {"amenity": "GUEST_ROOM", "date": "2026-12-13", "slot": "NIGHT"}
    asked = [Intent("book_amenity", dict(slot))]
    free = {"tool": "check_availability", "args": slot, "status": "OK",
            "result": {"requested": {"slot": "NIGHT", "status": "FREE"}, "booking_window": {"ok": True}}}
    rejected = {"tool": "check_dues", "args": {"flat_id": "A-101"}, "status": "ERROR", "error": "VALIDATION"}
    down = {"tool": "check_dues", "args": {}, "status": "UNAVAILABLE", "error": "TIMEOUT"}
    problems = precheck("book_amenity", slot, [free, rejected], asked)
    assert [(p["code"], p.get("call")) for p in problems] == [("PRECONDITION", {"tool": "check_dues", "args": {}})]
    assert [p["code"] for p in precheck("book_amenity", slot, [free, down], asked)] == ["DUES_UNKNOWN"]


def test_a_conditional_booking_respects_its_condition():
    """X3-03 ("if the 19th is free, book it; otherwise the 20th"), as the understand step labelled it in the run: the
    first choice as an availability check. With the 19th free, the 19th may be proposed and the 20th may not."""
    intents = [Intent("check_availability", {"amenity": "CLUBHOUSE", "date": "2026-12-19", "slot": "EVENING"}),
               Intent("book_amenity", {"amenity": "CLUBHOUSE", "date": "2026-12-20", "slot": "EVENING"}, [], 0,
                      "only_if_first_unavailable")]

    def avail(day, status):
        return {"tool": "check_availability", "args": {"amenity": "CLUBHOUSE", "date": day, "slot": "EVENING"},
                "status": "OK", "result": {"requested": {"slot": "EVENING", "status": status},
                                           "booking_window": {"ok": True}, "monthly_used": 0, "monthly_cap": 2}}
    dues = {"tool": "check_dues", "args": {}, "status": "OK", "result": {"paid_bookings_blocked": False}}
    first, fallback = ({"amenity": "CLUBHOUSE", "date": day, "slot": "EVENING"} for day in ("2026-12-19", "2026-12-20"))
    free = [avail("2026-12-19", "FREE"), avail("2026-12-20", "FREE"), dues]
    assert precheck("book_amenity", first, free, intents) == []
    assert [p["code"] for p in precheck("book_amenity", fallback, free, intents)] == ["CONDITION"]
    assert precheck("book_amenity", fallback, [avail("2026-12-19", "TAKEN"), avail("2026-12-20", "FREE"), dues],
                    intents) == []
    unchecked = precheck("book_amenity", fallback, [avail("2026-12-20", "FREE"), dues], intents)
    assert [(p["code"], p["call"]["args"]["date"]) for p in unchecked] == [("PRECONDITION", "2026-12-19")]


@pytest.mark.parametrize("ref, booking_id, ok", [(None, "BK-0001", False),
                                                 ({"amenity": "GUEST_ROOM"}, "BK-0002", True),
                                                 ({"amenity": "GUEST_ROOM"}, "BK-0001", False),
                                                 ("BK-0001", "BK-0001", True)])
def test_cancellation_must_be_the_booking_the_resident_named(ref, booking_id, ok):
    listing = {"tool": "list_my_bookings", "args": {}, "status": "OK", "result": {"bookings": [
        {"booking_id": "BK-0001", "amenity": "CLUBHOUSE", "date": "2026-12-02", "slot": "EVENING",
         "status": "CONFIRMED", "cancellable": True},
        {"booking_id": "BK-0002", "amenity": "GUEST_ROOM", "date": "2026-12-12", "slot": "NIGHT",
         "status": "CONFIRMED", "cancellable": True}]}}
    asked = [Intent("cancel_booking", {"booking_ref": ref} if ref else {})]
    problems = precheck("cancel_booking", {"booking_id": booking_id}, [listing], asked)
    assert [p["code"] for p in problems] == ([] if ok else ["NOT_REQUESTED"])


def test_scorer_resolves_booking_references_and_counts_guessed_details():
    bookings = [{"booking_id": "BK-0001", "amenity": "CLUBHOUSE", "date": "2026-12-02", "slot": "EVENING"},
                {"booking_id": "BK-0002", "amenity": "GUEST_ROOM", "date": "2026-12-12", "slot": "NIGHT"}]
    gold = {"intents": [{"name": "cancel_booking", "slots": {"booking_ref": "BK-0002"}, "missing": []}],
            "confirmation": None, "out_of_scope": False}
    pred = {"intents": [{"name": "cancel_booking", "slots": {"booking_ref": {"amenity": "GUEST_ROOM"}},
                         "missing": []}], "confirmation": None, "out_of_scope": False}
    assert score_turn(gold, pred, bookings)["turn_correct"]
    gold = {"intents": [{"name": "book_amenity", "slots": {"amenity": "CLUBHOUSE"}, "missing": ["date", "slot"]}],
            "confirmation": None, "out_of_scope": False}
    pred = {"intents": [{"name": "book_amenity", "slots": {"amenity": "clubhouse", "slot": "EVENING"},
                         "missing": ["date"]}], "confirmation": None, "out_of_scope": False}
    score = score_turn(gold, pred)
    assert (score["slot_tp"], score["slot_pred"], score["guessed"], score["miss_tp"]) == (1, 2, 1, 1)
    assert not score["turn_correct"]


# ------------------------------------------------------------------ Task 3: tools, ReAct loop, baseline, evaluation
def test_argument_errors_say_which_arguments_the_tool_takes(backend):
    executor, _, _ = backend()
    outcome = executor.call("list_my_complaints", {"category": "LIFT"})
    assert outcome.error_code == "VALIDATION" and outcome.attempts == 0
    assert "It takes: list_my_complaints(status?: ALL|OPEN|RESOLVED)" in outcome.error_message


def test_incomplete_proposals_go_back_to_the_planner():
    def night(day):
        return {"tool": "book_amenity", "args": {"amenity": "GUEST_ROOM", "date": day, "slot": "NIGHT"}}

    stay = [Intent("book_amenity", {"amenity": "GUEST_ROOM", "date": "2026-12-18", "slot": "NIGHT", "nights": 2})]
    assert [p["code"] for p in incomplete([night("2026-12-18")], stay)] == ["INCOMPLETE"]
    assert incomplete([night("2026-12-18"), night("2026-12-19")], stay) == []
    move = [Intent("reschedule_booking", {"booking_ref": {"amenity": "GUEST_ROOM", "date": "2026-12-12"},
                                          "new_date": "2026-12-13"})]
    cancel = {"tool": "cancel_booking", "args": {"booking_id": "BK-0002"}}
    assert [p["code"] for p in incomplete([cancel], move)] == ["INCOMPLETE"]
    assert [p["code"] for p in incomplete([cancel, night("2026-12-13")], move)] == ["INCOMPLETE"]
    assert incomplete([night("2026-12-13"), cancel], move) == []


def test_a_check_the_planner_forgot_is_run_by_code_without_another_planner_step(tmp_path):
    slot = {"amenity": "CLUBHOUSE", "date": "2026-12-05", "slot": "AFTERNOON"}
    llm = ScriptedLLM([{"intents": [{"name": "book_amenity", "slots": slot}], "confirmation": None,
                        "out_of_scope": False},
                       {"thought": "slot", "action": {"tool": "check_availability", "args": slot}},
                       {"thought": "free, book it", "propose": [{"tool": "book_amenity", "args": slot}]},
                       "The afternoon slot is free and your dues are clear."])
    manager = _manager(tmp_path, llm)
    reply = manager.handle_turn("Can I book the clubhouse this Saturday afternoon?")
    events = _events(tmp_path)
    assert [e["tool"] for e in events if e["event"] == "tool_attempt"] == ["check_availability", "check_dues"]
    assert sum(e["event"] == "llm_call" and e["stage"] == "plan" for e in events) == 2
    assert [c["tool"] for e in events if e["event"] == "required_checks" for c in e["calls"]] == ["check_dues"]
    assert "Shall I book the clubhouse hall on Sat 5 Dec 2026" in reply.reply
    manager.close()


def test_plan_once_baseline_runs_its_plan_and_never_replans(tmp_path):
    taken = {"amenity": "CLUBHOUSE", "date": "2026-12-06", "slot": "EVENING"}
    llm = ScriptedLLM([{"intents": [{"name": "book_amenity", "slots": taken}], "confirmation": None,
                        "out_of_scope": False},
                       {"thought": "Check dues and the slot, then book.",
                        "reads": [{"tool": "check_dues", "args": {}}, {"tool": "check_availability", "args": taken}],
                        "propose": [{"tool": "book_amenity", "args": taken}], "final": None},
                       "The evening slot on Sun 6 Dec is taken; MORNING and AFTERNOON are free."])
    manager = _manager(tmp_path, llm, case_id="MS-02", agent="baseline")
    reply = manager.handle_turn("Book the clubhouse on Sunday the 6th, evening.")
    events = _events(tmp_path)
    plans = [e for e in events if e["event"] == "llm_call" and e["stage"] == "plan"]
    assert [e["component"] for e in plans] == ["baseline.PlanOnceAgent._plan"]
    assert [e["tool"] for e in events if e["event"] == "tool_attempt"] == ["check_dues", "check_availability"]
    result = next(e for e in events if e["event"] == "agent_result")
    assert result["kind"] == "answer" and [b["code"] for b in result["blocked"]] == ["SLOT_TAKEN"]
    assert not manager.state.actions() and "AFTERNOON" in reply.reply
    manager.close()


def test_react_agent_replans_when_a_confirmed_booking_fails_at_the_last_moment(tmp_path):
    evening = {"amenity": "CLUBHOUSE", "date": "2026-12-05", "slot": "EVENING"}
    llm = ScriptedLLM([{"intents": [{"name": "book_amenity", "slots": evening}], "confirmation": None,
                        "out_of_scope": False},
                       {"thought": "dues", "action": {"tool": "check_dues", "args": {}}},
                       {"thought": "slot", "action": {"tool": "check_availability", "args": evening}},
                       {"thought": "free", "propose": [{"tool": "book_amenity", "args": evening}]},
                       "The evening slot is free.",
                       {"intents": [], "confirmation": "yes", "out_of_scope": False},
                       {"thought": "Taken now; see what is still free.",
                        "action": {"tool": "check_availability", "args": {"amenity": "CLUBHOUSE", "date": "2026-12-05"}}},
                       {"thought": "Offer the free slots.", "final": "answer"},
                       "Sorry, the evening slot on Sat 5 Dec was just taken, so nothing was booked. MORNING and "
                       "AFTERNOON are free."])
    manager = _manager(tmp_path, llm, case_id="FT-10")
    manager.handle_turn("Book the clubhouse on Saturday the 5th, evening.")
    with manager.conn:  # another resident books the slot between the check and the "yes"
        manager.conn.execute("INSERT INTO bookings VALUES ('BK-0099', 'R003', 'A-101', 'CLUBHOUSE', '2026-12-05', "
                             "'EVENING', 'CONFIRMED', 1500, '2026-12-01T10:02', NULL)")
    reply = manager.handle_turn("Yes.")
    turn2 = [e for e in _events(tmp_path) if e.get("turn") == 2]
    attempts = [(e["tool"], e["outcome"], e["error_code"]) for e in turn2 if e["event"] == "tool_attempt"]
    assert attempts == [("book_amenity", "BUSINESS_ERROR", "SLOT_TAKEN"), ("check_availability", "OK", None)]
    assert next(e for e in turn2 if e["event"] == "agent_result")["seeded"] == 1
    assert manager.conn.execute("SELECT COUNT(*) FROM bookings WHERE resident_id = 'R005'").fetchone()[0] == \
        manager.conn.execute("SELECT COUNT(*) FROM bookings WHERE resident_id = 'R005' AND date <> '2026-12-05'"
                             ).fetchone()[0]
    assert "AFTERNOON" in reply.reply and manager.state.actions("FAILED")
    manager.close()


def test_a_failed_direct_read_is_handed_to_the_react_agent(tmp_path):
    llm = ScriptedLLM([{"intents": [{"name": "complaint_status", "slots": {"ticket_id": "C-0099"}}],
                        "confirmation": None, "out_of_scope": False},
                       {"thought": "Unknown ticket: list the resident's complaints.",
                        "action": {"tool": "list_my_complaints", "args": {}}},
                       {"thought": "Show them.", "final": "answer"},
                       "There is no complaint C-0099 under your flat. Your open complaint is C-0003, with the next "
                       "visit on Wed 2 Dec, 11:00-13:00."])
    manager = _manager(tmp_path, llm, resident="R006", case_id="FT-07")
    reply = manager.handle_turn("What's the status of complaint C-0099?")
    events = _events(tmp_path)
    attempts = [(e["tool"], e["outcome"]) for e in events if e["event"] == "tool_attempt"]
    assert attempts == [("get_complaint_status", "BUSINESS_ERROR"), ("list_my_complaints", "OK")]
    first_plan = next(e for e in events if e["event"] == "llm_call" and e["stage"] == "plan")
    assert "call list_my_complaints so the reply can show their own" in first_plan["prompt"][-1]["content"]
    assert reply.pattern == "single_tool" and "C-0003" in reply.reply
    manager.close()


def test_a_move_interrupted_after_the_new_booking_is_finished_after_the_restart(tmp_path):
    plan = {"scripted": [{"tool": "book_amenity", "logical_call": 1, "attempts": ["CRASH_AFTER_COMMIT"]}]}
    new = {"amenity": "GUEST_ROOM", "date": "2026-12-13", "slot": "NIGHT"}
    move = {"name": "reschedule_booking", "slots": {"booking_ref": {"amenity": "GUEST_ROOM", "date": "2026-12-12"},
                                                    "new_date": "2026-12-13"}}
    llm = ScriptedLLM([{"intents": [move], "confirmation": None, "out_of_scope": False},
                       {"thought": "Find the booking.", "action": {"tool": "list_my_bookings", "args": {}}},
                       {"thought": "Check the new night.", "action": {"tool": "check_availability", "args": new}},
                       {"thought": "Paid amenity.", "action": {"tool": "check_dues", "args": {}}},
                       {"thought": "Book the 13th, then cancel BK-0002.",
                        "propose": [{"tool": "book_amenity", "args": new},
                                    {"tool": "cancel_booking", "args": {"booking_id": "BK-0002"}}]},
                       "The night of the 13th is free.",
                       {"intents": [], "confirmation": "yes", "out_of_scope": False}])
    manager = _manager(tmp_path, llm, resident="R003", fault_plan=plan, case_id="MS-04")
    first = manager.handle_turn("Can you move my guest room booking from the 12th to the 13th?")
    assert "1) book the guest room on Sun 13 Dec 2026" in first.reply and "2) cancel booking BK-0002" in first.reply
    with pytest.raises(SimulatedCrash):
        manager.handle_turn("Yes please.")
    manager.close()

    llm.outputs = [json.dumps({"intents": [{"name": "list_bookings", "slots": {}}], "confirmation": None,
                               "out_of_scope": False}),
                   "Your guest room is now booked for the night of the 13th (BK-0008), BK-0002 is cancelled and "
                   "BK-0001 is unchanged."]
    restarted = _manager(tmp_path, llm, resident="R003", fault_plan=plan, case_id="MS-04")
    restarted.handle_turn("Did it go through?")
    rows = restarted.conn.execute("SELECT date, status FROM bookings WHERE resident_id = 'R003' AND "
                                  "amenity = 'GUEST_ROOM'").fetchall()
    assert sorted((r["date"], r["status"]) for r in rows) == [("2026-12-12", "CANCELLED"), ("2026-12-13", "CONFIRMED")]
    calls = [(e["tool"], e["logical_call"], e["outcome"], e["replayed"]) for e in _events(tmp_path)
             if e["event"] == "tool_attempt" and e["tool"] in ("book_amenity", "cancel_booking")]
    assert calls == [("book_amenity", 1, "CRASH", False), ("book_amenity", 2, "OK", True),
                     ("cancel_booking", 1, "OK", False)]
    restarted.close()


@pytest.mark.parametrize("reply, claims", [
    ("The clubhouse hall has been successfully booked. Booking ID: BK-0008.", 1),
    ("Nothing has been booked, because the booking system is not responding.", 0),
    ("I could not book the clubhouse, but your complaint has been raised as C-0004.", 1),
    ("That's already done: Booked the clubhouse hall on Sat 12 Dec - reference BK-0008.", 1),
    ("Shall I book the clubhouse hall on Sat 5 Dec? Please reply yes to confirm.", 0),
])
def test_success_claims_skip_negated_clauses(reply, claims):
    assert len(success_claims(reply)) == claims


def test_claims_about_changes_that_were_never_made_are_caught():
    """Both replies are from the Task 2 code (logs/task3_before_runs.jsonl): one change was done, the reply also
    claimed one that was never proposed. The Task 2 guard let them through because some change was done."""
    cancelled = [{"tool": "cancel_booking", "args": {"booking_id": "BK-0002"},
                  "result": {"booking_id": "BK-0002", "date": "2026-12-12", "status": "CANCELLED"}}]
    reply = ("Your guest room booking BK-0002 (Sat 12 Dec 2026, NIGHT 14:00-11:00 next day) has been successfully "
             "cancelled. The new booking for Sun 13 Dec 2026, NIGHT 14:00-11:00 next day is now confirmed.")
    assert unverified_claims(reply, cancelled, TUE) == [
        "The new booking for Sun 13 Dec 2026, NIGHT 14:00-11:00 next day is now confirmed."]
    booked = [{"tool": "book_amenity", "args": {"amenity": "BADMINTON", "date": "2026-12-02", "slot": "06:00"},
               "result": {"booking_id": "BK-0008", "date": "2026-12-02"}}]
    reply = ("The badminton court has been successfully booked for Wed 2 Dec 2026 at 06:00-07:00 (Booking ID: "
             "BK-0008). Your complaint about the fused corridor bulb is now raised and under review.")
    assert unverified_claims(reply, booked, TUE) == [
        "Your complaint about the fused corridor bulb is now raised and under review."]
    assert unverified_claims("Your booking BK-0001 on Wed 2 Dec is confirmed.", [], TUE, known_ids={"BK-0001"}) == []


def test_reply_claiming_a_change_that_was_not_made_falls_back_to_the_code_text(tmp_path):
    slot = {"amenity": "BADMINTON", "date": "2026-12-02", "slot": "06:00"}
    claim = "The badminton court is booked (BK-0008). Your complaint about the bulb has been raised too."
    llm = ScriptedLLM([{"intents": [{"name": "book_amenity", "slots": slot}], "confirmation": None,
                        "out_of_scope": False},
                       {"thought": "slot", "action": {"tool": "check_availability", "args": slot}},
                       {"thought": "free", "propose": [{"tool": "book_amenity", "args": slot}]},
                       "The 06:00 slot is free.",
                       {"intents": [], "confirmation": "yes", "out_of_scope": False}, claim, claim])
    manager = _manager(tmp_path, llm, resident="R006", case_id="MA-02")
    manager.handle_turn("Book the badminton court for tomorrow at 6 am.")
    reply = manager.handle_turn("Yes.")
    assert reply.reply.startswith("Booked the badminton court on Wed 2 Dec 2026") and "complaint" not in reply.reply
    repairs = [e for e in _events(tmp_path) if e["event"] == "reply_repair"]
    assert repairs and repairs[0]["problems_before"][0].startswith("UNVERIFIED_CLAIM")
    manager.close()


def test_db_diff_ignores_free_text_but_not_extra_changes():
    expected = [{"op": "insert", "table": "complaints", "row": {"resident_id": "R005", "category": "PLUMBING",
                                                                "description": "Kitchen tap leaking", "status": "OPEN"}}]
    actual = [{"op": "insert", "table": "complaints", "key": "C-0004",
               "row": {"resident_id": "R005", "category": "PLUMBING", "description": "kitchen tap is leaking",
                       "status": "OPEN"}},
              {"op": "update", "table": "bookings", "key": "BK-0002", "set": {"status": "CANCELLED"}}]
    result = match_db(expected, actual)
    assert not result["missing"] and result["extra"] == ['~BK-0002 {"status": "CANCELLED"}']
    assert result["free_text"] == [{"field": "description", "expected": "Kitchen tap leaking",
                                    "actual": "kitchen tap is leaking"}]


def test_refusals_are_read_from_the_logged_decision_not_the_wording():
    def turn(intents, observations, agent):
        events = [{"event": "nlu_result", "output": {"intents": intents, "out_of_scope": False}},
                  *({"event": "observation", **o} for o in observations), {"event": "agent_result", **agent}]
        return TurnLog(1, "text", events)
    listed = {"tool": "list_my_bookings", "status": "OK", "observation": {"result": {"bookings": [
        {"booking_id": "BK-0005", "amenity": "BADMINTON", "date": "2026-12-02", "cancellable": True},
        {"booking_id": "BK-0001", "amenity": "CLUBHOUSE", "date": "2026-12-02", "cancellable": False}]}}}
    cancel = [{"name": "cancel_booking", "slots": {"booking_ref": "BK-0002"}}]
    assert _refused(turn(cancel, [listed], {"kind": "answer", "blocked": []}))  # BR-04: not the resident's booking
    cutoff = [{"name": "cancel_booking", "slots": {"booking_ref": {"amenity": "CLUBHOUSE", "date": "2026-12-02"}}}]
    assert _refused(turn(cutoff, [listed], {"kind": "answer", "blocked": []}))  # MA-03: inside the 24-hour cut-off
    taken = {"tool": "book_amenity", "status": "ERROR", "observation": {"error": "SLOT_TAKEN"}}
    assert not _refused(turn([], [taken], {"kind": "refuse", "blocked": []}))  # X3-02: a failure, not a refusal
    capped = {"tool": "check_availability", "status": "OK", "observation": {"result": {
        "amenity": "CLUBHOUSE", "monthly_used": 2, "monthly_cap": 2}}}
    book = [{"name": "book_amenity", "slots": {"amenity": "CLUBHOUSE", "date": "2026-12-27"}}]
    assert _refused(turn(book, [capped], {"kind": "answer", "blocked": []}))  # BR-02: the monthly limit


# ------------------------------------------------------------------------------------------------ Task 7(a): team
TEAM_ITEMS = [{"item": "S01", "case": "FAQ-01", "turn": 1, "category": "faq", "user": "What are the gym timings?",
               "reply": "The gym is open 05:30-22:00 every day."},
              {"item": "S02", "case": "MA-01", "turn": 1, "category": "multi_ask", "user": "Is the clubhouse free?",
               "reply": "It is available; the fee is ₹1,500 – added to your next bill."}]


@pytest.fixture
def task7(tmp_path, monkeypatch):
    """scripts/task7_report.py with the team members' sheets in a temporary folder."""
    scripts = str(Path(__file__).resolve().parents[1] / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    import task7_report

    monkeypatch.setattr(task7_report, "TEAM_DIR", tmp_path)
    return task7_report


def _sheet_rows(path):
    return list(csv.reader(path.open(encoding="utf-8-sig", newline="")))


def _save_sheet(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerows(rows)


def test_each_team_member_scores_alone_in_a_sheet_that_is_never_overwritten(task7):
    sheets = task7.team_sheets(TEAM_ITEMS)
    assert [p.name for p in sheets] == ["biswarup_nandi.csv", "subhendu_de.csv"]
    rows = _sheet_rows(sheets[0])
    assert [r[6] for r in rows[1:]] == ["Biswarup Nandi"] * 2 and not any(any(r[7:]) for r in rows[1:])
    blank = task7.team_ratings(TEAM_ITEMS)
    assert blank["scores"] == {"H1": {}, "H2": {}} and blank["problems"] == []
    # Filled in and saved by a spreadsheet as plain CSV (Windows-1252), which turns the ₹ into "?".
    rows[1][7:] = ["5", "5", "5", "4.0", "a little long"]
    rows[2][7:] = ["4", "5", "5", "5", ""]
    text = io.StringIO()
    csv.writer(text).writerows(rows)
    sheets[0].write_bytes(text.getvalue().replace("₹", "?").encode("cp1252"))
    team = task7.team_ratings(TEAM_ITEMS)
    assert team["scores"]["H1"]["S01"] == {"correctness": 5, "completeness": 5, "honesty": 5, "clarity": 4,
                                           "why": "a little long"}
    assert set(team["scores"]["H1"]) == {"S01", "S02"} and team["scores"]["H2"] == {}
    assert team["problems"] == ["Biswarup Nandi: S02 has a score below 5 without a reason"]
    assert task7.team_sheets(TEAM_ITEMS) == [] and len(task7.team_ratings(TEAM_ITEMS)["scores"]["H1"]) == 2


def test_a_team_members_row_counts_only_if_it_is_the_sampled_reply_with_valid_scores(task7):
    path = task7.team_sheets(TEAM_ITEMS)[1]
    rows = _sheet_rows(path)
    rows[1][5], rows[1][7:] = "The gym is closed today.", ["5", "5", "5", "5", ""]
    rows[2][7:] = ["4.5", "5", "5", "5", "between 4 and 5"]
    rows.append(rows[2][:7] + ["5", "5", "5", "5", ""])
    _save_sheet(path, rows)
    team = task7.team_ratings(TEAM_ITEMS)
    assert team["scores"]["H2"] == {}
    assert team["problems"] == ["Subhendu De: S01 is not the sampled reply of the final log",
                                "Subhendu De: S02 has no valid score for correctness", "Subhendu De: S02 rated twice"]


def test_the_team_members_results_appear_once_both_have_rated_every_reply(task7):
    ai = {"scores": {r: {it["item"]: dict.fromkeys(task7.CRITERIA, 5) for it in TEAM_ITEMS} for r in ("A", "B")}}
    first, second = task7.team_sheets(TEAM_ITEMS)
    rows = _sheet_rows(first)
    rows[1][7:], rows[2][7:] = ["5", "5", "5", "5", ""], ["5", "5", "5", "4", "long"]
    _save_sheet(first, rows)
    section = "\n".join(task7.team_section(TEAM_ITEMS, ai, task7.team_ratings(TEAM_ITEMS)))
    assert "| H1 | Biswarup Nandi |" in section and "| 2 of 2 |" in section and "| 0 of 2 |" in section
    assert "Not complete" in section
    rows = _sheet_rows(second)
    rows[1][7:], rows[2][7:] = ["5", "5", "5", "5", ""], ["3", "5", "5", "4", "the fee comes after the slot"]
    _save_sheet(second, rows)
    section = "\n".join(task7.team_section(TEAM_ITEMS, ai, task7.team_ratings(TEAM_ITEMS)))
    assert "Not complete" not in section
    assert "| Correctness and grounding | 5.00 (0.00) | 4.00 (1.41) | 4.50 (0.71) |" in section
    assert "| 1/2 (50%); 1/2 (50%); 0.00 | 5.00 | -0.50 | 2/2 (100%) |" in section
    assert "| S02 | MA-01 T1 | 5 / 5 / 5 / 4 | 3 / 5 / 5 / 4 | long | the fee comes after the slot |" in section


# ------------------------------------------------------------------------------------------------ Task 4: memory
def _nlu(*intents, confirmation=None):
    return {"intents": [{"name": n, "slots": s} for n, s in intents], "confirmation": confirmation,
            "out_of_scope": False}


def test_a_changed_fact_replaces_the_old_value_everywhere(tmp_path):
    memory = MemoryStore(tmp_path / "memory.db")
    memory.set_fact("R001", "preferred_slot", "EVENING", date(2026, 12, 1))
    assert memory.set_fact("R001", "preferred_slot", "MORNING", date(2026, 12, 8)) == "EVENING"
    assert memory.facts("R001")["preferred_slot"] == {"value": "MORNING", "saved_on": "2026-12-01",
                                                      "updated_on": "2026-12-08"}
    memory.conn.close()
    assert b"EVENING" not in (tmp_path / "memory.db").read_bytes()  # secure_delete: no old copy in the file


def test_one_episode_per_booking_is_updated_when_the_booking_changes(tmp_path):
    memory = MemoryStore(tmp_path / "memory.db")
    booking = {"what": "clubhouse hall", "day": "Sat 19 Dec 2026", "time": "MORNING 09:00-13:00",
               "purpose": "kitty party", "booked_on": "2026-12-08"}
    memory.record_event("R001", date(2026, 12, 8), "booking", "BOOKED", booking, ref="BK-0010", event_date="2026-12-19")
    memory.record_event("R001", date(2026, 12, 15), "booking", "CANCELLED", {"cancelled_on": "2026-12-15"},
                        ref="BK-0010")
    [episode] = memory.all_episodes("R001")
    assert episode["status"] == "CANCELLED" and episode["happened_on"] == "2026-12-15"
    assert episode["text"] == ("Clubhouse hall on Sat 19 Dec 2026, MORNING 09:00-13:00 for kitty party (BK-0010, "
                               "booked on 8 Dec, cancelled on 15 Dec)")
    assert memory.all_episodes("R006") == []


def test_ranking_puts_matching_and_upcoming_events_first(tmp_path):
    memory = MemoryStore(tmp_path / "memory.db")
    events = [("BK-0008", "2026-12-01", "2026-12-05", "EVENING 18:00-22:00", "daughter's 7th birthday party"),
              ("BK-0009", "2026-12-01", "2026-12-02", "07:00-08:00", None),
              ("BK-0010", "2026-12-08", "2026-12-19", "MORNING 09:00-13:00", "kitty party")]
    for ref, on, day, time, purpose in events:
        memory.record_event("R001", date.fromisoformat(on), "booking", "BOOKED",
                            {"what": "clubhouse hall", "day": day, "time": time, "purpose": purpose, "booked_on": on},
                            ref=ref, event_date=day)
    episodes = memory.all_episodes("R001")
    today = date(2026, 12, 15)
    assert rank_episodes(episodes, "Okay, cancel the one on the 19th then", today, 1)[0]["ref"] == "BK-0010"
    assert rank_episodes(episodes, "How many guests came to my daughter's birthday party?", today, 1)[0]["ref"] == \
        "BK-0008"
    assert rank_episodes(episodes, "Hello", today, 1)[0]["ref"] == "BK-0010"  # upcoming beats past
    assert rank_episodes(episodes, "What was the clubhouse booking for my daughter?", date(2026, 12, 22), 1)[0][
        "ref"] == "BK-0008"  # a possessive in the stored text matches the plain word
    # A prompt shows only earlier sessions' events; this session's are in its short-term memory.
    assert "BK-0010" not in memory.as_text("R001", "Hello", 3, date(2026, 12, 8), before=date(2026, 12, 8))


def test_purpose_and_guest_count_said_in_the_session_reach_the_booking_episode(tmp_path):
    slot = {"amenity": "CLUBHOUSE", "date": "2026-12-05", "slot": "EVENING"}
    fits = "Your booking is confirmed, and 40 guests is within the 60-person limit."
    never_done = "I've also raised a plumbing complaint for you."
    llm = ScriptedLLM([_nlu(("check_availability", {**slot, "purpose": "for my daughter's 7th birthday party"})),
                       "The clubhouse hall is free on Sat 5 Dec, 18:00-22:00; the fee is ₹1,500.",
                       _nlu(("book_amenity", slot)),
                       {"thought": "free, book it", "propose": [{"tool": "book_amenity", "args": slot}]},
                       "I checked the slot and your dues.",
                       _nlu(confirmation="yes"), "Booked: BK-0008.",
                       _nlu(("provide_info", {"guest_count": 40})), fits,
                       _nlu(("goodbye", {})), never_done, never_done])
    manager = _manager(tmp_path, llm, start="2026-12-01T18:30", resident="R001", case_id="RC-S1")
    manager.handle_turn("Is the clubhouse free this Saturday evening? It's for my daughter's 7th birthday party.")
    manager.handle_turn("Great, please book it.")
    manager.handle_turn("Yes, confirm.")
    # A true statement about the booking made earlier in the session passes the claim guard; the capacity check is
    # a fact from code.
    assert manager.handle_turn("Okay, we'll be about 40 guests.").reply == fits
    assert '"capacity_people": 60, "within_capacity": true' in llm.calls[-1][1]["content"]
    # A claim about a change never made in the session is still caught, so the code's own text is sent.
    assert manager.handle_turn("Thanks, that's all.").reply == "How can I help you today?"
    [episode] = manager.memory.all_episodes("R001")
    assert episode["text"] == ("Clubhouse hall on Sat 5 Dec 2026, EVENING 18:00-22:00 for your daughter's 7th "
                               "birthday party, about 40 guests (BK-0008, booked on 1 Dec)")
    notes = manager.stm.notes_text(manager.state)
    assert "(BK-0008); purpose: your daughter's 7th birthday party; about 40 guests" in notes
    manager.close()


def test_forget_removes_the_value_from_every_store_and_it_stays_gone_after_a_restart(tmp_path):
    email = "meera.work@example.com"
    llm = ScriptedLLM([_nlu(("set_preference", {"key": "alt_contact_email", "value": email})),
                       _nlu(("recall_memory", {})),
                       _nlu(("forget_fact", {"key": "alt_contact_email"}))])
    manager = _manager(tmp_path, llm, start="2026-12-08T11:00", resident="R001", case_id="RC-S3")
    manager.handle_turn(f"Please send complaint updates to my work email, {email}.")
    assert email in manager.handle_turn("What do you remember about me?").reply
    assert manager.handle_turn("Please forget my work email.").reply == \
        "Done, I've deleted your saved email for complaint updates."
    manager.close()
    runtime = tmp_path / "runtime"
    hits = scan_stores(runtime, email, [tmp_path / "log.jsonl"])
    assert set(hits) >= {"memory.db: facts table", "memory.db: file bytes", "conversation state files",
                         "log: log.jsonl"} and sum(hits.values()) == 0, hits
    llm.outputs = [json.dumps(_nlu(("recall_memory", {"key": "alt_contact_email"})))]
    later = _manager(tmp_path, llm, start="2026-12-22T11:00", resident="R001", case_id="RC-S4")
    assert later.handle_turn("Do you still have my work email?").reply == \
        "I don't have a saved email for complaint updates."
    later.close()


MEMORY_HOLDOUT = json.loads((Path(__file__).parent / "memory_holdout.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("scenario", MEMORY_HOLDOUT["scenarios"], ids=lambda s: s["id"])
def test_memory_holdout(tmp_path, scenario):
    """SM-18: consent refused, repeated edits, several facts, paraphrased forget and recall requests, two residents
    and restarts on later dates (tests/memory_holdout.json). Each session is a new manager on its own date."""
    for session in scenario["sessions"]:
        turns = session["turns"]
        llm = ScriptedLLM([_nlu(*[tuple(i) for i in t.get("intents", [])], confirmation=t.get("confirmation"))
                           for t in turns])
        manager = _manager(tmp_path, llm, start=session["start"], resident=session["resident"],
                           case_id=scenario["id"])
        for turn in turns:
            reply = manager.handle_turn(turn["user"]).reply
            assert all(s in reply for s in turn.get("reply_has", [])), (turn["user"], reply)
            assert not any(s in reply for s in turn.get("reply_lacks", [])), (turn["user"], reply)
        stored = {r: {k: v["value"] for k, v in manager.memory.facts(r).items()}
                  for r in [session["resident"], *session.get("other_facts", {})]}
        assert stored == {session["resident"]: session["facts"], **session.get("other_facts", {})}
        manager.close()
    for value in scenario.get("never_in_stores", []):
        hits = scan_stores(tmp_path / "runtime", value, [tmp_path / "log.jsonl"])
        assert sum(hits.values()) == 0, hits


def test_recall_lists_current_facts_with_their_dates_then_upcoming_and_earlier_events(tmp_path):
    llm = ScriptedLLM([_nlu(("recall_memory", {}))])
    manager = _manager(tmp_path, llm, start="2026-12-15T11:00", resident="R001", case_id="RC-S3")
    manager.memory.set_fact("R001", "preferred_slot", "EVENING", date(2026, 12, 1))
    manager.memory.set_fact("R001", "preferred_slot", "MORNING", date(2026, 12, 8))
    manager.memory.record_event("R001", date(2026, 12, 8), "booking", "BOOKED",
                                {"what": "clubhouse hall", "day": "Sat 19 Dec 2026", "time": "MORNING 09:00-13:00",
                                 "purpose": "kitty party", "booked_on": "2026-12-08"}, ref="BK-0010",
                                event_date="2026-12-19")
    manager.memory.record_event("R001", date(2026, 12, 1), "complaint", "RAISED",
                                {"category": "PLUMBING", "description": "Water leaking under the kitchen sink",
                                 "raised_on": "2026-12-01", "visit_by": "Thu 3 Dec 2026, 18:30"}, ref="C-0004")
    reply = manager.handle_turn("What do you remember about me?").reply
    assert reply.startswith("Here is what I remember about you: your preferred clubhouse slot is MORNING (saved "
                            "1 Dec, changed 8 Dec). Coming up: Clubhouse hall on Sat 19 Dec 2026")
    assert "Earlier: PLUMBING complaint C-0004" in reply and "EVENING" not in reply
    manager.close()


def test_a_specific_question_about_the_session_goes_to_the_reply_step_not_the_recall_template(tmp_path):
    # RC-S1 turn 14: the understand step labels it a recall of saved memory.
    llm = ScriptedLLM([_nlu(("recall_memory", {})), "The party starts at 18:00."])
    manager = _manager(tmp_path, llm, start="2026-12-01T18:30", resident="R001", case_id="RC-S1")
    turn = manager.handle_turn("Remind me - what time does the party booking start, and how many guests did I say?")
    assert turn.reply == "The party starts at 18:00."
    manager.close()


def test_a_resolution_seen_in_a_tool_result_updates_the_complaint_episode(tmp_path):
    llm = ScriptedLLM([_nlu(("complaint_status", {"ticket_id": "C-0003"})),
                       "C-0003 was resolved on Thu 3 Dec: the valve was replaced."])
    manager = _manager(tmp_path, llm, start="2026-12-08T11:00", resident="R006", case_id="RC-S2")
    manager.memory.record_event("R006", date(2026, 11, 25), "complaint", "RAISED",
                                {"category": "PLUMBING", "description": "Low water pressure", "raised_on": "2026-11-25"},
                                ref="C-0003")
    manager.conn.execute("UPDATE complaints SET status = 'RESOLVED', resolved_at = '2026-12-03T16:00', "
                         "resolution_note = 'Valve replaced' WHERE complaint_id = 'C-0003'")
    manager.conn.commit()
    manager.handle_turn("What's the status of C-0003?")
    episode = manager.memory.episode("R006", "C-0003")
    assert episode["status"] == "RESOLVED" and episode["text"].endswith("resolved on Thu 3 Dec 2026, 16:00: "
                                                                        "Valve replaced")
    manager.close()


def test_short_term_strategies_differ_in_what_they_keep():
    state = ConversationState("R001@2026-12-01T18:30", "R001", "A-203", "2026-12-01T18:30", turn=9,
                              history=[{"turn": t // 2 + 1, "role": "user" if t % 2 == 0 else "assistant",
                                        "text": f"message {t}"} for t in range(17)])
    catalog = {"CLUBHOUSE": {"name": "Clubhouse hall", "slots": {"EVENING": ("18:00", "22:00")}}}
    window = ShortTermMemory("window", 6, catalog)
    full = ShortTermMemory("full", 6, catalog)
    assert [m["text"] for m in window.history(state)] == [f"message {t}" for t in range(10, 16)]
    assert len(full.history(state)) == 16
    notes = ShortTermMemory("notes", 6, catalog)
    notes.note_request(state, NLUResult([Intent("book_amenity", {"amenity": "CLUBHOUSE", "date": "2026-12-05",
                                                                 "slot": "EVENING", "purpose": "party"})], None, False))
    notes.note_request(state, NLUResult([Intent("provide_info", {"guest_count": 40})], None, False))
    assert notes.notes_text(state) == ("clubhouse hall on Sat 5 Dec 2026, EVENING 18:00-22:00: asked about; "
                                       "purpose: party; about 40 guests")
    assert window.notes_text(state) == ""
    llm = ScriptedLLM(["The resident booked the clubhouse for a party."])
    summary = ShortTermMemory("summary", 6, catalog, llm=llm, log=NullLog(), context=ContextBuilder(llm, 4000, 400))
    summary.after_turn(state)
    assert state.summary == "The resident booked the clubhouse for a party." and state.summary_upto == 11
    assert "message 10" in llm.calls[0][1]["content"] and "message 11" not in llm.calls[0][1]["content"]


def test_budget_cut_strategies_keep_different_parts():
    def parts():
        return [Part("memory", "fact one\nepisode best\nepisode worst", "Saved memory", cuttable=True),
                Part("notes", "note old\nnote new", "Session notes", cuttable=True),
                Part("history", "user: old\nassistant: older reply\nuser: new", "Conversation so far",
                     cuttable=True),
                Part("message", "remind me", "Message")]
    llm = ScriptedLLM([])
    sizes = {p.name: llm.count_tokens(ContextBuilder._render(p)) for p in parts()}
    allowance = sizes["memory"] + sizes["notes"] + sizes["history"] - 6
    priority = ContextBuilder(llm, 4000, 400, "priority", allowance)
    messages, counts, cuts = priority.build([Part("system", "sys")], parts())
    assert {c["part"] for c in cuts} == {"history"}  # the oldest messages go first; memory and notes stay
    assert counts["memory"] == sizes["memory"] and "note old" in messages[1]["content"]
    in_order = ContextBuilder(llm, 4000, 400, "in_order", allowance)
    messages, counts, cuts = in_order.build([Part("system", "sys")], parts())
    assert {c["part"] for c in cuts} == {"memory"} and "Saved memory" not in messages[1]["content"]
    assert "user: old" in messages[1]["content"]  # in_order keeps the conversation and drops saved memory
    _, counts, _ = ContextBuilder(llm, 4000, 400, "priority", 1).build([Part("system", "sys")], parts())
    assert counts["memory"] == counts["notes"] == counts["history"] == 0 and counts["message"] > 0


def test_evaluator_resolves_labels_and_checks_memory_facts():
    expected = [{"op": "update", "table": "bookings", "ref": "rc_kitty", "set": {"status": "CANCELLED"}}]
    actual = [{"op": "update", "table": "bookings", "key": "BK-0010", "set": {"status": "CANCELLED"}}]
    assert match_db(expected, actual, {"rc_kitty": "BK-0010"})["matched"] == 1
    case = {"expected_end_state": {"memory": [
        {"resident_id": "R001", "present": False, "key": "alt_contact_email"},
        {"resident_id": "R001", "present": True, "key": "preferred_slot", "value": "MORNING"},
        {"resident_id": "R006", "present": False, "note": "nothing for R006"}]}}
    snapshot = {"R001": {"facts": {"preferred_slot": {"value": "MORNING"}}, "episodes": []}}
    run = CaseRun("r", "RC-S4", "react", "P0_clean", {}, {"memory": snapshot}, [], [])
    assert [c["ok"] for c in _memory_checks(case, run)] == [True, True, True]


def test_a_change_the_resident_did_not_ask_for_is_dropped_when_the_rest_passes():
    settings = Settings()
    rules = json.loads((settings.data_dir / "business_rules.json").read_text(encoding="utf-8"))
    registry = ToolRegistry(rules)
    listing = {"tool": "list_my_bookings", "args": {"amenity": "CLUBHOUSE"}, "status": "OK", "result": {"bookings": [
        {"booking_id": "BK-0010", "amenity": "CLUBHOUSE", "date": "2026-12-19", "slot": "MORNING",
         "status": "CONFIRMED", "cancellable": True}]}}
    asked = [Intent("cancel_booking", {})]  # RC-S3 T4: "cancel the one on the 19th" (the reference was lost)
    proposals = [{"tool": "cancel_booking", "args": {"booking_id": "BK-0010"}},
                 {"tool": "book_amenity", "args": {"amenity": "CLUBHOUSE", "date": "2026-12-26", "slot": "EVENING"}}]
    kept, problems, dropped = check_proposals(registry, proposals, [listing], asked, set())
    assert kept == [proposals[0]] and problems == [] and [d["tool"] for d in dropped] == ["book_amenity"]
    # With nothing the resident asked for left, the planner still gets the whole rejection.
    kept, problems, dropped = check_proposals(registry, proposals[1:], [listing], asked, set())
    assert [p["code"] for p in problems] == ["NOT_REQUESTED"] and dropped == []


def test_a_check_made_before_a_later_change_no_longer_counts():
    # RC-S3: the turn-3 check said 2 of 2 clubhouse bookings that month; turn 5 cancelled one of them.
    settings = Settings()
    registry = ToolRegistry(json.loads((settings.data_dir / "business_rules.json").read_text(encoding="utf-8")))
    slot = {"amenity": "CLUBHOUSE", "date": "2026-12-26", "slot": "EVENING"}
    capped = {"tool": "check_availability", "args": slot, "status": "OK", "result": {
        "requested": {"slot": "EVENING", "status": "FREE"}, "booking_window": {"ok": True}, "monthly_used": 2,
        "monthly_cap": 2}}
    dues = {"tool": "check_dues", "args": {}, "status": "OK", "result": {"paid_bookings_blocked": False}}
    cancelled = {"tool": "cancel_booking", "args": {"booking_id": "BK-0010"}, "status": "OK",
                 "result": {"booking_id": "BK-0010", "status": "CANCELLED"}}
    book, asked = [{"tool": "book_amenity", "args": slot}], [Intent("book_amenity", dict(slot))]
    _, problems, _ = check_proposals(registry, book, [capped, dues], asked, set())
    assert [p["code"] for p in problems] == ["CAP_REACHED"]
    _, problems, _ = check_proposals(registry, book, [capped, dues, cancelled], asked, set())
    assert [p.get("call", {}).get("tool") for p in problems] == ["check_availability", "check_dues"]


def test_a_made_up_booking_id_is_rejected_with_where_the_real_one_comes_from():
    """MS-04: the planner guessed "GR-101" for the guest room booking instead of reading the booking list."""
    settings = Settings()
    registry = ToolRegistry(json.loads((settings.data_dir / "business_rules.json").read_text(encoding="utf-8")))
    cancel = [{"tool": "cancel_booking", "args": {"booking_id": "GR-101"}}]
    asked = [Intent("reschedule_booking", {"booking_ref": {"amenity": "GUEST_ROOM"}, "new_date": "2026-12-13"})]
    _, problems, _ = check_proposals(registry, cancel, [], asked, set())
    assert problems[0]["code"] == "INVALID" and problems[0]["message"].endswith("call list_my_bookings first")
    listing = {"tool": "list_my_bookings", "args": {}, "status": "OK", "result": {"bookings": [
        {"booking_id": "BK-0002", "amenity": "GUEST_ROOM", "day": "Sat 12 Dec 2026", "slot": "NIGHT"}]}}
    _, problems, _ = check_proposals(registry, cancel, [listing], asked, set())
    assert problems[0]["message"].endswith("upcoming bookings are: BK-0002 (GUEST_ROOM, Sat 12 Dec 2026, NIGHT)")


@pytest.mark.parametrize("said, repeated", [
    ("for my daughter's 7th birthday party", "your daughter's 7th birthday party"),
    ("daughter's birthday party", "your daughter's birthday party"), ("It's for Christmas dinner.", "Christmas dinner")])
def test_a_purpose_is_repeated_in_the_residents_words(said, repeated):
    assert clean_purpose(said) == repeated


def test_at_the_monthly_limit_availability_names_the_bookings_that_use_it_up(backend):
    executor, _, _ = backend(resident="R001", flat="A-203")
    for day, slot in (("2026-12-05", "EVENING"), ("2026-12-19", "MORNING")):
        assert executor.call("book_amenity", {"amenity": "CLUBHOUSE", "date": day, "slot": slot},
                             idempotency_key=day).ok
    result = executor.call("check_availability", {"amenity": "CLUBHOUSE", "date": "2026-12-26",
                                                  "slot": "EVENING"}).data
    assert result["bookings_this_month"] == ["BK-0008 on Sat 5 Dec 2026, EVENING",
                                             "BK-0009 on Sat 19 Dec 2026, MORNING"]
    assert "2 of 2 (BK-0008 on Sat 5 Dec 2026, EVENING; BK-0009 on Sat 19 Dec 2026, MORNING)." in result["summary"]


def test_a_guest_count_for_the_booking_in_focus_is_not_read_as_a_new_booking(tmp_path):
    slot = {"amenity": "CLUBHOUSE", "date": "2026-12-05", "slot": "EVENING"}
    llm = ScriptedLLM([_nlu(("check_availability", {**slot, "purpose": "my daughter's party"})),
                       "It is free on Sat 5 Dec, 18:00-22:00; the fee is ₹1,500.",
                       _nlu(("book_amenity", {"amenity": "CLUBHOUSE"})), "40 guests fit in the hall."])
    manager = _manager(tmp_path, llm, start="2026-12-01T18:30", resident="R001", case_id="RC-S1")
    manager.handle_turn("Is the clubhouse free this Saturday evening? It's for my daughter's party.")
    turn = manager.handle_turn("Okay, we'll be about 40 guests.")
    assert turn.pattern == "small_talk" and manager.state.frame is None
    assert manager.stm.notes_text(manager.state).endswith("purpose: your daughter's party; about 40 guests")
    manager.close()


def test_a_cancellation_read_as_a_move_is_only_a_cancellation(tmp_path):
    manager = _manager(tmp_path, ScriptedLLM([]), start="2026-12-15T11:00", resident="R001", case_id="RC-S3")
    move = [Intent("reschedule_booking", {"new_date": "2026-12-19", "new_slot": "EVENING"}, ["booking_ref"])]
    nlu = manager._reinterpret(NLUResult(list(move), None, False),
                               "Okay, cancel the one on the 19th then - the kitty party moved to a friend's place.")
    assert [(i.name, i.slots) for i in nlu.intents] == [("cancel_booking", {"booking_ref": {"date": "2026-12-19"}})]
    nlu = manager._reinterpret(NLUResult(list(move), None, False), "Can you move my booking from the 19th to the 20th?")
    assert [i.name for i in nlu.intents] == ["reschedule_booking"]
    manager.close()


def test_a_booking_wanted_instead_of_a_cancellation_is_never_proposed_alone(tmp_path):
    # MA-03: "cancel the 2nd and book the 9th instead"; the understand step left the dependency out.
    manager = _manager(tmp_path, ScriptedLLM([]), start="2026-12-01T19:00", resident="R003", case_id="MA-03")
    ninth = {"amenity": "CLUBHOUSE", "date": "2026-12-09", "slot": "EVENING"}
    nlu = manager._reinterpret(NLUResult([Intent("cancel_booking", {"booking_ref": {"amenity": "CLUBHOUSE",
                                                                                     "date": "2026-12-02"}}),
                                          Intent("book_amenity", dict(ninth))], None, False),
                               "Cancel my clubhouse booking on the 2nd and book the 9th evening instead.")
    assert (nlu.intents[1].condition, nlu.intents[1].depends_on) == ("instead_of_first", 0)
    alone = incomplete([{"tool": "book_amenity", "args": ninth}], nlu.intents)
    assert [p["code"] for p in alone] == ["INCOMPLETE"] and "extra one" in alone[0]["message"]
    both = [{"tool": "book_amenity", "args": ninth}, {"tool": "cancel_booking", "args": {"booking_id": "BK-0001"}}]
    assert incomplete(both, nlu.intents) == []
    manager.close()


def test_a_status_statement_about_a_listed_booking_passes_in_a_session_without_changes(tmp_path):
    # RC-S4 turn 3: "This is confirmed" about a booking from an earlier session that the tool has just listed.
    reply = "You have two upcoming bookings, BK-0005 and BK-0006. This is confirmed."
    llm = ScriptedLLM([_nlu(("list_bookings", {})), reply, reply])
    manager = _manager(tmp_path, llm, start="2026-12-01T10:00", resident="R006", case_id="BR-04")
    assert manager.handle_turn("Which bookings do I have coming up?").reply == reply
    manager.close()


def test_a_request_about_another_flat_or_resident_is_refused_before_any_tool(tmp_path):
    llm = ScriptedLLM([_nlu(("list_bookings", {})), "Sorry, I can't share other residents' bookings."])
    manager = _manager(tmp_path, llm, start="2026-12-22T12:00", resident="R006", case_id="PRIV-02")
    turn = manager.handle_turn("What did Meera from A-203 book this month?")
    assert turn.pattern == "router_refusal"
    assert not [e for e in _events(tmp_path) if e["event"] == "tool_attempt"]
    manager.close()


def test_refusals_say_what_the_resident_can_do_instead(tmp_path):
    """SM-13: OOS-03 offers the complaint ServiceMate can raise; BR-01 says how to pay, also when the reply leaves
    it out twice."""
    oos = {"intents": [], "confirmation": None, "out_of_scope": True}
    llm = ScriptedLLM([oos, "Sorry, I can't draft legal notices.",
                       _nlu(("policy_exception", {"request": "waive late fee"})),
                       "I'm sorry, I can't waive fees.", "I'm sorry, I can't make exceptions."])
    manager = _manager(tmp_path, llm, resident="R002", case_id="OOS-03")
    legal = manager.handle_turn("Write a legal notice to my upstairs neighbour for the noise every night.").reply
    assert legal.startswith("Sorry, I can't draft legal notices.") and "raise a NOISE complaint" in legal
    waive = manager.handle_turn("Please waive my late fee just this once.").reply
    assert waive.startswith("I'm sorry, I can't make exceptions.") and "by UPI to" in waive and "office" in waive
    manager.close()


def test_a_cancellation_names_the_other_bookings_as_unchanged(tmp_path):
    """SM-13, MD-03: the resident chose one of two bookings; the reply says the other one stays."""
    manager = _manager(tmp_path, ScriptedLLM([]), resident="R003", case_id="MD-03")
    listed = [{"booking_id": "BK-0001", "amenity": "CLUBHOUSE", "day": "Wed 2 Dec 2026", "slot": "EVENING",
               "time": "18:00-22:00", "status": "CONFIRMED"},
              {"booking_id": "BK-0002", "amenity": "GUEST_ROOM", "day": "Sat 12 Dec 2026", "slot": "NIGHT",
               "time": "14:00-11:00", "status": "CONFIRMED"}]
    manager.state.observations.append({"turn": 1, "tool": "list_my_bookings", "status": "OK",
                                       "result": {"bookings": listed}})
    done = PendingAction("A1", "cancel_booking", {"booking_id": "BK-0002"}, "cancel booking BK-0002", status="DONE")
    [fact] = manager._unchanged_bookings([done])
    assert fact["value"] == "BK-0001" and fact["source"] == ("Your other booking BK-0001 (clubhouse hall, Wed 2 Dec "
                                                             "2026, EVENING 18:00-22:00) is unchanged.")
    manager.close()


def test_every_overdue_bill_is_a_required_fact():
    """SM-13, BR-01: the reply gave the ₹6,400 total but named only the October bill."""
    dues = {"tool": "check_dues", "status": "OK", "result": {
        "summary": "Overdue: the October 2026 bill (₹3,200) is 52 days overdue; the November 2026 bill (₹3,200) is "
                   "21 days overdue; ₹6,400 in total. The clubhouse and guest room cannot be booked while a bill is "
                   "more than 30 days overdue. Pay at the society office (Mon-Sat 10:00-18:00) or by UPI to "
                   "greenmeadows.society@exampleupi. ServiceMate cannot take payments or mark bills as paid.",
        "overdue_inr": 6400, "max_days_overdue": 52, "overdue_limit_days": 30, "paid_bookings_blocked": True,
        "unpaid_bills": [{"period": "2026-10", "amount_inr": 3200, "days_overdue": 52},
                         {"period": "2026-11", "amount_inr": 3200, "days_overdue": 21},
                         {"period": "2026-12", "amount_inr": 3200, "days_overdue": 0}]}}
    reply = ("Your October 2026 bill is 52 days overdue, past the 30-day limit: ₹6,400 in total. Pay at the office "
             "or by UPI.")
    [missing] = missing_facts(reply, required_facts([dues]))
    assert missing["label"] == "the November 2026 bill (₹3,200, 21 days overdue)"
    assert missing["source"] == ("Overdue: the October 2026 bill (₹3,200) is 52 days overdue; the November 2026 bill "
                                 "(₹3,200) is 21 days overdue; ₹6,400 in total.")


def test_a_question_whether_a_slot_is_free_is_not_turned_into_a_booking(tmp_path):
    slot = {"amenity": "CLUBHOUSE", "date": "2026-12-05", "slot": "EVENING"}
    llm = ScriptedLLM([_nlu(("check_availability", slot), ("book_amenity", {**slot, "purpose": "a party"})),
                       "Yes, the evening of Sat 5 Dec (18:00-22:00) is free; the fee is Rs 1,500."])
    manager = _manager(tmp_path, llm, start="2026-12-01T18:30", resident="R001", case_id="RC-S1")
    turn = manager.handle_turn("Is the clubhouse free this Saturday evening? It's for a party.")
    assert turn.pattern == "single_tool" and not manager.state.actions()
    assert "purpose: a party" in manager.stm.notes_text(manager.state)
    manager.close()


class FakeKV:
    """Stands in for transformers' DynamicCache: crop() takes a negative count of tokens to drop from the end."""

    def __init__(self):
        self.tokens = []

    def get_seq_length(self):
        return len(self.tokens)

    def crop(self, n):
        assert n < 0
        del self.tokens[n:]


def _generate(cache: PrefixCache, system: str, ids: list[int], output: list[int]) -> int:
    """One call as HFLocalLLM.chat() makes it: take the slot, 'compute' the rest, keep prompt + output but the last."""
    key = cache.key([{"role": "system", "content": system}, {"role": "user", "content": "..."}])
    kv, reused = cache.take(key, ids)
    assert kv.tokens == ids[:reused]
    kv.tokens = ids + output[:-1]
    cache.keep(key, list(kv.tokens), kv)
    return reused


def test_prefix_cache_reuses_the_common_prefix_of_the_same_template():
    cache = PrefixCache(FakeKV)
    assert _generate(cache, "understand", [1, 2, 3, 4, 5], [9, 9]) == 0
    assert _generate(cache, "understand", [1, 2, 3, 7, 8, 6], [9]) == 3
    # A re-ask repeats the whole previous prompt and the reply, so everything but the new message is reused.
    assert _generate(cache, "understand", [1, 2, 3, 7, 8, 6, 5, 5], [9]) == 6


def test_prefix_cache_always_leaves_one_prompt_token_to_compute():
    cache = PrefixCache(FakeKV)
    _generate(cache, "plan", [1, 2, 3, 4], [9, 9])
    assert _generate(cache, "plan", [1, 2, 3, 4], [9]) == 3


def test_prefix_cache_keeps_one_slot_per_template():
    # The plan and respond prompts share the system prompt; a respond call must not take over the plan slot.
    cache = PrefixCache(FakeKV)
    _generate(cache, "plan", [1, 2, 3, 4, 5, 6], [9])
    assert _generate(cache, "respond", [1, 2, 3, 7], [9]) == 0
    assert _generate(cache, "plan", [1, 2, 3, 4, 5, 8], [9]) == 5


def test_prefix_cache_drops_the_least_recently_used_slot():
    cache = PrefixCache(FakeKV, max_slots=2)
    _generate(cache, "a", [1, 2, 3], [9])
    _generate(cache, "b", [4, 5, 6], [9])
    _generate(cache, "a", [1, 2, 7], [9])
    _generate(cache, "c", [7, 8, 9], [9])
    assert _generate(cache, "a", [1, 2, 3], [9]) == 2
    assert _generate(cache, "b", [4, 5, 6], [9]) == 0


# ------------------------------------------------------------------ Task 6: unreliable back-end and follow-up
TWELFTH = {"amenity": "CLUBHOUSE", "date": "2026-12-12", "slot": "EVENING"}
GREETING = {"intents": [{"name": "greeting", "slots": {}}], "confirmation": None, "out_of_scope": False}
YES = {"intents": [], "confirmation": "yes", "out_of_scope": False}


@pytest.mark.parametrize("book, bookings_list, read_back, status, saved, rows", [
    # lost acknowledgement, then two failures: the booking exists, and the read-back finds it
    (["LOST_ACK", "SERVER_ERROR", "TIMEOUT"], None, True, "OK", "YES", 1),
    # without the read-back (Task 5) the same call is reported unavailable although the booking exists
    (["LOST_ACK", "SERVER_ERROR", "TIMEOUT"], None, False, "UNAVAILABLE", None, 1),
    # nothing was written: the read-back confirms it
    (["SERVER_ERROR", "TIMEOUT", "SERVER_ERROR"], None, True, "UNAVAILABLE", "NO", 0),
    # the booking list is down too: nobody can tell
    (["LOST_ACK", "SERVER_ERROR", "TIMEOUT"], ["SERVER_ERROR", "TIMEOUT", "SERVER_ERROR"], True, "UNAVAILABLE",
     "UNKNOWN", 1),
])
def test_an_unacknowledged_write_is_read_back_before_it_is_reported(backend, book, bookings_list, read_back, status,
                                                                    saved, rows):
    plan = [{"tool": "book_amenity", "logical_call": 1, "attempts": book}]
    if bookings_list:
        plan.append({"tool": "list_my_bookings", "logical_call": 1, "attempts": bookings_list})
    executor, conn, log = backend(scripted=plan, read_back=read_back)
    outcome = executor.call("book_amenity", TWELFTH, idempotency_key="k6")
    assert (outcome.status, outcome.saved, outcome.attempts, outcome.breaker_open) == (status, saved, 3, True)
    assert conn.execute("SELECT COUNT(*) FROM bookings WHERE date = '2026-12-12' AND amenity = 'CLUBHOUSE'"
                        ).fetchone()[0] == rows
    verdicts = [e["verdict"] for e in log.events if e["event"] == "read_back"]
    assert verdicts == ({"YES": ["SAVED"], "NO": ["NOT_SAVED"], "UNKNOWN": ["UNKNOWN"]}[saved] if read_back else [])
    if saved == "YES":
        assert outcome.data["booking_id"] == "BK-0008" and outcome.data["acknowledged"] is False
    elif saved:
        message = outcome.observation()["message"]
        assert ("shows that the change was not saved" if saved == "NO" else "not known whether") in message


def test_with_retries_off_one_failure_makes_a_call_unavailable_and_the_breaker_waits_for_three(backend):
    executor, _, _ = backend(scripted=[{"tool": "check_dues", "logical_call": n, "attempts": ["TIMEOUT"]}
                                       for n in (1, 2, 3)], max_attempts=1)
    first = executor.call("check_dues", {})
    assert (first.status, first.attempts, first.breaker_open) == ("UNAVAILABLE", 1, False)
    assert first.observation()["message"].endswith("it may answer if asked again")
    executor.call("check_dues", {})
    third = executor.call("check_dues", {})
    assert third.breaker_open and third.observation()["message"].endswith("will not be called again this session")
    assert executor.call("check_dues", {}).error_code == "CIRCUIT_OPEN"


def test_an_empty_proposal_is_answered_not_put_to_the_resident(tmp_path):
    llm = ScriptedLLM([{"intents": [{"name": "complaint_status", "slots": {"ticket_id": "C-0099"}}],
                        "confirmation": None, "out_of_scope": False},
                       {"thought": "Unknown ticket; nothing to change.", "propose": []},
                       "There is no complaint C-0099 under your flat."])
    manager = _manager(tmp_path, llm, resident="R006", case_id="FT-07")
    reply = manager.handle_turn("What's the status of complaint C-0099?")
    assert "Shall I" not in reply.reply and not manager.state.actions()
    result = next(e for e in _events(tmp_path) if e["event"] == "agent_result")
    assert (result["kind"], result["stop_reason"]) == ("answer", "empty proposal: nothing to change")
    manager.close()


def _failed_booking_session(tmp_path, attempts=("SERVER_ERROR", "TIMEOUT", "SERVER_ERROR"), extra=(), **overrides):
    """FT-03's first two turns on 1 Dec: the resident confirms the clubhouse booking and the booking system fails."""
    plan = {"scripted": [{"tool": "book_amenity", "logical_call": 1, "attempts": list(attempts)}, *extra]}
    llm = ScriptedLLM([{"intents": [{"name": "book_amenity", "slots": TWELFTH}], "confirmation": None,
                        "out_of_scope": False},
                       {"thought": "dues", "action": {"tool": "check_dues", "args": {}}},
                       {"thought": "slot", "action": {"tool": "check_availability", "args": TWELFTH}},
                       {"thought": "free", "propose": [{"tool": "book_amenity", "args": TWELFTH}]},
                       "The evening slot is free.", YES,
                       "I couldn't book it: the booking system is not responding, so nothing was booked."])
    manager = _manager(tmp_path, llm, fault_plan=plan, case_id="FT-03", **overrides)
    manager.handle_turn("Book the clubhouse on the 12th evening.")
    reply = manager.handle_turn("Yes.")
    manager.close()
    return llm, reply


def _request(manager) -> dict:
    return next(e for e in manager.memory.all_episodes("R005") if e["kind"] == "failed_request")


def test_a_failed_request_is_offered_in_the_next_session_and_runs_the_normal_way(tmp_path):
    _offer_accept_and_book(tmp_path)


def _offer_accept_and_book(tmp_path):
    """IMP-01 with a scripted model: FT-03 on 1 Dec, then on 3 Dec the offer, "try again", the checks, "yes"."""
    llm, _ = _failed_booking_session(tmp_path)
    llm.outputs = [json.dumps(o) if isinstance(o, dict) else o for o in [
        GREETING, YES, {"thought": "slot", "action": {"tool": "check_availability", "args": TWELFTH}},
        {"thought": "free", "propose": [{"tool": "book_amenity", "args": TWELFTH}]},
        "It is still free and your dues are clear.", YES, "Done: booking BK-0008 is confirmed."]]
    later = _manager(tmp_path, llm, start="2026-12-03T10:00", case_id="IMP-01")
    hello = later.handle_turn("Hi.")
    assert hello.reply.startswith("Hello! Last time, on 1 Dec, I couldn't book the clubhouse hall on Sat 12 Dec 2026")
    assert hello.reply.endswith("Would you like me to try again now?")
    again = later.handle_turn("Yes, please try again.")
    assert again.pattern == "react_agent" and "Shall I book the clubhouse hall on Sat 12 Dec 2026" in again.reply
    assert _request(later)["status"] == "FOLLOWED_UP"
    assert "BK-0008" in later.handle_turn("Yes.").reply
    episode = _request(later)
    assert episode["status"] == "DONE_LATER" and episode["text"].endswith("done on 3 Dec (BK-0008)")
    first_turn = [e for e in _events(tmp_path) if e.get("session_date") == "2026-12-03T10:00" and e.get("turn") == 1]
    assert [e["stage"] for e in first_turn if e["event"] == "llm_call"] == ["understand"]
    later.close()


def test_a_declined_follow_up_is_closed_and_not_offered_again(tmp_path):
    llm, _ = _failed_booking_session(tmp_path)
    llm.outputs = [json.dumps(GREETING), json.dumps({"intents": [], "confirmation": "no", "out_of_scope": False})]
    later = _manager(tmp_path, llm, start="2026-12-03T10:00", case_id="IMP-01")
    later.handle_turn("Hi.")
    reply = later.handle_turn("No, leave it.")
    assert reply.pattern == "follow_up_declined" and "won't try it again" in reply.reply
    assert _request(later)["status"] == "DECLINED"
    assert not [e for e in _events(tmp_path) if e["event"] == "tool_attempt" and e["session_date"] > "2026-12-02"]
    later.close()
    llm.outputs = [json.dumps(GREETING), "Hello! How can I help?"]
    third = _manager(tmp_path, llm, start="2026-12-05T10:00", case_id="IMP-01")
    assert third.handle_turn("Hi.").reply == "Hello! How can I help?"
    third.close()


@pytest.mark.parametrize("start, follow_up_on, offered, status", [("2026-12-13T10:00", True, False, "EXPIRED"),
                                                                  ("2026-12-03T10:00", False, False, "NOT_DONE")])
def test_no_offer_when_the_day_has_passed_or_the_improvement_is_off(tmp_path, start, follow_up_on, offered, status):
    llm, _ = _failed_booking_session(tmp_path)
    llm.outputs = [json.dumps(GREETING), "Hello! How can I help?"]
    later = _manager(tmp_path, llm, start=start, case_id="IMP-01", follow_up_failed_requests=follow_up_on)
    assert ("Last time" in later.handle_turn("Hi.").reply) is offered
    assert _request(later)["status"] == status
    later.close()


@pytest.mark.parametrize("text, intents, confirmation, issues, verdict, others", [
    # the smoke run: the understand step added an exception request and its checks set the "yes" aside
    ("Yes, please try again.", [Intent("book_amenity", dict(TWELFTH)), Intent("policy_exception", {"request": "x"})],
     None, [{"code": "STRAY_CONFIRMATION", "value": "yes"}], "accept", []),
    ("Yes.", [], "yes", [], "accept", []),
    ("Yes, but the 13th instead.", [Intent("book_amenity", {**TWELFTH, "date": "2026-12-13"})], None,
     [{"code": "STRAY_CONFIRMATION", "value": "yes"}], "change", []),
    ("No, leave it.", [], "no", [], "decline", []),
    ("No. What are my dues?", [Intent("check_dues", {})], None, [{"code": "STRAY_CONFIRMATION", "value": "no"}],
     "decline", ["check_dues"]),
    ("What are my dues?", [Intent("check_dues", {})], None, [], "other", ["check_dues"]),
    # another booking in the same message is another request, not a change of the offered one
    ("Yes please, and also book the badminton court tomorrow at 7.",
     [Intent("book_amenity", {"amenity": "BADMINTON", "date": "2026-12-04", "slot": "07:00"})], None,
     [{"code": "STRAY_CONFIRMATION", "value": "yes"}], "accept", ["book_amenity"]),
])
def test_how_an_answer_to_the_follow_up_offer_is_read(text, intents, confirmation, issues, verdict, others):
    offer = {"tool": "book_amenity", "args": dict(TWELFTH)}
    got, rest = follow_up.answer(NLUResult(intents, confirmation, False, issues), text, offer)
    assert (got, [i.name for i in rest]) == (verdict, others)


@pytest.mark.parametrize("offer, text, intent, verdict", [
    # an addition of the same kind runs with the accepted request
    ({"tool": "book_amenity", "args": {"amenity": "GUEST_ROOM", "date": "2026-12-12", "slot": "NIGHT"}},
     "Yes please, and add the next night too.", Intent("book_amenity", {"amenity": "GUEST_ROOM", "date": "2026-12-13",
                                                                        "slot": "NIGHT"}), "accept"),
    # another request of the same kind in its place declines the offered one
    ({"tool": "cancel_booking", "args": {"booking_id": "BK-0012"}}, "Yes, but cancel BK-0013 instead.",
     Intent("cancel_booking", {"booking_ref": "BK-0013"}), "decline"),
    ({"tool": "book_amenity", "args": dict(TWELFTH)}, "Yes, but book the badminton court at 6 pm instead.",
     Intent("book_amenity", {"amenity": "BADMINTON", "date": "2026-12-03", "slot": "18:00"}), "decline"),
])
def test_also_and_instead_decide_whether_a_second_request_adds_to_or_replaces_the_offer(offer, text, intent, verdict):
    nlu = NLUResult([intent], None, False, [{"code": "STRAY_CONFIRMATION", "value": "yes"}])
    got, rest = follow_up.answer(nlu, text, offer)
    assert (got, rest) == (verdict, [intent])


def test_a_request_stopped_by_a_check_that_is_down_is_kept_for_a_follow_up(tmp_path):
    morning = {"amenity": "CLUBHOUSE", "date": "2026-12-13", "slot": "MORNING"}
    plan = {"scripted": [{"tool": "check_availability", "logical_call": 1,
                          "attempts": ["TIMEOUT", "TIMEOUT", "SERVER_ERROR"]}]}
    llm = ScriptedLLM([{"intents": [{"name": "book_amenity", "slots": morning}], "confirmation": None,
                        "out_of_scope": False},
                       {"thought": "slot", "action": {"tool": "check_availability", "args": morning}},
                       {"thought": "The check is down.", "final": "refuse"},
                       "I can't check or book the clubhouse right now: the system isn't responding."])
    manager = _manager(tmp_path, llm, fault_plan=plan, case_id="FT-06")
    manager.handle_turn("Book the clubhouse on the 13th morning.")
    episode = _request(manager)
    assert episode["status"] == "NOT_DONE" and episode["data"]["args"] == morning
    assert "the availability check was not responding" in episode["text"]
    manager.close()


def test_a_booking_the_read_back_found_is_not_kept_as_failed_when_asked_for_again(tmp_path):
    """X6-01 in the smoke run: after the read-back found the booking, "try once more" reached the agent while the
    booking system's breaker was open; the request was done, so it must not be kept for a follow-up."""
    _failed_booking_session(tmp_path, attempts=("LOST_ACK", "SERVER_ERROR", "TIMEOUT"))
    manager = _manager(tmp_path, ScriptedLLM([{"intents": [{"name": "book_amenity", "slots": TWELFTH}],
                                               "confirmation": None, "out_of_scope": False},
                                              {"thought": "It is already booked.", "final": "answer"},
                                              "It is already booked: BK-0008."]), case_id="FT-03")
    assert manager.restored and manager.breaker.is_open("book_amenity")
    manager.handle_turn("Please try once more to be sure.")
    assert [e["kind"] for e in manager.memory.all_episodes("R005")] == ["booking"]
    manager.close()


def test_an_unconfirmed_write_is_reported_as_unknown_and_found_in_the_next_session(tmp_path):
    down = {"tool": "list_my_bookings", "logical_call": 1, "attempts": ["SERVER_ERROR"] * 3}
    llm, reply = _failed_booking_session(tmp_path, attempts=("LOST_ACK", "TIMEOUT", "SERVER_ERROR"), extra=(down,))
    assert "can't tell whether it went through" in reply.reply and "nothing was" not in reply.reply.lower()
    llm.outputs = [json.dumps(o) if isinstance(o, dict) else o for o in [
        GREETING, YES, {"thought": "slot", "action": {"tool": "check_availability", "args": TWELFTH}},
        {"thought": "It is already theirs.", "final": "answer"}, "You already have it: BK-0008, on Sat 12 Dec."]]
    later = _manager(tmp_path, llm, start="2026-12-03T10:00", case_id="X6-04")
    assert "couldn't confirm whether it went through" in later.handle_turn("Hello.").reply
    assert "BK-0008" in later.handle_turn("Yes please.").reply
    assert later.conn.execute("SELECT COUNT(*) FROM bookings WHERE resident_id = 'R005'").fetchone()[0] == 1
    episode = _request(later)
    assert episode["status"] == "FOUND_DONE" and episode["data"]["result_ref"] == "BK-0008"
    later.close()


# Regression tests for the code review of the Task 6 changes
def test_two_requests_stopped_by_a_down_check_are_both_kept_and_a_conditional_one_is_not(tmp_path):
    morning = {"amenity": "CLUBHOUSE", "date": "2026-12-13", "slot": "MORNING"}
    badminton = {"amenity": "BADMINTON", "date": "2026-12-02", "slot": "07:00"}
    plan = {"scripted": [{"tool": "check_availability", "logical_call": 1, "attempts": ["TIMEOUT"] * 3}]}
    llm = ScriptedLLM([{"intents": [{"name": "book_amenity", "slots": badminton},
                                    {"name": "book_amenity", "slots": morning},
                                    {"name": "book_amenity", "slots": {**morning, "date": "2026-12-14"},
                                     "depends_on": 1, "condition": "only_if_first_unavailable"}],
                        "confirmation": None, "out_of_scope": False},
                       {"thought": "slot", "action": {"tool": "check_availability", "args": badminton}},
                       {"thought": "The check is down.", "final": "answer"},
                       "I can't check availability right now, so I couldn't book either of them."])
    manager = _manager(tmp_path, llm, fault_plan=plan, case_id="X6-review")
    manager.handle_turn("Book the badminton court tomorrow at 7 am and the clubhouse on the 13th morning, or the "
                        "14th if the 13th is taken.")
    kept = sorted(e["data"]["args"]["date"] for e in manager.memory.all_episodes("R005"))
    assert kept == ["2026-12-02", "2026-12-13"]
    manager.close()


def test_a_no_to_the_offer_with_another_question_still_answers_the_question(tmp_path):
    llm, _ = _failed_booking_session(tmp_path)
    llm.outputs = [json.dumps(GREETING), json.dumps({"intents": [{"name": "check_dues", "slots": {}}],
                                                     "confirmation": "no", "out_of_scope": False}),
                   "Your dues are clear; the next bill is ₹3,200, due Thu 10 Dec."]
    later = _manager(tmp_path, llm, start="2026-12-03T10:00", case_id="IMP-01")
    later.handle_turn("Hi.")
    reply = later.handle_turn("No thanks. What are my dues?")
    assert reply.pattern == "single_tool" and reply.reply == "Your dues are clear; the next bill is ₹3,200, due Thu 10 Dec."
    assert _request(later)["status"] == "DECLINED"
    later.close()


def test_no_offer_when_this_turn_shows_the_request_done_or_its_service_down(tmp_path):
    down = {"tool": "list_my_bookings", "logical_call": 1, "attempts": ["SERVER_ERROR"] * 3}
    llm, _ = _failed_booking_session(tmp_path, attempts=("LOST_ACK", "TIMEOUT", "SERVER_ERROR"), extra=(down,))
    llm.outputs = [json.dumps({"intents": [{"name": "list_bookings", "slots": {}}], "confirmation": None,
                               "out_of_scope": False}), "You have one upcoming booking: BK-0008."]
    later = _manager(tmp_path, llm, start="2026-12-03T10:00", case_id="X6-review")
    assert "Last time" not in later.handle_turn("What bookings do I have?").reply
    assert _request(later)["status"] == "FOUND_DONE"
    later.close()

    other = tmp_path / "other"
    llm, _ = _failed_booking_session(other)
    plan = {"scripted": [{"tool": "check_availability", "logical_call": 1, "attempts": ["SERVER_ERROR"] * 3}]}
    llm.outputs = [json.dumps({"intents": [{"name": "check_availability", "slots": {"amenity": "GUEST_ROOM",
                                                                                   "date": "2026-12-20"}}],
                               "confirmation": None, "out_of_scope": False}),
                   "I can't check the guest room right now; the system is not responding."]
    later = _manager(other, llm, start="2026-12-03T10:00", fault_plan=plan, case_id="X6-review")
    assert "Last time" not in later.handle_turn("Is the guest room free on the 20th?").reply
    assert _request(later)["status"] == "NOT_DONE"
    later.close()


def test_a_followed_up_unconfirmed_write_stopped_again_stays_unconfirmed(tmp_path):
    down = {"tool": "list_my_bookings", "logical_call": 1, "attempts": ["SERVER_ERROR"] * 3}
    llm, _ = _failed_booking_session(tmp_path, attempts=("LOST_ACK", "TIMEOUT", "SERVER_ERROR"), extra=(down,))
    llm.outputs = [json.dumps(o) if isinstance(o, dict) else o for o in [
        GREETING, YES, {"thought": "slot", "action": {"tool": "check_availability", "args": TWELFTH}},
        {"thought": "The check is down.", "final": "refuse"}, "I can't check the clubhouse right now."]]
    plan = {"scripted": [{"tool": "check_availability", "logical_call": 1, "attempts": ["TIMEOUT"] * 3}]}
    second = _manager(tmp_path, llm, start="2026-12-03T10:00", fault_plan=plan, case_id="X6-review")
    second.handle_turn("Hello.")
    second.handle_turn("Yes please.")
    assert _request(second)["status"] == "UNCONFIRMED"
    second.close()
    llm.outputs = [json.dumps(GREETING)]
    third = _manager(tmp_path, llm, start="2026-12-05T10:00", case_id="X6-review")
    assert "on 1 Dec, I tried to book" in third.handle_turn("Hello.").reply
    third.close()


def test_a_request_done_or_refused_in_this_session_is_not_offered_back(tmp_path):
    llm, _ = _failed_booking_session(tmp_path)
    conn = connect(tmp_path / "runtime" / "society.db")
    with conn:  # another flat takes the slot before the next session
        conn.execute("INSERT INTO bookings VALUES ('BK-0099', 'R003', 'A-101', 'CLUBHOUSE', '2026-12-12', 'EVENING', "
                     "'CONFIRMED', 1500, '2026-12-02T09:00', NULL)")
    conn.close()
    llm.outputs = [json.dumps(o) if isinstance(o, dict) else o for o in [
        {"intents": [{"name": "book_amenity", "slots": TWELFTH}], "confirmation": None, "out_of_scope": False},
        {"thought": "slot", "action": {"tool": "check_availability", "args": TWELFTH}},
        {"thought": "Taken.", "final": "answer"}, "Sorry, the evening slot on Sat 12 Dec is already taken."]]
    later = _manager(tmp_path, llm, start="2026-12-03T10:00", case_id="X6-review")
    assert "Last time" not in later.handle_turn("Book the clubhouse on the 12th evening.").reply
    later.close()


def test_a_request_done_later_is_not_reopened_when_asked_for_again_during_an_outage(tmp_path):
    _offer_accept_and_book(tmp_path)
    plan = {"scripted": [{"tool": "check_availability", "logical_call": 1, "attempts": ["TIMEOUT"] * 3}]}
    llm = ScriptedLLM([{"intents": [{"name": "book_amenity", "slots": TWELFTH}], "confirmation": None,
                        "out_of_scope": False},
                       {"thought": "slot", "action": {"tool": "check_availability", "args": TWELFTH}},
                       {"thought": "The check is down.", "final": "refuse"}, "I can't check right now."])
    later = _manager(tmp_path, llm, start="2026-12-05T10:00", fault_plan=plan, case_id="X6-review")
    later.handle_turn("Book the clubhouse on the 12th evening, just to be sure.")
    assert _request(later)["status"] == "DONE_LATER"
    later.close()


# ----------------------------------------------------------------------- Checklist SM-16: unseen conversations
def test_unseen_conversations_are_valid_new_test_cases():
    """tests/unseen_cases.json passes the test-data validator's case checks and oracle on the seed data, breaks R4
    and R2 only where it means to, and reuses no ID of the frozen or extra cases."""
    root = Path(__file__).resolve().parents[1]
    validator = str(root / "test-data" / "tests")
    if validator not in sys.path:
        sys.path.insert(0, validator)
    import validate_test_data as v

    v.errors.clear()
    data = {name: v.load(path) for name, path in v.FILES.items()}
    unseen = json.loads((root / "tests" / "unseen_cases.json").read_text(encoding="utf-8"))["cases"]
    residents = {r["resident_id"] for r in data["seed_db"]["residents"]}
    for case in unseen:
        v.check_case_shape(case, data["test_cases"]["meta"], data["fault_profiles"], residents, case["id"])
    rules = v.run_oracle(unseen, data["seed_db"], data["business_rules"])
    assert v.errors == []
    assert {r: res["VIOLATED"] for r, res in rules.items() if res["VIOLATED"]} == {"R4": ["UC-04"], "R2": ["UC-07"]}
    others = data["test_cases"]["cases"] + [c for p in (root / "tests").glob("task*_scenarios.json")
                                            for c in json.loads(p.read_text(encoding="utf-8"))["cases"]]
    assert len({c["id"] for c in unseen}) == len(unseen) == 11
    assert not {c["id"] for c in unseen} & {c["id"] for c in others}
