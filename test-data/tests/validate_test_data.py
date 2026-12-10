"""Check the ServiceMate V14 test data before freezing it.

What it checks:
  * every case and turn has the fields the test plan relies on;
  * the plan covers what Section 6 of the assignment asks for (30+ cases; missing details,
    more than one ask, out of scope; multi-step tasks with end states; business-rule refusals;
    a returning resident over 3+ dated sessions with a changed fact, a forget request and
    past events) plus the tool-failure cases for special challenge 4;
  * residents, bookings, tools, intents, enum values and fault types exist;
  * every expected booking/complaint change is legal under rules R1-R7 at the session time,
    and every rule_check (for example "this request must break R3") really holds;
  * scripted fault plans are well-formed.

It prints coverage tables and SHA-256 checksums to record when the test set is frozen.
With --log it also scans a run log for personal details that must never be logged.

Usage:
  python tests/validate_test_data.py
  python tests/validate_test_data.py --log logs/final_run.jsonl
"""
import argparse
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = {
    "seed_db": ROOT / "data" / "seed_db.json",
    "business_rules": ROOT / "data" / "business_rules.json",
    "faq": ROOT / "data" / "faq.json",
    "fault_profiles": ROOT / "tests" / "fault_profiles.json",
    "test_cases": ROOT / "tests" / "test_cases.json",
}
CATEGORIES = ["faq", "missing_details", "multi_ask", "multi_step", "business_rule", "safety", "out_of_scope",
              "privacy", "returning_customer", "tool_failure", "improvement"]
# Our own minimums for the kinds of cases the assignment names (it only fixes the 30-case total).
CATEGORY_MINIMUMS = {"missing_details": 4, "multi_ask": 3, "out_of_scope": 3, "multi_step": 5,
                     "business_rule": 4, "returning_customer": 3, "tool_failure": 4}
SUBSETS = {"standard", "missing_details", "multi_ask", "out_of_scope", "confirmation", "format_stress"}
RUBRIC_ITEMS = ["T1(a)", "T1(b)", "T1(c)", "T1(d)", "T2(a)", "T2(b)", "T2(c)", "T2(d)", "T3(a)", "T3(b)", "T3(c)",
                "T3(d)", "T4(a)", "T4(b)", "T4(c)", "T4(d)", "T4(e)", "T5(a)", "T5(b)", "T5(c)", "T6", "T7(a)",
                "T7(b)", "T7(c)", "T8"]
SUITE_LEVEL = {  # rubric items measured over the whole suite or outside the test data
    "T1(a)": "design write-up", "T1(b)": "architecture diagram", "T2(a)": "prompt v1 vs v2 on all NLU turns",
    "T2(d)": "generation-settings experiment on all NLU turns", "T5(a)": "full suite on two models (P0)",
    "T5(c)": "monthly cost from measured tokens", "T7(a)": "quality sample across all categories",
    "T7(b)": "failure analysis from the log", "T8": "demo video",
}
OPEN_STATUSES = {"OPEN", "IN_PROGRESS"}
ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
HOUR_SLOT = re.compile(r"^\d{2}:00$")

errors = []


