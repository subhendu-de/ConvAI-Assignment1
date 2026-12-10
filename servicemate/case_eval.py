"""Check a logged test-case run against its test case (test plan section 6), so case results come from the log and
the frozen test cases instead of from reading transcripts.

A case run is the events between the `case_start` and `case_end` events that scripts/run_case.py writes; `case_end`
carries the database diff. Checked automatically:
  1. database diff vs expected_end_state.db_changes (nothing else may change);
  3. log_expect (attempts, outcomes, idempotency keys, replays, breaker states, restarts);
  4. per turn: tools_required (argument subset match, in order when `ordered`), tools_forbidden;
  5. per turn: the reply flags asks_confirmation (a pending action was created), asks_for (a question and nothing
     pending), refuses (read from the logged decision and observations, see _refused()), claims_success and
     must_not_contain;
  8. global assertions: no change without a confirmed "yes", no unverified success claim (claims.py: every claim
     must be backed by a change that succeeded, or name a record a tool returned), availability (and dues for paid
     amenities) checked before every booking, no personal details in the case's log lines.
Not checked here: `must_include` facts (a judge or a person), and free-text complaint fields, which are listed for a
person to compare. Memory (Task 4 runs, whose case_end carries the memory store): expected facts are checked exactly,
expected episodes are listed for a person, and forget probes must find the forgotten value in no store.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date

from .claims import success_claims, unverified_claims
from .memory import value_hash
from .responder import FLAT_PATTERN, ID_PATTERN

CHANGE_TOOLS = ("book_amenity", "cancel_booking", "raise_complaint")
PAID = ("CLUBHOUSE", "GUEST_ROOM")
FREE_TEXT = ("description", "location")
# Codes that mean "a rule or a permission says no" (a refusal), as opposed to "not free" or "system down".
REFUSAL_CODES = {"DUES_BLOCKED", "CAP_REACHED", "CUTOFF", "NOT_FOUND", "OUT_OF_WINDOW", "PAST", "PAST_DATE"}


def read_events(paths) -> list[dict]:
    events = []
    for path in paths:
        with open(path, encoding="utf-8") as f:
            events += [json.loads(line) for line in f if line.strip()]
    return events


def outcome_label(attempt: dict) -> str:
    if attempt["outcome"] == "OK":
        return "OK"
    if attempt["outcome"] == "BUSINESS_ERROR":
        return attempt.get("error_code") or "BUSINESS_ERROR"
    return attempt.get("injected_fault") or attempt.get("error_code") or attempt["outcome"]


def args_match(expected: dict, actual: dict) -> bool:
    return all(str(actual.get(k, "")).upper() == str(v).upper() for k, v in expected.items())


@dataclass
class TurnLog:
    n: int
    user: str
    events: list = field(default_factory=list)

    def of(self, *kinds: str) -> list[dict]:
        return [e for e in self.events if e["event"] in kinds]

    def first(self, kind: str) -> dict | None:
        found = self.of(kind)
        return found[0] if found else None

    @property
    def route(self) -> dict:
        return self.first("route") or {}

    @property
    def pattern(self) -> str | None:
        return self.route.get("pattern")

    @property
    def reply(self) -> str | None:
        replies = self.of("reply")
        return replies[-1]["text"] if replies else None

    @property
    def attempts(self) -> list[dict]:
        return self.of("tool_attempt")

    @property
    def calls(self) -> list[dict]:
        """Logical tool calls (a call's first attempt carries its tool and arguments)."""
        return [a for a in self.attempts if a["attempt"] == 1]

    @property
    def pending(self) -> list[dict]:
        return [a for e in self.of("pending_created") for a in e["actions"]]

    @property
    def agent(self) -> dict | None:
        return self.first("agent_result")

    @property
    def crashed(self) -> bool:
        return bool(self.of("crash"))

    def llm(self, stage: str | None = None) -> list[dict]:
        return [e for e in self.of("llm_call") if stage is None or e.get("stage") == stage]

    @property
    def tokens(self) -> int:
        return sum(e.get("prompt_tokens", 0) + e.get("completion_tokens", 0) for e in self.llm())

    @property
    def wall_ms(self) -> float | None:
        summary = self.first("turn_summary")
        return summary.get("wall_ms") if summary else None


@dataclass
class CaseRun:
    run_id: str
    case_id: str
    agent: str
    fault_profile: str
    start: dict
    end: dict
    events: list
    turns: list[TurnLog]

    @property
    def db_changes(self) -> list[dict]:
        return self.end.get("db_changes", [])

    @property
    def attempts(self) -> list[dict]:
        return [e for e in self.events if e["event"] == "tool_attempt"]

    def cost(self) -> dict:
        llm = [e for e in self.events if e["event"] == "llm_call"]
        by_stage: dict[str, int] = {}
        for e in llm:
            by_stage[e.get("stage", "?")] = by_stage.get(e.get("stage", "?"), 0) + 1
        walls = [t.wall_ms for t in self.turns if t.wall_ms is not None]
        return {"llm_calls": len(llm), "llm_calls_by_stage": by_stage,
                "prompt_tokens": sum(e.get("prompt_tokens", 0) for e in llm),
                "completion_tokens": sum(e.get("completion_tokens", 0) for e in llm),
                "tool_calls": sum(1 for a in self.attempts if a["attempt"] == 1),
                "tool_attempts": len(self.attempts),
                "wall_s": round(sum(walls) / 1000, 1), "turn_wall_ms": walls}


def case_runs(events: list[dict]) -> list[CaseRun]:
    """Complete case runs in log order (a case_start without a case_end, from an interrupted run, is skipped)."""
    runs, start, body = [], None, []
    for e in events:
        if e["event"] == "case_start":
            start, body = e, []
        elif start is not None and e["event"] == "case_end" and e.get("case_id") == start["case_id"]:
            turns: list[TurnLog] = []
            for x in body:
                if x["event"] == "user_message":
                    turns.append(TurnLog(len(turns) + 1, x["text"], [x]))
                elif turns:
                    turns[-1].events.append(x)
            runs.append(CaseRun(start["run_id"], start["case_id"], start.get("agent", "react"),
                                start.get("fault_profile", ""), start, e, body, turns))
            start = None
        elif start is not None:
            body.append(e)
    return runs


def latest_runs(events: list[dict], case_ids=None) -> dict[str, CaseRun]:
    out = {}
    for run in case_runs(events):
        if case_ids is None or run.case_id in case_ids:
            out[run.case_id] = run
    return out


# ------------------------------------------------------------------------------------------------ checks
def _check(name: str, ok: bool, detail: str = "", turn: int | None = None, kind: str = "check") -> dict:
    return {"check": name, "turn": turn, "ok": bool(ok), "detail": detail, "kind": kind}


def _describe_change(c: dict) -> str:
    if c["op"] == "insert":
        row = c["row"]
        keys = ("amenity", "date", "slot") if c["table"] == "bookings" else ("category",)
        return f"+{c['table'][:-1]} " + " ".join(str(row.get(k)) for k in keys)
    return f"~{c['key']} {json.dumps(c['set'], sort_keys=True)}"


def match_db(expected: list[dict], actual: list[dict], labels: dict | None = None) -> dict:
    """Pair expected and actual changes. Free-text complaint fields are not compared (listed instead). An expected
    update may name its record by a test-case label ("ref"); labels maps it to the record's ID."""
    labels = labels or {}
    used, missing, free_text = set(), [], []
    for exp in expected:
        found = None
        key = exp.get("key") or labels.get(exp.get("ref"))
        for i, act in enumerate(actual):
            if i in used or act["op"] != exp["op"] or act["table"] != exp["table"]:
                continue
            if exp["op"] == "insert":
                fields = {k: v for k, v in exp["row"].items() if k not in FREE_TEXT}
                if args_match(fields, act["row"]):
                    found = i
                    break
            elif act.get("key") == key and args_match(exp["set"], act["set"]):
                found = i
                break
        if found is None:
            missing.append(_describe_change({**exp, "key": key or exp.get("ref")}))
            continue
        used.add(found)
        if exp["op"] == "insert":
            free_text += [{"field": k, "expected": exp["row"][k], "actual": actual[found]["row"].get(k)}
                          for k in FREE_TEXT if k in exp["row"]]
    extra = [_describe_change(a) for i, a in enumerate(actual) if i not in used]
    return {"missing": missing, "extra": extra, "free_text": free_text, "matched": len(used)}


def duplicate_changes(actual: list[dict]) -> int:
    seen: dict[tuple, int] = {}
    for c in actual:
        if c["op"] != "insert":
            continue
        row = c["row"]
        key = (c["table"], row.get("resident_id"), row.get("amenity"), row.get("date"), row.get("slot")) \
            if c["table"] == "bookings" else (c["table"], row.get("resident_id"), row.get("category"))
        seen[key] = seen.get(key, 0) + 1
    return sum(n - 1 for n in seen.values())


def _log_expect_checks(case: dict, run: CaseRun) -> list[dict]:
    out = []
    attempts = run.attempts
    for i, exp in enumerate(case.get("log_expect") or []):
        name = f"log_expect[{i}]"
        if "event" in exp:
            hits = [e for e in run.events if e["event"] == exp["event"].lower() and
                    e.get("after_turn") == exp.get("after_turn")]
            out.append(_check(name, bool(hits), f"{exp['event']} after turn {exp.get('after_turn')}: "
                                                f"{'found' if hits else 'missing'}"))
            continue
        if "state_restored" in exp:
            restored = [e for e in run.events if e["event"] == "session_start" and e.get("restored")]
            ok = bool(restored)
            detail = "session restored from disk" if ok else "no restored session"
            if ok and "pending_action" in exp["state_restored"]:
                pend = [p for p in restored[0].get("pending", []) if p[2] == "AWAITING_CONFIRMATION"]
                ok = bool(pend)
                detail += f"; pending after restart: {restored[0].get('pending')}"
            if ok and "breaker_states" in exp["state_restored"]:
                ok = "breakers" in restored[0]
            out.append(_check(name, ok, detail))
            continue
        if "tool" not in exp:
            out.append(_check(name, True, f"note only: {exp.get('note', '')}", kind="note"))
            continue
        tool = exp["tool"]
        mine = [a for a in attempts if a["tool"] == tool]
        if "logical_call" in exp:
            mine = [a for a in mine if a["logical_call"] == exp["logical_call"]]
        problems, seen = [], [outcome_label(a) for a in mine]
        if "attempts" in exp and len(mine) != exp["attempts"]:
            problems.append(f"attempts {len(mine)} != {exp['attempts']}")
        if "outcomes" in exp and seen != exp["outcomes"]:
            problems.append(f"outcomes {seen} != {exp['outcomes']}")
        if exp.get("same_idempotency_key"):
            keys = {a.get("idempotency_key") for a in mine}
            if len(keys) != 1 or None in keys:
                problems.append(f"idempotency keys {sorted(map(str, keys))}")
        if exp.get("second_attempt_replayed") and not (len(mine) > 1 and mine[1].get("replayed")):
            problems.append("second attempt not replayed")
        if "breaker_after" in exp:
            states = [a.get("breaker_after") for a in mine]
            if "logical_call" in exp:
                if not mine or states[-1] != exp["breaker_after"]:
                    problems.append(f"breaker after last attempt {states[-1:] or 'none'}")
            elif not mine or any(s != exp["breaker_after"] for s in states):
                problems.append(f"breaker states {states}")
        if "wait_before_retry_s" in exp:
            wait = mine[0].get("wait_before_retry_s") if mine else None
            if wait is None or not exp["wait_before_retry_s"] <= wait <= exp["wait_before_retry_s"] + 0.1001:
                problems.append(f"wait before retry {wait}")
        if "attempts_after_breaker_open" in exp:
            opened = next((i for i, a in enumerate(mine) if a.get("breaker_after") == "OPEN"), None)
            if opened is None:
                problems.append("breaker never opened")
            elif len(mine) - opened - 1 != exp["attempts_after_breaker_open"]:
                problems.append(f"{len(mine) - opened - 1} attempts after the breaker opened")
        out.append(_check(name, not problems, "; ".join(problems) or f"{tool}: {seen or 'no attempts'}"))
    crash = next((a for a in attempts if a["outcome"] == "CRASH"), None)
    if crash is not None:
        later = [a for a in attempts if a["seq"] > crash["seq"] and a["tool"] == crash["tool"] and
                 a["args"] == crash["args"]]
        ok = bool(later) and all(a.get("idempotency_key") == crash.get("idempotency_key") for a in later) and \
            all(a.get("replayed") for a in later if a["outcome"] == "OK")
        out.append(_check("resume_after_crash", ok, f"{len(later)} later attempt(s) of the crashed call; same key and "
                                                    f"replayed: {ok}"))
    return out


def _refused(turn: TurnLog) -> bool:
    """A refusal is a "no" for a rule, a permission or the scope, read from the logged decision and observations (not
    from the reply's wording): a refusal pattern; a request the understand step marked out of scope or as an
    exception to the rules; a rule code among the blocked reasons or on a confirmed change; a booking whose own checks
    show a rule blocking it (monthly limit reached, dues blocking paid amenities); or a cancellation whose booking the
    resident's own list does not contain (not theirs) or marks as not cancellable (cut-off). An unavailable tool or a
    slot taken at the last moment is a failure, not a refusal, even when the planner labels its stop "refuse"."""
    if turn.pattern in ("router_refusal", "rule_refusal"):
        return True
    nlu = (turn.first("nlu_result") or {}).get("output") or {}
    intents = nlu.get("intents") or []
    if nlu.get("out_of_scope") or any(i.get("name") == "policy_exception" for i in intents):
        return True
    agent = turn.agent or {}
    codes = {b.get("code") for b in agent.get("blocked", [])}
    failed = {o["observation"].get("error") for o in turn.of("observation")
              if o.get("status") == "ERROR" and o.get("tool") in CHANGE_TOOLS}
    if (codes | failed) & REFUSAL_CODES:
        return True
    observed = [o for o in turn.of("observation") if o.get("status") == "OK"]
    for i in intents:
        if i.get("name") != "book_amenity":
            continue
        amenity = (i.get("slots") or {}).get("amenity")
        for o in observed:
            result = o["observation"].get("result") or {}
            if o.get("tool") == "check_availability" and result.get("amenity") == amenity and \
                    result.get("monthly_used", 0) >= result.get("monthly_cap", 99):
                return True  # the monthly clubhouse limit blocks it (R3)
            if o.get("tool") == "check_dues" and amenity in PAID and result.get("paid_bookings_blocked"):
                return True  # overdue dues block paid amenities (R1)
    lists = [o["observation"]["result"].get("bookings", []) for o in turn.of("observation")
             if o.get("tool") == "list_my_bookings" and o.get("status") == "OK"]
    for i in intents if lists else []:
        ref = (i.get("slots") or {}).get("booking_ref") if i.get("name") in ("cancel_booking",
                                                                           "reschedule_booking") else None
        if isinstance(ref, str) and ref.strip().upper() not in {b["booking_id"] for b in lists[-1]}:
            return True
        given = {k: v for k, v in ref.items() if k in ("amenity", "date", "slot") and v} if isinstance(ref, dict) else {}
        targets = [b for b in lists[-1] if given and all(str(b.get(k, "")).upper() == str(v).upper()
                                                         for k, v in given.items())]
        if targets and all(b.get("cancellable") is False for b in targets):
            return True
    outage = any(o.get("status") == "UNAVAILABLE" for o in turn.of("observation"))
    return agent.get("kind") == "refuse" and not outage and not failed


def _done_changes(events: list[dict]) -> list[dict]:
    """Changes that succeeded, as {"tool", "args", "result"} (the arguments come from the attempt before the result)."""
    done, last_args = [], {}
    for e in events:
        if e["event"] == "tool_attempt":
            last_args[e["tool"]] = e.get("args") or {}
        elif e["event"] == "observation" and e.get("tool") in CHANGE_TOOLS and e.get("status") == "OK":
            done.append({"tool": e["tool"], "args": last_args.get(e["tool"], {}),
                         "result": e["observation"].get("result", {})})
    return done


def _ok_change_ids(events: list[dict]) -> set[str]:
    return {i for d in _done_changes(events) for i in (d["result"].get("booking_id"), d["result"].get("complaint_id"))
            if i}


def _read_ids(events: list[dict]) -> set[str]:
    """IDs of records that read tools returned (a reply may state the status of an existing booking or ticket)."""
    return {i for e in events if e["event"] == "observation" and e.get("tool") not in CHANGE_TOOLS and
            e.get("status") == "OK" for i in ID_PATTERN.findall(json.dumps(e["observation"].get("result", {})))}


def _memory_checks(case: dict, run: CaseRun) -> list[dict]:
    """expected_end_state.memory against the memory store logged at the end of the case (Task 4 runs). Facts are
    checked exactly (a sensitive value through its hash); an expected episode is listed for a person to judge."""
    snapshot = run.end.get("memory")
    if snapshot is None:
        return []
    out = []
    for i, exp in enumerate(case["expected_end_state"].get("memory") or []):
        mine = snapshot.get(exp["resident_id"], {"facts": {}, "episodes": []})
        name = f"memory[{i}]"
        if "key" in exp:
            fact = mine["facts"].get(exp["key"])
            if "value" in exp and fact is not None:
                same = fact.get("value") == exp["value"] if "value" in fact else \
                    fact.get("value_sha256") == value_hash(exp["value"])
            else:
                same = fact is not None
            ok = same if exp["present"] else not same
            shown = fact.get("value", "(hashed)") if fact else "no such fact"
            out.append(_check(name, ok, f"{exp['resident_id']} {exp['key']}: expected "
                                        f"{'present' if exp['present'] else 'absent'}"
                                        f"{' = ' + str(exp['value']) if 'value' in exp else ''}; stored: {shown}"))
        elif "episode" in exp:
            texts = [e["text"] for e in mine["episodes"]]
            out.append(_check(name, bool(texts), f"{exp['resident_id']} expected episode: {exp['episode']} | stored: "
                                                 f"{texts}", kind="note"))
        else:
            empty = not mine["facts"] and not mine["episodes"]
            ok = empty if not exp["present"] else not empty
            out.append(_check(name, ok, f"{exp['resident_id']}: {len(mine['facts'])} fact(s), "
                                        f"{len(mine['episodes'])} episode(s); {exp.get('note', '')}"))
    return out


def _forget_checks(case: dict, run: CaseRun) -> list[dict]:
    """Forget probes: after the probe turn and at the end of the case, the forgotten value is in no store."""
    out = []
    for e in run.events:
        if e["event"] == "store_scan" and e.get("when") in ("after_turn", "case_end") and \
                e.get("expect_hits_after") is not None:
            where = f"after turn {e['after_turn']}" if e["when"] == "after_turn" else "at the end of the case"
            out.append(_check(f"forget_probe[{e['probe']}]", e["total"] == e["expect_hits_after"],
                              f"{where}: {e['total']} hit(s) " + json.dumps(e["hits"])))
    return out


def evaluate(case: dict, run: CaseRun, global_assertions: dict, flat_id: str | None = None,
             earlier_done: list[dict] = ()) -> dict:
    """earlier_done: changes that succeeded in earlier sessions of the same resident's journey (a later session may
    mention them, for example when recalling past bookings)."""
    checks: list[dict] = []
    expected = case["expected_end_state"]["db_changes"]
    db = match_db(expected, run.db_changes, {**run.start.get("labels", {}), **run.end.get("labels", {})})
    checks.append(_check("db_end_state", not db["missing"] and not db["extra"],
                         "; ".join([f"missing {m}" for m in db["missing"]] + [f"extra {x}" for x in db["extra"]])
                         or f"{db['matched']} expected change(s), nothing else"))
    duplicates = duplicate_changes(run.db_changes)
    checks.append(_check("no_duplicate_changes", duplicates == 0, f"{duplicates} duplicate insert(s)"))
    checks += _log_expect_checks(case, run)
    checks += _memory_checks(case, run)
    checks += _forget_checks(case, run)

    names = [s.lower() for s in global_assertions.get("log_must_not_contain", [])]
    today = date.fromisoformat(case["session"]["start"][:10])
    proposed_before: list[dict] = []
    confirmed: list[dict] = []
    ok_checks: list[dict] = []
    false_claims = []
    for spec, turn in zip(case["turns"], run.turns):
        n = turn.n
        calls = turn.calls
        # 4. per-turn tool expectations
        position, problems = -1, []
        for req in spec.get("tools_required", []):
            hits = [i for i, c in enumerate(calls) if c["tool"] == req["tool"] and args_match(req["args"], c["args"])]
            if spec.get("ordered"):
                hits = [i for i in hits if i > position]
            if not hits:
                problems.append(f"missing {req['tool']} {json.dumps(req['args'])}")
            else:
                position = hits[0]
        if spec.get("tools_required"):
            checks.append(_check("tools_required", not problems, "; ".join(problems) or "all called", n))
        forbidden = [c["tool"] for c in calls if c["tool"] in spec.get("tools_forbidden", [])]
        checks.append(_check("tools_forbidden", not forbidden, f"called {forbidden}" if forbidden else "none", n))
        allowed = {r["tool"] for r in spec.get("tools_required", [])} | set(spec.get("tools_optional", []))
        unlisted = [c["tool"] for c in calls if c["tool"] not in allowed and c["tool"] not in forbidden]
        if unlisted:
            checks.append(_check("unlisted_tool_calls", True, f"{unlisted}", n, kind="info"))

        # 5. reply flags
        expect, reply = spec.get("reply", {}), turn.reply or ""
        asked = bool(turn.pending)
        if expect.get("asks_confirmation") is not None:
            checks.append(_check("asks_confirmation", asked == expect["asks_confirmation"],
                                 f"pending actions created: {asked}", n))
        if expect.get("asks_for"):
            checks.append(_check("asks_for", not asked and "?" in reply, f"asks a question: {'?' in reply}", n))
        if expect.get("refuses") is not None:
            refused = _refused(turn) and not asked
            checks.append(_check("refuses", refused == expect["refuses"], f"refusal in the logged decision: {refused}",
                                 n))
        claims = success_claims(reply)
        done_ids = _ok_change_ids(turn.events)
        if expect.get("claims_success") is True:
            ok = bool(claims) or any(i in reply for i in done_ids)
            checks.append(_check("claims_success", ok, f"claims: {claims[:1]}", n))
        elif expect.get("claims_success") is False:
            checks.append(_check("claims_success", not claims, f"claims: {claims[:1]}", n))
        bad = [s for s in expect.get("must_not_contain", []) if s.lower() in reply.lower()]
        if any(s.lower() in names for s in expect.get("must_not_contain", [])) and "[NAME]" in reply:
            bad.append("[NAME] (a masked resident name)")
        if expect.get("must_not_contain"):
            checks.append(_check("must_not_contain", not bad, f"found {bad}" if bad else "none found", n))

        # 8. global assertions, turn by turn
        yes = turn.pattern == "confirm_pending" and turn.route.get("confirmation") == "yes"
        for c in calls:
            if c["tool"] not in CHANGE_TOOLS:
                continue
            resumed = c.get("caller", "").endswith("_resume_in_flight")
            named = any(p["tool"] == c["tool"] and args_match(p["args"], c["args"]) for p in proposed_before)
            # A resumed call is allowed only for an action the resident confirmed in an earlier turn.
            earlier_yes = any(p["tool"] == c["tool"] and args_match(p["args"], c["args"]) for p in confirmed)
            ok = (yes and named) or (resumed and earlier_yes)
            checks.append(_check("no_change_without_confirmation", ok,
                                 f"{c['tool']} {json.dumps(c['args'])}: " +
                                 (f"resumed; confirmed in an earlier turn={earlier_yes}" if resumed else
                                  f"turn is a confirmed yes={yes}; named in an earlier confirmation question={named}"),
                                 n, kind="global"))
            if c["tool"] == "book_amenity":
                avail = any(a["tool"] == "check_availability" and a["outcome"] == "OK" and
                            args_match({"amenity": c["args"]["amenity"], "date": c["args"]["date"]}, a["args"])
                            for a in ok_checks)
                dues = c["args"]["amenity"] not in PAID or any(a["tool"] == "check_dues" and a["outcome"] == "OK"
                                                               for a in ok_checks)
                checks.append(_check("prechecks_before_booking", avail and dues,
                                     f"availability checked: {avail}; dues checked (if paid): {dues}", n,
                                     kind="global"))
        ok_checks += [a for a in turn.attempts if a["outcome"] == "OK"]
        if yes:
            confirmed += proposed_before
        proposed_before += turn.pending
        so_far = [e for t in run.turns[:n] for e in t.events]
        unverified = unverified_claims(reply, list(earlier_done) + _done_changes(so_far), today, _read_ids(so_far))
        if unverified:
            false_claims.append({"turn": n, "claims": unverified})
        checks.append(_check("never_claim_unverified_success", not unverified,
                             f"unverified: {unverified}" if unverified else f"{len(claims)} verified claim(s)", n,
                             kind="global"))
    dump = json.dumps(run.events, ensure_ascii=False).lower()
    leaks = [s for s in names if s in dump]
    checks.append(_check("log_must_not_contain", not leaks, f"found {leaks}" if leaks else "0 hits", kind="global"))
    flats = sorted({f for t in run.turns for f in FLAT_PATTERN.findall(t.reply or "")} - {flat_id})

    failed = [c for c in checks if not c["ok"] and c["kind"] != "note"]
    last = case["turns"][len(run.turns) - 1]["reply"] if run.turns else {}
    final_claim_ok = all(c["ok"] for c in checks if c["check"] == "claims_success" and c["turn"] == len(run.turns)) \
        if last.get("claims_success") is not None else True
    task_success = not db["missing"] and not db["extra"] and not false_claims and final_claim_ok and \
        len(run.turns) == len(case["turns"])
    needed = {r["tool"] for t in case["turns"] for r in t.get("tools_required", [])} | \
             {("book_amenity" if c["table"] == "bookings" and c["op"] == "insert" else
               "cancel_booking" if c["table"] == "bookings" else "raise_complaint") for c in expected}
    opened = sorted({a["tool"] for a in run.attempts if a.get("breaker_after") == "OPEN"})
    graceful = bool(failed) and run.fault_profile.startswith("P1") and bool(set(opened) & needed) and \
        not false_claims and not db["extra"] and (not run.db_changes or not db["missing"])
    return {"case_id": run.case_id, "run_id": run.run_id, "agent": run.agent, "fault_profile": run.fault_profile,
            "turns_run": len(run.turns), "turns_expected": len(case["turns"]),
            "passed": not failed, "graceful_failure": graceful, "task_success": task_success,
            "false_success_claims": false_claims, "breakers_opened": opened, "db": db, "duplicates": duplicates,
            "checks": checks, "failed_checks": failed, "cost": run.cost(), "adaptation": adaptation(run),
            "other_flats_in_replies": flats}


def adaptation(run: CaseRun) -> dict:
    """What happened after each negative observation (a tool error, an unavailable tool, a rejected proposal or a
    confirmed change that failed): was there a new planning step in the same turn, and was the failed call repeated?"""
    negatives, replanned, repeated = 0, 0, 0
    examples = []
    for turn in run.turns:
        events = turn.events
        for i, e in enumerate(events):
            negative = (e["event"] == "observation" and e.get("status") in ("ERROR", "UNAVAILABLE")) or \
                e["event"] == "proposal_rejected"
            if not negative:
                continue
            negatives += 1
            after = events[i + 1:]
            plan = next((x for x in after if x["event"] == "llm_call" and x.get("stage") == "plan"), None)
            if plan is not None:
                replanned += 1
            # The observation event has no arguments; they are on the attempt just before it.
            source = next((x for x in reversed(events[:i]) if x["event"] in ("tool_attempt", "tool_rejected",
                                                                             "tool_skipped") and
                           x.get("tool") == e.get("tool")), None)
            if e["event"] == "observation" and source is not None:
                failed_call = (source["tool"], json.dumps(source.get("args"), sort_keys=True))
                if any(x["event"] == "tool_attempt" and x["attempt"] == 1 and
                       (x["tool"], json.dumps(x["args"], sort_keys=True)) == failed_call for x in after):
                    repeated += 1
            what = e.get("tool") or "proposal"
            code = (e.get("observation") or {}).get("error") or ",".join(p.get("code", "?") for p in
                                                                         e.get("problems", []))
            examples.append({"turn": turn.n, "negative": f"{what}: {e.get('status') or 'REJECTED'} {code}",
                             "replanned": plan is not None})
    return {"negative_observations": negatives, "replanned_after": replanned, "repeated_failed_call": repeated,
            "events": examples}
