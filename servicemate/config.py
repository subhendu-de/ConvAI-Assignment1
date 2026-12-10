"""Settings read from environment variables (or a .env file); every run logs them in its run header."""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass, fields
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_dotenv() -> None:
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    load_dotenv(ROOT / ".env", override=False)


def _cast(raw: str, kind: type):
    if kind is bool:
        return raw.strip().lower() in ("1", "true", "yes", "on")
    if kind is Path:
        path = Path(raw)
        return path if path.is_absolute() else ROOT / path
    return kind(raw)


@dataclass
class Settings:
    # LLM backend: "hf" runs a Hugging Face model locally with transformers; "openai" calls any
    # OpenAI-compatible /chat/completions endpoint (OpenAI, Groq, Ollama, vLLM, LM Studio, ...).
    llm_backend: str = "hf"
    llm_model: str = "Qwen/Qwen3-4B-Instruct-2507"
    llm_revision: str = "cdbee75f17c01a7cc42f958dc650907174af0554"
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_dtype: str = "bfloat16"
    # Where the hf model runs: auto (the first CUDA GPU when there is one, else the CPU), cpu, cuda or cuda:N. The run
    # header records the device the weights are actually on.
    llm_device: str = "auto"
    llm_threads: int = 0
    llm_seed: int = 121
    # Task 5(b): reuse the key/value states of the prompt prefix a call shares with the previous call of the same
    # prompt template (hf backend; llm.PrefixCache). Outputs are unchanged; Tasks 1-4 ran without it.
    llm_prefix_cache: bool = True
    llm_cache_slots: int = 4
    # Qwen3 hybrid models think in a <think> block unless told not to; ServiceMate never uses thinking (Task 5(a)).
    llm_thinking: bool = False

    temperature_nlu: float = 0.0
    temperature_plan: float = 0.0
    temperature_respond: float = 0.0
    max_tokens_nlu: int = 220
    max_tokens_plan: int = 200
    max_tokens_plan_once: int = 400
    max_tokens_respond: int = 160
    respond_repair_attempts: int = 1

    max_agent_steps: int = 8
    # "react": the ReAct loop (agent.ReActAgent); "baseline": plan once and execute without re-planning
    # (baseline.PlanOnceAgent), used for the Task 3(c) comparison.
    agent: str = "react"
    # Short-term memory (short_term.py): window | full | notes | summary. Task 4(b) compares them; notes is used.
    stm_strategy: str = "notes"
    history_window_messages: int = 6
    max_tokens_summary: int = 200
    # Long-term memory: episodes shown in a planner or small-talk prompt (all facts are always shown).
    memory_episodes_k: int = 3
    # Context budget per LLM call (context.py), of which reply_reserve_tokens stay free for the reply. When space
    # runs short, budget_cut_strategy decides what is cut (priority | in_order); context_allowance_tokens > 0 caps
    # the context parts (memory, notes, conversation, earlier results) further, to test the strategies (Task 4(e)).
    context_budget_tokens: int = 4000
    reply_reserve_tokens: int = 400
    budget_cut_strategy: str = "priority"
    context_allowance_tokens: int = 0

    fault_profile: str = "P0_clean"
    fault_seed: int = 121
    # Task 6 switches for the unreliable back-end (V14), each on in the final system:
    #   tool_retries: up to 3 attempts per call with backoff (off: 1 attempt, for the E6.2 comparison);
    #   read_back_failed_writes: after a change call fails without a reply, read the resident's records with a read
    #     tool to find out whether the write was saved (a lost acknowledgement) before telling the resident;
    #   follow_up_failed_requests: offer, in the resident's next session, to retry a request the back-end outage
    #     stopped (the own improvement).
    tool_retries: bool = True
    read_back_failed_writes: bool = True
    follow_up_failed_requests: bool = True

    log_prompts: bool = True
    data_dir: Path = ROOT / "test-data" / "data"
    tests_dir: Path = ROOT / "test-data" / "tests"
    prompts_dir: Path = ROOT / "prompts"
    runtime_dir: Path = ROOT / "runtime"
    log_path: Path = ROOT / "logs" / "servicemate.jsonl"

    @classmethod
    def from_env(cls, **overrides) -> "Settings":
        _load_dotenv()
        values = {}
        for f in fields(cls):
            raw = os.environ.get(f"SM_{f.name.upper()}")
            if raw not in (None, ""):
                kind = Path if isinstance(f.default, Path) else type(f.default)
                values[f.name] = _cast(raw, kind)
        values.update({k: v for k, v in overrides.items() if v is not None})
        return cls(**values)

    def public(self) -> dict:
        """Settings safe to log: the API key is never written anywhere."""
        out = {}
        for key, value in asdict(self).items():
            if key == "llm_api_key":
                out[key] = "set" if value else ""
            elif isinstance(value, Path):
                out[key] = value.relative_to(ROOT).as_posix() if value.is_relative_to(ROOT) else str(value)
            else:
                out[key] = value
        return out