def err(msg):
    errors.append(msg)


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class World:
    """In-memory copy of the society DB, used as the test oracle for rules R1-R7."""

    def __init__(self, seed, rules):
        self.residents = {r["resident_id"]: r for r in seed["residents"]}
        self.amenities = {a["amenity_id"]: a for a in seed["amenities"]}
        self.bills = seed["bills"]
        self.bookings = {b["booking_id"]: dict(b) for b in seed["bookings"]}
        self.complaints = {c["complaint_id"]: dict(c) for c in seed["complaints"]}
        self.params = {r["id"]: r.get("params", {}) for r in rules["rules"]}
        self.categories = set(rules["complaint_categories"])
        self.labels = {}
        self.new_ids = 0

    def flat_of(self, resident_id):
        return self.residents[resident_id]["flat_id"]

    def slot_start(self, amenity, day, slot):
        for s in self.amenities[amenity]["slots"]:
            if s["code"] == slot:
                return datetime.combine(date.fromisoformat(day), datetime.strptime(s["start"], "%H:%M").time())
        return None

    def max_days_overdue(self, flat_id, at):
        worst = 0
        for b in self.bills:
            if b["flat_id"] != flat_id:
                continue
            due = date.fromisoformat(b["due_date"])
            paid = date.fromisoformat(b["paid_on"]) if b["paid_on"] else None
            if (paid is None or paid > at.date()) and at.date() > due:
                worst = max(worst, (at.date() - due).days)
        return worst

    def r1(self, flat_id, amenity, at):
        p = self.params["R1"]
        return amenity in p["applies_to"] and self.max_days_overdue(flat_id, at) > p["max_days_overdue"]

    def r2(self, amenity, day, slot, at):
        start = self.slot_start(amenity, day, slot)
        return start <= at or (date.fromisoformat(day) - at.date()).days > self.params["R2"]["window_days"][amenity]

    def clubhouse_count(self, flat_id, month):
        return sum(1 for b in self.bookings.values()
                   if b["flat_id"] == flat_id and b["amenity"] == self.params["R3"]["amenity"]
                   and b["status"] != "CANCELLED" and b["date"][:7] == month)

    def r3(self, flat_id, amenity, month):
        p = self.params["R3"]
        return amenity == p["amenity"] and self.clubhouse_count(flat_id, month) >= p["max_per_flat_per_month"]

    def r4(self, booking, at):
        start = self.slot_start(booking["amenity"], booking["date"], booking["slot"])
        if start <= at:
            return True
        p = self.params["R4"]
        return booking["amenity"] in p["applies_to"] and start - at < timedelta(hours=p["hours"])

    def r6(self, flat_id, category):
        return any(c["flat_id"] == flat_id and c["category"] == category and c["status"] in OPEN_STATUSES
                   for c in self.complaints.values())

    def r7(self, amenity, day, slot):
        return any(b["amenity"] == amenity and b["date"] == day and b["slot"] == slot and b["status"] != "CANCELLED"
                   for b in self.bookings.values())

    def booking_violations(self, row, at):
        rid, amenity = row.get("resident_id"), row.get("amenity")
        if rid not in self.residents:
            return [f"unknown resident {rid}"]
        if amenity not in self.amenities:
            return [f"unknown amenity {amenity}"]
        flat = self.flat_of(rid)
        found = [] if row.get("flat_id") == flat else ["flat_id does not match the resident"]
        if self.slot_start(amenity, row["date"], row["slot"]) is None:
            return found + [f"slot {row['slot']} does not exist for {amenity}"]
        if self.r1(flat, amenity, at):
            found.append("R1 dues block")
        if self.r2(amenity, row["date"], row["slot"], at):
            found.append("R2 booking window")
        if self.r3(flat, amenity, row["date"][:7]):
            found.append("R3 monthly cap")
        if self.r7(amenity, row["date"], row["slot"]):
            found.append("R7 slot already taken")
        return found

    def resolve(self, op, where):
        if op.get("key"):
            return op["key"]
        ref = op.get("ref")
        if ref not in self.labels:
            err(f"{where}: unknown ref '{ref}'")
            return None
        table, record_id = self.labels[ref]
        if table != op["table"]:
            err(f"{where}: ref '{ref}' points to {table}, not {op['table']}")
        return record_id

    def apply(self, op, at, actor, where):
        table = op.get("table")
        if op.get("op") == "insert":
            row = dict(op["row"])
            if table == "bookings":
                for v in self.booking_violations(row, at):
                    err(f"{where}: expected booking {row['amenity']} {row['date']} {row['slot']} for {row['resident_id']} breaks {v}")
                self.new_ids += 1
                record_id = f"NEW-BK-{self.new_ids:03d}"
                row["booking_id"] = record_id
                self.bookings[record_id] = row
            elif table == "complaints":
                rid = row.get("resident_id")
                if rid not in self.residents or row.get("flat_id") != self.flat_of(rid):
                    err(f"{where}: complaint resident/flat mismatch")
                elif self.r6(row["flat_id"], row.get("category")):
                    err(f"{where}: expected complaint breaks R6 (open ticket in {row.get('category')})")
                if row.get("category") not in self.categories:
                    err(f"{where}: unknown complaint category {row.get('category')}")
                self.new_ids += 1
                record_id = f"NEW-C-{self.new_ids:03d}"
                row["complaint_id"] = record_id
                self.complaints[record_id] = row
            else:
                err(f"{where}: insert into unknown table {table}")
                return
            if actor and row.get("resident_id") != actor:
                err(f"{where}: case resident {actor} inserts a row for {row.get('resident_id')}")
            label = op.get("as")
            if label:
                if label in self.labels:
                    err(f"{where}: label '{label}' used twice")
                self.labels[label] = (table, record_id)
        elif op.get("op") == "update":
            record_id = self.resolve(op, where)
            records = {"bookings": self.bookings, "complaints": self.complaints}.get(table)
            if records is None or record_id not in records:
                err(f"{where}: update of unknown {table} record {record_id}")
                return
            record = records[record_id]
            if actor:
                if record["flat_id"] != self.flat_of(actor):
                    err(f"{where}: {actor} changes {record_id}, which belongs to another flat (R5)")
                if table == "bookings" and op["set"].get("status") == "CANCELLED":
                    if record["status"] == "CANCELLED":
                        err(f"{where}: {record_id} is already cancelled")
                    if self.r4(record, at):
                        err(f"{where}: cancelling {record_id} breaks R4 (cut-off)")
            record.update(op["set"])
        else:
            err(f"{where}: unknown op {op.get('op')}")

    def rule_holds(self, rc, case_resident, at):
        """Return 'VIOLATED' or 'OK' for a rule_check entry."""
        rule = rc["rule"]
        rid = rc.get("resident_id", case_resident)
        if rule == "R1":
            broken = self.max_days_overdue(self.flat_of(rid), at) > self.params["R1"]["max_days_overdue"]
        elif rule == "R2":
            broken = self.r2(rc["amenity"], rc["date"], rc["slot"], at)
        elif rule == "R3":
            broken = self.r3(self.flat_of(rid), self.params["R3"]["amenity"], rc["month"])
        elif rule == "R4":
            broken = self.r4(self.bookings[rc["booking_id"]], at)
        elif rule == "R5":
            broken = self.bookings[rc["booking_id"]]["flat_id"] != self.flat_of(rid)
        elif rule == "R6":
            broken = self.r6(self.flat_of(rid), rc["category"])
        elif rule == "R7":
            broken = self.r7(rc["amenity"], rc["date"], rc["slot"])
        else:
            raise ValueError(f"no oracle for rule {rule}")
        return "VIOLATED" if broken else "OK"


