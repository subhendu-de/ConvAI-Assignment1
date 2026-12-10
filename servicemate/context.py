"""Builds each LLM prompt from named parts and measures the tokens of every part.

The budget (settings.context_budget_tokens, of which settings.reply_reserve_tokens stay free for the reply) covers
the whole prompt. Parts are of two kinds:
  * fixed   - instructions and tool definitions, the calendar, the current message, what was understood, the agent's
              steps, this turn's facts: never cut;
  * context - saved memory, session notes (or the summary), the conversation and earlier tool results
              (cuttable=True). They share what the fixed parts leave; settings.context_allowance_tokens can cap
              them further (used to test the strategies when space is short).
When the context parts do not fit, whole lines are cut (a line is one message, one note, one memory item or one tool
result) until they fit; a part cut down to nothing is left out of the prompt. Strategies (settings.budget_cut_strategy):
  * priority - cut what costs least to lose first: the oldest conversation messages (the notes keep what matters from
               them), then the oldest earlier tool results (a tool can be called again), then the lowest-ranked
               memory items (memory lists facts first and episodes best first, so it is cut from the end), and the
               session notes last, oldest first;
  * in_order - the rule used in Tasks 1-3: cut the context parts in the order they appear in the prompt (saved
               memory, session notes, conversation, earlier tool results), each from its first line. This keeps
               the newest conversation and drops memory and notes first.
Every cut is logged with its call, with the token count of each part before and after.
"""
from __future__ import annotations

from dataclasses import dataclass

CUT_STRATEGIES = ("priority", "in_order")
PRIORITY = (("history", "first"), ("earlier_results", "first"), ("memory", "last"), ("notes", "first"))


@dataclass
class Part:
    name: str
    text: str
    title: str = ""
    cuttable: bool = False


class ContextBuilder:
    def __init__(self, llm, budget_tokens: int, reply_reserve: int, strategy: str = "priority",
                 allowance_tokens: int = 0):
        if strategy not in CUT_STRATEGIES:
            raise ValueError(f"unknown cut strategy '{strategy}' (use {', '.join(CUT_STRATEGIES)})")
        self.llm = llm
        self.budget = budget_tokens
        self.reserve = reply_reserve
        self.strategy = strategy
        self.allowance = allowance_tokens
        self.last: dict = {}

    @staticmethod
    def _render(part: Part) -> str:
        return f"{part.title}:\n{part.text}" if part.title else part.text

    def _order(self, cuttable: list[Part]) -> list[tuple[Part, str]]:
        if self.strategy == "in_order":
            return [(p, "first") for p in cuttable]
        by_name = {p.name: p for p in cuttable}
        ordered = [(by_name[name], end) for name, end in PRIORITY if name in by_name]
        return ordered + [(p, "first") for p in cuttable if p.name not in dict(PRIORITY)]

    def build(self, system: list[Part], user: list[Part]) -> tuple[list[dict], dict, list[dict]]:
        parts = system + user
        counts = {p.name: self.llm.count_tokens(self._render(p)) for p in parts}
        before = dict(counts)
        limit = self.budget - self.reserve
        cuttable = [p for p in parts if p.cuttable]
        fixed = sum(counts[p.name] for p in parts if not p.cuttable)
        room = limit - fixed if not self.allowance else min(limit - fixed, self.allowance)
        cuts = []

        def context_tokens() -> int:
            return sum(counts[p.name] for p in cuttable)

        for part, end in self._order(cuttable):
            while context_tokens() > room and part.text:
                lines = [line for line in part.text.splitlines() if line.strip()]
                if not lines or part.text.strip() == "none":
                    break
                removed = lines[0] if end == "first" else lines[-1]
                rest = lines[1:] if end == "first" else lines[:-1]
                part.text = "\n".join(rest)
                counts[part.name] = self.llm.count_tokens(self._render(part)) if rest else 0
                cuts.append({"part": part.name, "removed": removed[:100]})
        self.last = {"before": before, "fixed": fixed, "room": room,
                     "over_budget": sum(counts.values()) > limit}
        # A part cut down to nothing is left out of the prompt altogether.
        messages = [{"role": "system", "content": "\n\n".join(self._render(p) for p in system if p.text)},
                    {"role": "user", "content": "\n\n".join(self._render(p) for p in user if p.text)}]
        return messages, counts, cuts


def load_prompts(directory) -> dict[str, str]:
    return {p.stem: p.read_text(encoding="utf-8").strip() for p in sorted(directory.glob("*.md"))}
