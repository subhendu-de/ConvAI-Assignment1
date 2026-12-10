"""Reliability layer for the unreliable back-end (V14, special challenge 4).

Every tool call from ServiceMate goes through ToolExecutor.call():

    FaultInjector.decide()  -> simulated 20% failures (seeded, so the same faults repeat on every run)
    retry with backoff      -> up to 3 attempts per call, waits 0.3 s then 0.6 s (+ jitter); transient faults only
    CircuitBreaker          -> after 3 transient failures in a row a tool is not called again this session
    idempotency key         -> change tools reuse the key on every attempt, so a lost reply cannot cause a
                               second booking (the back-end returns the saved result instead)
    read-back (Task 6)      -> a change call that ends without a reply may still have been saved (its acknowledgement
                               was lost). Before anything is reported, the resident's records are read with a read
                               tool: saved (the change is reported as done), not saved, or unknown (the read failed
                               too, and the resident is told exactly that)

The LLM never sees individual attempts. It gets one observation per logical call: OK, a business error
(permanent, never retried) or UNAVAILABLE. This keeps the retry policy in code, not in the prompt.
"""
from __future__ import annotations

import hashlib
import random
import time
from dataclasses import asdict, dataclass, field
from typing import Callable

from .tools import ToolContext, ToolError, ToolRegistry

TRANSIENT_FAULTS = ("TIMEOUT", "SERVER_ERROR", "LOST_ACK")
SIMULATED_TIMEOUT_S = 0.2


def _same_booking(record: dict, args: dict) -> bool:
    return (record.get("amenity"), record.get("date"), record.get("slot")) == \
        (args["amenity"], args["date"], args["slot"]) and record.get("status") != "CANCELLED"


# How to find out whether an unacknowledged change was saved: (read tool, its arguments, the list in its result, does
# a record show the change). A booking needs the slot to have been free (checked before the proposal), so a live
# booking of the flat in that slot can only be this write; a complaint is matched on its category and exact text.
READ_BACK = {
    "book_amenity": ("list_my_bookings", lambda a: {"amenity": a["amenity"]}, "bookings", _same_booking),
    "cancel_booking": ("list_my_bookings", lambda a: {"status": "ALL"}, "bookings",
                       lambda r, a: r.get("booking_id") == a["booking_id"] and r.get("status") == "CANCELLED"),
    "raise_complaint": ("list_my_complaints", lambda a: {"status": "OPEN"}, "complaints",
                        lambda r, a: r.get("category") == a["category"] and r.get("description") == a["description"]),
}


class SimulatedCrash(RuntimeError):
    """CRASH_AFTER_COMMIT fault: the write was saved, then the ServiceMate process stopped (restart test)."""


def _unit(text: str) -> float:
    return int(hashlib.sha256(text.encode("utf-8")).hexdigest(), 16) / 16 ** 64


class FaultInjector:
    """Decides, per attempt, whether the simulated back-end fails.

    Random mode hashes (seed, case, tool, logical call number, attempt), so two systems run on the same case
    (for example ReAct vs baseline, or two models) meet exactly the same faults. A case with a scripted
    fault plan uses only its scripted outcomes.
    """

    def __init__(self, profiles: dict, profile_name: str, seed: int, case_id: str, scripted: list | None = None):
        self.profile_name = profile_name
        self.profile = profiles["profiles"].get(profile_name, {})
        self.seed = seed
        self.case_id = case_id
        self.scripted = None
        if scripted is not None:
            self.scripted = {(s["tool"], s["logical_call"]): s["attempts"] for s in scripted}

    def decide(self, tool: str, kind: str, logical_call: int, attempt: int) -> str | None:
        if self.scripted is not None:
            plan = self.scripted.get((tool, logical_call))
            if not plan or attempt > len(plan):
                return None
            return None if plan[attempt - 1] == "OK" else plan[attempt - 1]
        rate = self.profile.get("fault_rate", 0.0)
        if rate <= 0:
            return None
        base = f"{self.seed}|{self.case_id}|{tool}|{logical_call}|{attempt}"
        if _unit(base) >= rate:
            return None
        pick, cumulative, fault = _unit(base + "|type"), 0.0, None
        for name, share in self.profile["type_mix"].items():
            cumulative += share
            if pick < cumulative:
                fault = name
                break
        fault = fault or list(self.profile["type_mix"])[-1]
        if fault == "LOST_ACK" and kind == "read":
            fault = self.profile.get("read_tools_map_lost_ack_to", "SERVER_ERROR")
        return fault