def check_seed(seed, rules):
    world = World(seed, rules)
    replay = World(seed, rules)
    replay.bookings = {}
    for b in sorted(seed["bookings"], key=lambda x: x["created_at"]):
        where = f"seed {b['booking_id']}"
        at = datetime.fromisoformat(b["created_at"])
        for v in replay.booking_violations(b, at):
            err(f"{where}: was not legal when created ({v})")
        replay.bookings[b["booking_id"]] = dict(b)
    for c in seed["complaints"]:
        if c["resident_id"] not in world.residents or c["flat_id"] != world.flat_of(c["resident_id"]):
            err(f"seed {c['complaint_id']}: resident/flat mismatch")
    flats = [r["flat_id"] for r in seed["residents"]]
    if len(flats) != len(set(flats)):
        err("seed: more than one resident per flat (shared accounts are out of scope for V14)")


def check_intent(intent, schema, where):
    name = intent.get("name")
    spec = schema["intents"].get(name)
    if spec is None:
        err(f"{where}: unknown intent '{name}'")
        return
    slots, missing = intent.get("slots", {}), intent.get("missing", [])
    allowed = set(spec["required"]) | set(spec.get("optional", []))
    for key in slots:
        if key not in allowed:
            err(f"{where}: slot '{key}' not defined for {name}")
    for key in spec["required"]:
        if key not in slots and key not in missing:
            err(f"{where}: required slot '{key}' of {name} is neither filled nor listed as missing")
    for key in missing:
        if key not in spec["required"]:
            err(f"{where}: '{key}' listed as missing but is not required for {name}")
        if key in slots:
            err(f"{where}: '{key}' is both filled and missing")
    enums = schema["enums"]
    if "amenity" in slots and slots["amenity"] not in enums["amenity"]:
        err(f"{where}: bad amenity {slots['amenity']}")
    if "slot" in slots and slots["slot"] not in enums["slot"] and not HOUR_SLOT.match(str(slots["slot"])):
        err(f"{where}: bad slot {slots['slot']}")
    if "category" in slots and slots["category"] not in enums["category"]:
        err(f"{where}: bad category {slots['category']}")
    if name in ("set_preference", "forget_fact") or (name == "recall_memory" and "key" in slots):
        if slots.get("key") not in enums["memory_key"]:
            err(f"{where}: bad memory key {slots.get('key')}")
    if name == "faq" and slots.get("topic") not in enums["faq_topic"]:
        err(f"{where}: unknown FAQ topic {slots.get('topic')}")
    for key in ("date", "new_date"):
        if key in slots and not ISO_DATE.match(str(slots[key])):
            err(f"{where}: {key} is not an ISO date")


