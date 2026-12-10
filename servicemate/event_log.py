"""JSONL event log. Every LLM call, tool attempt, observation, routing decision and reply is one line, so every
number in the report can be traced back to it. Personal details (names, emails, phone numbers) are masked
before anything is written."""
from __future__ import annotations

import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"(?<![\w-])(?:\+91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}(?![\w-])")


class Redactor:
    def __init__(self, names: list[str]):
        parts = set()
        for name in names:
            parts.add(name)
            parts.update(p for p in name.split() if len(p) > 2)
        ordered = sorted(parts, key=len, reverse=True)
        self.names = re.compile(r"\b(" + "|".join(re.escape(p) for p in ordered) + r")\b", re.I) if ordered else None

    def text(self, value: str) -> str:
        value = EMAIL.sub("[EMAIL]", value)
        value = PHONE.sub("[PHONE]", value)
        if self.names:
            value = self.names.sub("[NAME]", value)
        return value

    def obj(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return {k: self.obj(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.obj(v) for v in value]
        return value


class EventLog:
    def __init__(self, path: Path, run_id: str, redactor: Redactor, log_prompts: bool = True):
        self.path = path
        self.run_id = run_id
        self.redactor = redactor
        self.log_prompts = log_prompts
        path.parent.mkdir(parents=True, exist_ok=True)
        self.context: dict[str, Any] = {}
        self.seq = 0
        self.turn_stats: dict[str, float] = {}
        self.reset_turn()

    def bind(self, **fields) -> None:
        self.context.update(fields)

    def reset_turn(self) -> None:
        self.turn_stats = {"llm_calls": 0, "prompt_tokens": 0, "cached_tokens": 0, "completion_tokens": 0,
                           "llm_latency_ms": 0.0, "tool_attempts": 0, "logical_tool_calls": 0,
                           "started": time.perf_counter()}

    def write(self, event: str, **fields) -> dict:
        self.seq += 1
        if event == "llm_call":
            self.turn_stats["llm_calls"] += 1
            self.turn_stats["prompt_tokens"] += fields.get("prompt_tokens", 0)
            self.turn_stats["cached_tokens"] += fields.get("cached_tokens", 0)
            self.turn_stats["completion_tokens"] += fields.get("completion_tokens", 0)
            self.turn_stats["llm_latency_ms"] += fields.get("latency_ms", 0.0)
            if not self.log_prompts:
                fields.pop("prompt", None)
        elif event == "tool_attempt":
            self.turn_stats["tool_attempts"] += 1
            if fields.get("attempt") == 1:
                self.turn_stats["logical_tool_calls"] += 1
        record = {"ts": datetime.now().isoformat(timespec="milliseconds"), "run_id": self.run_id, "seq": self.seq,
                  **self.context, "event": event, **fields}
        record = self.redactor.obj(record)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        return record