class CircuitBreaker:
    """Per tool, per session. Opens after `threshold` transient failures in a row and stays open for the session.

    Any answer from the back-end (a success or a business error) resets the count, because it proves the
    service is reachable. The state is saved in the conversation state, so it survives a restart.
    """

    def __init__(self, threshold: int = 3, saved: dict | None = None):
        self.threshold = threshold
        saved = saved or {}
        self.failures: dict[str, int] = dict(saved.get("failures", {}))
        self.open: set[str] = set(saved.get("open", []))

    def is_open(self, tool: str) -> bool:
        return tool in self.open

    def state(self, tool: str) -> str:
        return "OPEN" if tool in self.open else "CLOSED"

    def record_response(self, tool: str) -> None:
        self.failures[tool] = 0

    def record_transient_failure(self, tool: str) -> None:
        self.failures[tool] = self.failures.get(tool, 0) + 1
        if self.failures[tool] >= self.threshold:
            self.open.add(tool)

    def to_dict(self) -> dict:
        return {"failures": dict(self.failures), "open": sorted(self.open)}


@dataclass
class ToolOutcome:
    """Result of one logical tool call after all retries (and, for an unacknowledged change, the read-back)."""

    tool: str
    args: dict
    status: str  # OK | BUSINESS_ERROR | UNAVAILABLE
    data: dict | None = None
    error_code: str | None = None
    error_message: str | None = None
    error_details: dict = field(default_factory=dict)
    attempts: int = 0
    logical_call: int = 0
    idempotency_key: str | None = None
    replayed: bool = False
    breaker_open: bool = False
    # Change tools only, after a read-back: YES (saved although unacknowledged), NO (not saved), UNKNOWN (the records
    # could not be read either). None: no read-back was made.
    saved: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == "OK"

    def observation(self) -> dict:
        """What the LLM sees: one compact result per logical call."""
        if self.status == "OK":
            data = {k: v for k, v in (self.data or {}).items() if k != "replayed"}
            return {"tool": self.tool, "status": "OK", "result": data}
        if self.status == "BUSINESS_ERROR":
            obs = {"tool": self.tool, "status": "ERROR", "error": self.error_code, "message": self.error_message}
            if self.error_details:
                obs["details"] = self.error_details
            return obs
        # With retries on, a call is unavailable only once its breaker has opened. With retries off (the E6.2
        # comparison) one failed attempt makes it unavailable while the breaker is still closed.
        message = f"{self.tool} did not respond after {self.attempts} attempt(s); " + \
            ("it will not be called again this session" if self.breaker_open or self.error_code == "CIRCUIT_OPEN"
             else "it may answer if asked again")
        if self.saved == "NO":
            message += f". {READ_BACK[self.tool][0]} shows that the change was not saved"
        elif self.saved == "UNKNOWN":
            message += (f". It is not known whether the change was saved: {READ_BACK[self.tool][0]} did not respond "
                        f"either")
        obs = {"tool": self.tool, "status": "UNAVAILABLE", "error": self.error_code, "message": message}
        if self.saved:
            obs["saved"] = self.saved
        return obs

    def to_dict(self) -> dict:
        return asdict(self)