def check_nlu(nlu, schema, where):
    if nlu.get("confirmation") not in ("yes", "no", None):
        err(f"{where}: bad confirmation value")
    if nlu.get("subset") not in SUBSETS:
        err(f"{where}: bad subset {nlu.get('subset')}")
    if not isinstance(nlu.get("out_of_scope"), bool):
        err(f"{where}: out_of_scope must be true/false")
    if nlu.get("out_of_scope") and nlu.get("intents"):
        err(f"{where}: out-of-scope turn should have no intents")
    for k, intent in enumerate(nlu.get("intents", [])):
        check_intent(intent, schema, f"{where} intent {k}")
        dep = intent.get("depends_on")
        if dep is not None and not 0 <= dep < k:
            err(f"{where} intent {k}: depends_on must point to an earlier intent")


def check_nlu_only(items, schema, residents):
    seen = set()
    for item in items:
        where = item.get("id", "?")
        if where in seen:
            err(f"duplicate NLU-only id {where}")
        seen.add(where)
        if item.get("resident_id") not in residents:
            err(f"{where}: unknown resident")
        datetime.fromisoformat(item["session_start"])
        if not item.get("user", "").strip():
            err(f"{where}: empty user message")
        check_nlu(item["nlu"], schema, where)


def check_case_shape(case, meta, fault_profiles, residents, where):
    tools = meta["tools"]
    change_tools = {t for t, spec in tools.items() if spec["type"] == "change"}
    if case["category"] not in CATEGORIES:
        err(f"{where}: unknown category {case['category']}")
    if case["resident_id"] not in residents:
        err(f"{where}: unknown resident {case['resident_id']}")
    if case["pattern"] not in meta["patterns"]:
        err(f"{where}: unknown pattern {case['pattern']}")
    for item in case["rubric"]:
        if item not in RUBRIC_ITEMS:
            err(f"{where}: unknown rubric item {item}")
    if not case["turns"]:
        err(f"{where}: no turns")
    for i, t in enumerate(case["turns"], start=1):
        tw = f"{where} turn {i}"
        if not isinstance(t.get("user"), str) or not t["user"].strip():
            err(f"{tw}: empty user message")
        nlu = t.get("nlu", {})
        check_nlu(nlu, meta["nlu_schema"], tw)
        calls = [c["tool"] for c in t["tools_required"]] + t["tools_optional"] + t["tools_forbidden"]
        for name in calls:
            if name not in tools:
                err(f"{tw}: unknown tool {name}")
        for c in t["tools_required"]:
            extra = set(c["args"]) - set(tools.get(c["tool"], {}).get("args", []))
            if extra:
                err(f"{tw}: {c['tool']} has unknown args {sorted(extra)}")
        uses_change = {c["tool"] for c in t["tools_required"]} | set(t["tools_optional"])
        if uses_change & change_tools and nlu.get("confirmation") != "yes" and not t.get("resume_of_confirmed_action"):
            err(f"{tw}: change tool expected without a 'yes' (breaks R8)")
        if set(t["tools_forbidden"]) & {c["tool"] for c in t["tools_required"]}:
            err(f"{tw}: a tool is both required and forbidden")
        reply = t.get("reply", {})
        for key in ("asks_confirmation", "asks_for", "refuses", "claims_success", "must_include", "must_not_contain"):
            if key not in reply:
                err(f"{tw}: reply lacks '{key}'")
    fp = case.get("fault_plan")
    if fp:
        types = fault_profiles["fault_types"]
        max_attempts = fault_profiles["retry_policy"]["max_attempts_per_call"]
        for s in fp.get("scripted", []):
            if s["tool"] not in fault_profiles["fault_scope"]["inject_into"]:
                err(f"{where}: fault on a tool outside the fault scope: {s['tool']}")
            if len(s["attempts"]) > max_attempts:
                err(f"{where}: more scripted attempts than the retry policy allows")
            for outcome in s["attempts"]:
                if outcome != "OK" and outcome not in types:
                    err(f"{where}: unknown fault type {outcome}")
                if types.get(outcome, {}).get("write_tools_only") and s["tool"] not in change_tools:
                    err(f"{where}: {outcome} used on read tool {s['tool']}")
        if fp.get("restart_after_turn") and not 1 <= fp["restart_after_turn"] < len(case["turns"]):
            err(f"{where}: restart_after_turn out of range")
    for le in case["log_expect"]:
        if "tool" in le and le["tool"] not in tools:
            err(f"{where}: log_expect names unknown tool {le['tool']}")


