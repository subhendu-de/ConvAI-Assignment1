"""Plan-once baseline for the Task 3(c) comparison with the ReAct agent.

Same LLM, tools, executor (retries, circuit breaker), safety checks (agent.precheck) and confirmation step as
agent.ReActAgent. The one difference: the whole plan is written by a single LLM call before any tool runs, and it is
never revised after seeing a result.

    plan    -> one LLM call: {"thought", "reads": [READ calls], "propose": [CHANGE calls], "final": ...}
    act     -> code runs every read in order (no LLM call in between)
    observe -> the results go to the checks (check_proposals(); a mandatory check the plan forgot is run by code, as
               for the ReAct agent) and to the reply
    a proposal that fails the checks ends the turn with an answer (no re-planning); one that passes is put to the
    resident for confirmation exactly as in the ReAct agent.
"""
from __future__ import annotations

import json
from datetime import datetime

from .agent import INTERNAL_CODES, AgentResult, check_proposals, record_observation, required_checks, summarize, \
    understood
from .context import Part
from .nlu import extract_json

COMPONENT = "baseline.PlanOnceAgent.run"


class PlanOnceAgent:
    adapts = False  # no re-planning after a failed confirmed change either

    def __init__(self, llm, executor, registry, prompts: dict, settings, log, context, catalog: dict):
        self.llm = llm
        self.executor = executor
        self.registry = registry
        self.system = prompts["system_prompt"]
        self.planner = prompts["baseline_planner_prompt"].replace("{tools}", registry.describe())
        self.settings = settings
        self.log = log
        self.context = context
        self.catalog = catalog

    def run(self, *, user_text: str, nlu, state, now: datetime, memory_text: str, flat_id: str,
            history: str | None = None, notes: str = "", notes_title: str = "Session notes") -> AgentResult:
        earlier = [o for o in state.observations if o["turn"] < state.turn][-6:]
        if history is None:
            history = "\n".join(f"{m['role']}: {m['text']}" for m in
                                state.last_messages(self.settings.history_window_messages + 1)[:-1]) or "none"
        data, raw = self._plan(user_text, nlu, now, memory_text, flat_id, history, earlier, (notes, notes_title))
        if data is None:
            return AgentResult("gave_up", [{"step": 1, "thought": "", "error": raw}], stop_reason="plan not parsed")
        step = {"step": 1, "thought": str(data.get("thought", ""))[:300]}
        results: list[dict] = []
        done = set()
        reads = data.get("reads") if isinstance(data.get("reads"), list) else []
        for call in reads[:self.settings.max_agent_steps]:
            tool = call.get("tool") if isinstance(call, dict) else None
            spec = self.registry.get(tool)
            if spec is None or spec.kind != "read":
                step.setdefault("skipped", []).append(f"{tool} is not a READ tool")
                continue
            args = call.get("args") or {}
            key = f"{tool}:{json.dumps(args, sort_keys=True)}"
            if key in done:
                continue
            done.add(key)
            outcome = self.executor.call(tool, args, caller=COMPONENT)
            results.append(record_observation(self.log, self.llm, state, outcome, component=COMPONENT, step=1))
        step["reads"] = [{"tool": r["tool"], "args": r["args"]} for r in results]

        proposals = data.get("propose") if isinstance(data.get("propose"), list) else []
        if proposals:
            unavailable = {t for t in self.registry.names() if self.executor.breaker.is_open(t)}
            accepted, problems, dropped = check_proposals(self.registry, proposals, earlier + results, nlu.intents,
                                                          unavailable)
            needed = required_checks(problems, done)
            if needed:
                # The same help the ReAct agent gets: code runs a check the plan forgot (no LLM call involved).
                self.log.write("required_checks", stage="act", component="baseline.PlanOnceAgent.run", step=1,
                               calls=needed)
                for call in needed:
                    outcome = self.executor.call(call["tool"], call["args"], caller=COMPONENT)
                    results.append(record_observation(self.log, self.llm, state, outcome, component=COMPONENT, step=1,
                                                      note="required check run by code before the proposal"))
                unavailable = {t for t in self.registry.names() if self.executor.breaker.is_open(t)}
                accepted, problems, dropped = check_proposals(self.registry, proposals, earlier + results,
                                                              nlu.intents, unavailable)
            if dropped:
                self.log.write("proposal_trimmed", stage="plan", component="agent.check_proposals", step=1,
                               kept=accepted, dropped=dropped)
            step["propose"] = accepted or proposals
            if problems:
                self.log.write("proposal_rejected", stage="plan", component="agent.precheck", step=1,
                               proposals=step["propose"], problems=problems, note="plan-once: no re-planning")
                blocked = [p for p in problems if p["code"] not in INTERNAL_CODES]
                return AgentResult("answer", [step], [], results, "proposal rejected; the plan is not revised",
                                   blocked)
            for p in accepted:
                p["summary"] = summarize(p["tool"], p["args"], self.catalog, earlier + results, flat_id)
            return AgentResult("needs_confirmation", [step], accepted, results, "change needs confirmation")
        final = str(data.get("final") or "answer").strip().lower()
        kind = "refuse" if final == "refuse" else "answer"
        step["final"] = kind
        return AgentResult(kind, [step], [], results, f"final: {kind}")

    def _plan(self, user_text, nlu, now, memory_text, flat_id, history, earlier, short_term=("", "")):
        earlier_text = "\n".join(json.dumps({k: v for k, v in o.items() if k != "turn"}, ensure_ascii=False)
                                 for o in earlier) or "none"
        notes = [Part("notes", short_term[0], short_term[1], cuttable=True)] if short_term[0] else []
        messages, counts, cuts = self.context.build(
            [Part("system", self.system), Part("planner", self.planner)],
            [Part("today", f"{now:%a} {now.date().isoformat()} {now:%H:%M}. Resident's flat: {flat_id}.", "Today"),
             Part("memory", memory_text, "Saved memory", cuttable=True)] + notes +
            [Part("history", history, "Conversation so far", cuttable=True),
             Part("earlier_results", earlier_text, "Tool results from earlier in this session", cuttable=True),
             Part("request", json.dumps(user_text, ensure_ascii=False), "Request"),
             Part("understood", json.dumps(understood(nlu), ensure_ascii=False), "Understood as"),
             Part("next", "The whole plan (one JSON object):")])
        result = self.llm.chat(messages, temperature=self.settings.temperature_plan,
                               max_tokens=self.settings.max_tokens_plan_once, json_only=True)
        data, error, fixed = extract_json(result.text)
        self.log.write("llm_call", stage="plan", component="baseline.PlanOnceAgent._plan", step=1, model=result.model,
                       prompt_tokens=result.prompt_tokens, cached_tokens=result.cached_tokens,
                       completion_tokens=result.completion_tokens,
                       latency_ms=result.latency_ms, finish_reason=result.finish_reason, parts_tokens=counts,
                       cuts=cuts, budget=self.context.last, output=result.text, parse_error=error, json_repaired=fixed,
                       prompt=messages)
        return data, (error or result.text)