class ToolExecutor:
    def __init__(self, registry: ToolRegistry, ctx: ToolContext, injector: FaultInjector, breaker: CircuitBreaker,
                 log, retry_policy: dict, call_counters: dict, sleep: Callable[[float], None] = time.sleep,
                 seed: int = 121, persist: Callable[[], None] | None = None, read_back: bool = False):
        self.registry = registry
        self.ctx = ctx
        self.injector = injector
        self.breaker = breaker
        self.log = log
        self.max_attempts = retry_policy["max_attempts_per_call"]
        self.backoff = retry_policy["backoff_seconds"]
        self.jitter = retry_policy.get("jitter_seconds", 0.0)
        self.counters = call_counters
        self.sleep = sleep
        self.rng = random.Random(seed)
        self.persist = persist
        self.read_back = read_back

    def call(self, tool: str, args: dict, *, idempotency_key: str | None = None, caller: str = "") -> ToolOutcome:
        spec = self.registry.get(tool)
        try:
            clean = self.registry.validate_args(tool, args)
        except ToolError as e:
            self.log.write("tool_rejected", stage="act", component="reliability.ToolExecutor.call", caller=caller,
                           tool=tool, args=args, error_code=e.code, message=e.message)
            return ToolOutcome(tool, args if isinstance(args, dict) else {}, "BUSINESS_ERROR", error_code=e.code,
                               error_message=e.message)
        if spec.kind == "change" and not idempotency_key:
            raise ValueError(f"change tool {tool} called without an idempotency key")
        if self.breaker.is_open(tool):
            self.log.write("tool_skipped", stage="act", component="reliability.ToolExecutor.call", caller=caller,
                           tool=tool, args=clean, reason="CIRCUIT_OPEN", breaker="OPEN")
            return ToolOutcome(tool, clean, "UNAVAILABLE", error_code="CIRCUIT_OPEN",
                               error_message=f"{tool} is unavailable for the rest of this session", attempts=0,
                               breaker_open=True)
        self.counters[tool] = self.counters.get(tool, 0) + 1
        logical_call = self.counters[tool]
        if spec.kind == "change" and self.persist:
            # Saved before the write, so a call resumed after a crash is a new logical call (same idempotency key).
            self.persist()
        last_fault = None
        for attempt in range(1, self.max_attempts + 1):
            before = self.breaker.state(tool)
            fault = self.injector.decide(tool, spec.kind, logical_call, attempt)
            started = time.perf_counter()
            result, error = None, None
            try:
                if fault in ("TIMEOUT", "SERVER_ERROR"):
                    if fault == "TIMEOUT":
                        self.sleep(SIMULATED_TIMEOUT_S)
                else:
                    payload = self.registry.invoke(tool, self.ctx, clean, idempotency_key)
                    if fault == "CRASH_AFTER_COMMIT":
                        self._log_attempt(tool, clean, logical_call, attempt, fault, "CRASH", None, started, before,
                                          idempotency_key, payload.get("replayed", False), caller, None)
                        raise SimulatedCrash(f"process stopped after {tool} committed")
                    if fault != "LOST_ACK":
                        result = payload
            except ToolError as e:
                error = e
            if result is not None:
                self.breaker.record_response(tool)
                replayed = bool(result.get("replayed", False))
                self._log_attempt(tool, clean, logical_call, attempt, fault, "OK", None, started, before,
                                  idempotency_key, replayed, caller, None)
                return ToolOutcome(tool, clean, "OK", data=result, attempts=attempt, logical_call=logical_call,
                                   idempotency_key=idempotency_key, replayed=replayed)
            if error is not None:
                self.breaker.record_response(tool)
                self._log_attempt(tool, clean, logical_call, attempt, fault, "BUSINESS_ERROR", error.code, started,
                                  before, idempotency_key, False, caller, None)
                return ToolOutcome(tool, clean, "BUSINESS_ERROR", error_code=error.code, error_message=error.message,
                                   error_details=error.details, attempts=attempt, logical_call=logical_call,
                                   idempotency_key=idempotency_key)
            last_fault = fault
            self.breaker.record_transient_failure(tool)
            retry = attempt < self.max_attempts and not self.breaker.is_open(tool)
            wait = round(self.backoff[min(attempt, len(self.backoff)) - 1] + self.rng.uniform(0, self.jitter), 3) \
                if retry else None
            self._log_attempt(tool, clean, logical_call, attempt, fault, "TRANSIENT_FAILURE", fault, started, before,
                              idempotency_key, False, caller, wait)
            if not retry:
                outcome = ToolOutcome(tool, clean, "UNAVAILABLE", error_code=last_fault,
                                      error_message=f"{tool} did not respond after {attempt} attempts",
                                      attempts=attempt, logical_call=logical_call, idempotency_key=idempotency_key,
                                      breaker_open=self.breaker.is_open(tool))
                if spec.kind == "change" and self.read_back and tool in READ_BACK:
                    return self._read_back(outcome, caller)
                return outcome
            self.sleep(wait)
        raise AssertionError("unreachable")

    def _read_back(self, outcome: ToolOutcome, caller: str) -> ToolOutcome:
        """A change call ended without any reply, so the write may have been saved and only its acknowledgement lost.
        Read the resident's records with the matching read tool (its own retries and breaker apply) and report what
        they show, so the resident is never told "nothing was booked" about a booking that exists."""
        tool, args = outcome.tool, outcome.args
        read_tool, read_args, key, matches = READ_BACK[tool]
        check = self.call(read_tool, read_args(args), caller="reliability.ToolExecutor._read_back")
        record = None
        if check.ok:
            record = next((r for r in check.data.get(key, []) if matches(r, args)), None)
            verdict = "SAVED" if record else "NOT_SAVED"
        else:
            verdict = "UNKNOWN"
        record_id = (record or {}).get("booking_id") or (record or {}).get("complaint_id")
        self.log.write("read_back", stage="act", component="reliability.ToolExecutor._read_back", caller=caller,
                       tool=tool, args=args, logical_call=outcome.logical_call, idempotency_key=outcome.idempotency_key,
                       read_tool=read_tool, read_status=check.status, verdict=verdict, record_id=record_id)
        if record is not None:
            data = {**record, "acknowledged": False,
                    "note": f"{tool} did not answer, but {read_tool} shows that the change was saved"}
            return ToolOutcome(tool, args, "OK", data=data, attempts=outcome.attempts,
                               logical_call=outcome.logical_call, idempotency_key=outcome.idempotency_key,
                               breaker_open=outcome.breaker_open, saved="YES")
        outcome.saved = "NO" if verdict == "NOT_SAVED" else "UNKNOWN"
        return outcome

    def _log_attempt(self, tool, args, logical_call, attempt, fault, outcome, error_code, started, before, key,
                     replayed, caller, wait):
        self.log.write("tool_attempt", stage="act", component="reliability.ToolExecutor.call", caller=caller,
                       tool=tool, args=args, logical_call=logical_call, attempt=attempt, injected_fault=fault,
                       outcome=outcome, error_code=error_code,
                       latency_ms=round((time.perf_counter() - started) * 1000, 1),
                       breaker_before=before, breaker_after=self.breaker.state(tool), idempotency_key=key,
                       replayed=replayed, wait_before_retry_s=wait)