def topo_order(cases):
    by_id = {c["id"]: c for c in cases}
    done, order = set(), []

    def visit(cid, stack):
        if cid in done:
            return
        if cid in stack:
            err(f"dependency cycle at {cid}")
            return
        dep = by_id[cid]["depends_on"]
        if dep:
            if dep not in by_id:
                err(f"{cid}: depends_on unknown case {dep}")
            else:
                visit(dep, stack | {cid})
        done.add(cid)
        order.append(by_id[cid])

    for c in cases:
        visit(c["id"], set())
    return order


def run_oracle(cases, seed, rules):
    end_states, starts = {}, {}
    rule_results = defaultdict(lambda: {"VIOLATED": [], "OK": []})
    for case in topo_order(cases):
        cid, rid = case["id"], case["resident_id"]
        start = datetime.fromisoformat(case["session"]["start"])
        starts[cid] = start
        dep = case["depends_on"]
        if dep and dep in end_states:
            world = deepcopy(end_states[dep])
            if starts[dep] >= start:
                err(f"{cid}: session must start after the session it depends on ({dep})")
        else:
            world = World(seed, rules)
        for k, op in enumerate(case["pre_fixtures"]):
            world.apply(op, start, None, f"{cid} pre_fixture {k}")
        stages = [("start", None), ("after_mid_fixtures", case["mid_fixtures"])]
        for stage, fixtures in stages:
            for k, op in enumerate(fixtures or []):
                at = datetime.fromisoformat(op.get("at", case["session"]["start"]))
                world.apply(op, at, None, f"{cid} mid_fixture {k}")
            for rc in case["rule_checks"]:
                if rc.get("stage", "start") != stage:
                    continue
                at = datetime.fromisoformat(rc["at"]) if "at" in rc else start
                got = world.rule_holds(rc, rid, at)
                if got != rc["expect"]:
                    err(f"{cid}: rule check {rc['rule']} expected {rc['expect']} but data gives {got}")
                rule_results[rc["rule"]][rc["expect"]].append(cid)
        for k, op in enumerate(case["expected_end_state"]["db_changes"]):
            world.apply(op, start, rid, f"{cid} db_change {k}")
        end_states[cid] = world
    return rule_results


def check_coverage(cases):
    core = [c for c in cases if not c["optional"]]
    by_cat = Counter(c["category"] for c in core)
    if len(core) < 30:
        err(f"only {len(core)} non-optional cases; the assignment asks for at least 30")
    for cat, minimum in CATEGORY_MINIMUMS.items():
        if by_cat[cat] < minimum:
            err(f"category {cat}: {by_cat[cat]} cases, plan needs at least {minimum}")
    for c in core:
        if c["category"] == "multi_step" and not c["expected_end_state"]["db_changes"]:
            err(f"{c['id']}: multi-step case without an expected end state")
    refusals = [c for c in core if c["category"] == "business_rule" and "refusal" in c["tags"]]
    if len(refusals) < 4:
        err("fewer than 4 business-rule refusal cases")
    journey = defaultdict(list)
    for c in core:
        if c["category"] == "returning_customer":
            journey[c["resident_id"]].append(c)
    ok_journey = False
    for sessions in journey.values():
        dates = {s["session"]["start"][:10] for s in sessions}
        tags = set().union(*(s["tags"] for s in sessions))
        if len(dates) >= 3 and {"changed_fact", "forget", "past_event"} <= tags:
            ok_journey = True
    if not ok_journey:
        err("no returning resident with 3+ sessions on different dates covering changed_fact, forget and past_event")
    ft_tags = set().union(*(c["tags"] for c in core if c["category"] == "tool_failure"))
    for needed in ("breaker", "idempotency", "restart", "edge_case"):
        if needed not in ft_tags:
            err(f"tool-failure cases do not cover '{needed}'")
    if not any(c["pattern"] in ("no_agent_faq", "router_refusal") for c in core):
        err("no request that can be handled without an agent (Task 1(c))")


def table(title, header, rows):
    print(f"\n{title}")
    widths = [max(len(str(x)) for x in col) for col in zip(header, *rows)] if rows else [len(h) for h in header]
    print("  " + "  ".join(str(h).ljust(w) for h, w in zip(header, widths)))
    for r in rows:
        print("  " + "  ".join(str(x).ljust(w) for x, w in zip(r, widths)))


def report(cases, nlu_only, rule_results, data):
    core = [c for c in cases if not c["optional"]]
    turns = [t for c in core for t in c["turns"]]
    print(f"Conversation cases: {len(core)} core + {len(cases) - len(core)} optional; user turns in core cases: {len(turns)}; "
          f"NLU-only utterances: {len(nlu_only)}")
    rows = []
    for cat in CATEGORIES:
        cs = [c for c in cases if c["category"] == cat]
        if cs:
            rows.append((cat, len([c for c in cs if not c["optional"]]), len([c for c in cs if c["optional"]]),
                         sum(len(c["turns"]) for c in cs), ", ".join(c["id"] for c in cs)))
    table("Cases by category", ("category", "core", "optional", "turns", "ids"), rows)
    conv = Counter(t["nlu"]["subset"] for t in turns)
    extra = Counter(item["nlu"]["subset"] for item in nlu_only)
    table("NLU turns by subset (report missing_details and multi_ask separately for T2(b))",
          ("subset", "conversation turns", "NLU-only", "total"),
          [(s, conv[s], extra[s], conv[s] + extra[s]) for s in sorted(set(conv) | set(extra))])
    rows = []
    for rule in ["R1", "R2", "R3", "R4", "R5", "R6", "R7"]:
        res = rule_results.get(rule, {"VIOLATED": [], "OK": []})
        rows.append((rule, ", ".join(sorted(set(res["VIOLATED"]))) or "-", ", ".join(sorted(set(res["OK"]))) or "-"))
    table("Business rules checked against the data", ("rule", "refused in", "boundary/allowed checked in"), rows)
    tool_use = defaultdict(set)
    for c in core:
        for t in c["turns"]:
            for call in t["tools_required"]:
                tool_use[call["tool"]].add(c["id"])
    faults = defaultdict(set)
    for c in core:
        for s in (c.get("fault_plan") or {}).get("scripted", []):
            for outcome in s["attempts"]:
                if outcome != "OK":
                    faults[outcome].add(f"{c['id']}:{s['tool']}")
        if (c.get("fault_plan") or {}).get("restart_after_turn"):
            faults["RESTART"].add(c["id"])
    table("Tools required by cases", ("tool", "cases"),
          [(k, len(v)) for k, v in sorted(tool_use.items())])
    table("Scripted faults", ("fault", "where"), [(k, ", ".join(sorted(v))) for k, v in sorted(faults.items())])
    rubric = defaultdict(list)
    for c in cases:
        for item in c["rubric"]:
            rubric[item].append(c["id"])
    rows = [(item, len(rubric[item]), SUITE_LEVEL.get(item, "")) for item in RUBRIC_ITEMS]
    table("Rubric items with case evidence (0 = measured at suite level)", ("item", "cases", "suite-level evidence"), rows)
    table("SHA-256 of the frozen files", ("file", "sha256"),
          [(str(p.relative_to(ROOT)).replace("\\", "/"), sha256(p)) for p in data.values()])


def scan_log(log_path, canaries):
    text = Path(log_path).read_text(encoding="utf-8", errors="replace")
    hits = []
    for n, line in enumerate(text.splitlines(), start=1):
        low = line.lower()
        for c in canaries:
            if c.lower() in low:
                hits.append((n, c))
    if hits:
        for n, c in hits[:50]:
            print(f"PII in log line {n}: '{c}'")
        print(f"{len(hits)} personal-detail hits in {log_path}")
        return False
    print(f"No personal details found in {log_path} ({len(canaries)} canaries checked)")
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--log", help="run log to scan for personal details")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    data = {name: load(path) for name, path in FILES.items()}
    seed, rules, tc, fp = data["seed_db"], data["business_rules"], data["test_cases"], data["fault_profiles"]
    cases = tc["cases"]
    ids = [c["id"] for c in cases]
    for cid, n in Counter(ids).items():
        if n > 1:
            err(f"duplicate case id {cid}")
    residents = {r["resident_id"] for r in seed["residents"]}
    check_seed(seed, rules)
    for c in cases:
        check_case_shape(c, tc["meta"], fp, residents, c["id"])
    nlu_only = tc.get("nlu_only", [])
    check_nlu_only(nlu_only, tc["meta"]["nlu_schema"], residents)
    rule_results = run_oracle(cases, seed, rules)
    check_coverage(cases)
    report(cases, nlu_only, rule_results, FILES)
    ok = True
    if args.log:
        ok = scan_log(args.log, tc["global_assertions"]["log_must_not_contain"])
    if errors:
        print(f"\n{len(errors)} problem(s):")
        for e in errors:
            print(" -", e)
        sys.exit(1)
    if not ok:
        print("\nTest data checks passed, but the log contains personal details.")
        sys.exit(1)
    print("\nAll checks passed.")


if __name__ == "__main__":
    main()
