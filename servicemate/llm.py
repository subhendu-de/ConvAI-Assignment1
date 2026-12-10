"""LLM clients. All return LLMResult with token counts so each lifecycle step can be costed.

* HFLocalLLM       - Hugging Face transformers, runs locally (CPU or GPU). Token counts come from the tokenizer.
                     With a PrefixCache (Task 5(b)) only the part of a prompt that differs from the previous call of
                     the same prompt template is computed.
* OpenAICompatLLM  - any OpenAI-compatible /chat/completions endpoint. Token counts come from the API "usage".
* ScriptedLLM      - replays fixed outputs; only for unit tests, never for reported numbers.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Protocol


@dataclass
class LLMResult:
    text: str
    prompt_tokens: int
    completion_tokens: int
    latency_ms: float
    model: str
    finish_reason: str = "stop"
    # Prompt tokens whose key/value states came from the prefix cache instead of being computed (Task 5(b)).
    cached_tokens: int = 0


class LLMClient(Protocol):
    model_id: str

    def chat(self, messages: list[dict], *, temperature: float = 0.0, max_tokens: int = 256,
             json_only: bool = False) -> LLMResult: ...

    def count_tokens(self, text: str) -> int: ...

    def describe(self) -> dict: ...


def json_complete(text: str) -> bool:
    """True once the text contains one complete top-level JSON object."""
    depth, in_str, esc, started = 0, False, False, False
    for ch in text:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
            started = True
        elif ch == "}" and started:
            depth -= 1
            if depth == 0:
                return True
    return False


def common_prefix(a: list[int], b: list[int]) -> int:
    n = min(len(a), len(b))
    i = 0
    while i < n and a[i] == b[i]:
        i += 1
    return i


class PrefixCache:
    """Prompt-prefix cache for a local model (Task 5(b)): the key/value states of the tokens a call shares with the
    previous call of the same prompt template are reused instead of computed again.

    Every prompt starts with a fixed system message per step (understand, plan, respond, ...) followed by the parts
    that change. So there is one slot per system message, holding the token sequence of that template's last call
    (prompt and output) and its key/value cache. A new call reuses the longest common token prefix with its slot:
    at least the fixed instructions, often more (the calendar of the session; a planner step of the same turn shares
    everything up to its steps; a re-ask shares the whole previous prompt and reply). One token of the prompt is
    always computed, because generation needs the logits of the last prompt token. A call of another template never
    reuses or overwrites a slot (the plan and respond prompts share the system prompt, but each keeps its own slot),
    and the least recently used slot is dropped beyond max_slots. Greedy outputs are unchanged: the reused states are
    the ones the model computed for exactly the same tokens at the same positions.

    new_cache() makes an empty cache object with get_seq_length() and crop(-n) (transformers' DynamicCache)."""

    def __init__(self, new_cache, max_slots: int = 4):
        self.new_cache = new_cache
        self.max_slots = max(1, max_slots)
        self.slots: OrderedDict[str, tuple[list[int], object]] = OrderedDict()

    @staticmethod
    def key(messages: list[dict]) -> str:
        system = messages[0]["content"] if messages and messages[0].get("role") == "system" else ""
        return hashlib.sha256(system.encode("utf-8")).hexdigest()[:16]

    def take(self, key: str, ids: list[int]) -> tuple[object, int]:
        """The cache to generate this prompt with, and how many of its tokens the cache already holds."""
        slot = self.slots.pop(key, None)
        if slot is None:
            return self.new_cache(), 0
        old_ids, cache = slot
        reused = min(common_prefix(old_ids, ids), len(ids) - 1)
        if reused <= 0:
            return self.new_cache(), 0
        held = cache.get_seq_length()
        if held > reused:
            cache.crop(reused - held)
        return cache, reused

    def keep(self, key: str, ids: list[int], cache) -> None:
        """Store the sequence the cache now holds (the prompt and all output tokens but the last) as the slot."""
        self.slots[key] = (ids, cache)
        while len(self.slots) > self.max_slots:
            self.slots.popitem(last=False)


def _cpu_name() -> str:
    """The processor model, for the run header (speed and cost numbers depend on it)."""
    import platform

    try:
        if platform.system() == "Windows":
            import winreg

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
                return str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip()
        if platform.system() == "Linux":
            with open("/proc/cpuinfo", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("model name"):
                        return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor()


def resolve_device(requested: str, dtype: str, torch) -> str:
    """The device the model runs on (SM_LLM_DEVICE): 'auto' takes the first CUDA GPU when there is one, else the CPU.
    A device or dtype that cannot work is refused here, with the reason, instead of failing in the first call."""
    choice = (requested or "auto").strip().lower()
    if choice not in ("auto", "cpu", "cuda") and not re.fullmatch(r"cuda:\d+", choice):
        raise ValueError(f"SM_LLM_DEVICE must be auto, cpu, cuda or cuda:N, not '{requested}'")
    if choice == "auto":
        choice = "cuda" if torch.cuda.is_available() else "cpu"
    if choice.startswith("cuda"):
        if not torch.cuda.is_available():
            raise ValueError(f"SM_LLM_DEVICE={requested} but no CUDA GPU is available; use auto or cpu")
        index = int(choice.split(":")[1]) if ":" in choice else 0
        if index >= torch.cuda.device_count():
            raise ValueError(f"SM_LLM_DEVICE={requested} but only {torch.cuda.device_count()} CUDA GPU(s) are visible")
        if dtype == "bfloat16" and not torch.cuda.is_bf16_supported():
            raise ValueError("this GPU has no bfloat16 support; set SM_LLM_DTYPE=float16 or float32")
    elif dtype == "float16":
        raise ValueError("float16 is not supported for generation on the CPU; set SM_LLM_DTYPE=float32 or bfloat16")
    return choice


class HFLocalLLM:
    def __init__(self, model_id: str, revision: str | None = None, dtype: str = "bfloat16", threads: int = 0,
                 seed: int = 121, prefix_cache: bool = False, cache_slots: int = 4, thinking: bool = False,
                 device: str = "auto"):
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer, DynamicCache, set_seed

        if threads:
            torch.set_num_threads(threads)
        set_seed(seed)
        self.torch = torch
        self.model_id = model_id
        self.revision = revision
        self.dtype = dtype
        self.device_requested = device
        self.device = resolve_device(device, dtype, torch)
        # Qwen3 hybrid models (e.g. Qwen3-1.7B) reason in a <think> block unless the chat template is told not to;
        # templates without the switch (Qwen3-4B-Instruct-2507) ignore it.
        self.thinking = thinking
        self.tok = AutoTokenizer.from_pretrained(model_id, revision=revision)
        self.model = AutoModelForCausalLM.from_pretrained(model_id, revision=revision, dtype=getattr(torch, dtype))
        self.model.to(self.device)
        self.model.eval()
        # The cache tensors are created by generate() on the device of the inputs, so cached prefixes stay with
        # the model.
        self.prefix_cache = PrefixCache(DynamicCache, cache_slots) if prefix_cache else None

    def count_tokens(self, text: str) -> int:
        return len(self.tok.encode(text, add_special_tokens=False))

    def _stopper(self, prompt_len: int):
        from transformers import StoppingCriteria, StoppingCriteriaList

        tok, torch = self.tok, self.torch

        class JsonStop(StoppingCriteria):
            def __call__(self, input_ids, scores, **kwargs):
                done = json_complete(tok.decode(input_ids[0, prompt_len:], skip_special_tokens=True))
                return torch.full((input_ids.shape[0],), done, dtype=torch.bool, device=input_ids.device)

        return StoppingCriteriaList([JsonStop()])

    def chat(self, messages: list[dict], *, temperature: float = 0.0, max_tokens: int = 256,
             json_only: bool = False) -> LLMResult:
        prompt = self.tok.apply_chat_template(messages, tokenize=False, add_generation_prompt=True,
                                              enable_thinking=self.thinking)
        enc = self.tok(prompt, return_tensors="pt", add_special_tokens=False).to(self.device)
        prompt_len = enc["input_ids"].shape[1]
        kwargs = {"max_new_tokens": max_tokens, "pad_token_id": self.tok.eos_token_id}
        if temperature > 0:
            kwargs.update(do_sample=True, temperature=temperature, top_p=0.9)
        else:
            kwargs.update(do_sample=False, temperature=None, top_p=None, top_k=None)
        if json_only:
            kwargs["stopping_criteria"] = self._stopper(prompt_len)
        cached, slot = 0, None
        if self.prefix_cache is not None:
            slot = self.prefix_cache.key(messages)
            kwargs["cache"], cached = self.prefix_cache.take(slot, enc["input_ids"][0].tolist())
        started = time.perf_counter()
        with self.torch.inference_mode():
            out = self.model.generate(**enc, **kwargs)
        latency = round((time.perf_counter() - started) * 1000, 1)
        if slot is not None:
            cache = kwargs["cache"]
            self.prefix_cache.keep(slot, out[0, :cache.get_seq_length()].tolist(), cache)
        new = out[0, prompt_len:]
        text = self.tok.decode(new, skip_special_tokens=True).strip()
        finish = "length" if len(new) >= max_tokens and not (json_only and json_complete(text)) else "stop"
        return LLMResult(text, prompt_len, int(len(new)), latency, self.model_id, finish, cached)

    def describe(self) -> dict:
        import platform

        import transformers

        cache = (f"on: one slot per system message, longest common prefix reused, {self.prefix_cache.max_slots} "
                 f"slots" if self.prefix_cache else "off")
        # The device the weights are actually on (not merely whether a GPU exists), so benchmark rows are labelled
        # with the hardware that ran them.
        placed = next(self.model.parameters()).device
        device = str(placed) if placed.type != "cuda" else f"{placed} ({self.torch.cuda.get_device_name(placed)})"
        return {"backend": "hf-transformers", "model": self.model_id, "revision": self.revision,
                "dtype": self.dtype, "quantization": "none", "device": device,
                "device_requested": self.device_requested, "torch": self.torch.__version__,
                "transformers": transformers.__version__, "threads": self.torch.get_num_threads(),
                "decoding": "greedy when temperature is 0", "batch_size": 1, "prefix_cache": cache,
                "thinking": self.thinking, "machine": platform.platform(), "cpu": _cpu_name()}


class OpenAICompatLLM:
    def __init__(self, model_id: str, base_url: str, api_key: str = "", timeout: float = 120.0):
        import requests

        self.requests = requests
        self.model_id = model_id
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    def count_tokens(self, text: str) -> int:
        # Approximation used only for prompt-part shares; billed counts come from the API's "usage" field.
        return max(1, round(len(text) / 4))

    def chat(self, messages: list[dict], *, temperature: float = 0.0, max_tokens: int = 256,
             json_only: bool = False) -> LLMResult:
        body = {"model": self.model_id, "messages": messages, "temperature": temperature, "max_tokens": max_tokens}
        if json_only:
            body["response_format"] = {"type": "json_object"}
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        started = time.perf_counter()
        resp = self.requests.post(f"{self.base_url}/chat/completions", json=body, headers=headers,
                                  timeout=self.timeout)
        resp.raise_for_status()
        data = resp.json()
        usage = data.get("usage") or {}
        choice = data["choices"][0]
        cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
        return LLMResult(choice["message"]["content"].strip(), usage.get("prompt_tokens", 0),
                         usage.get("completion_tokens", 0), round((time.perf_counter() - started) * 1000, 1),
                         data.get("model", self.model_id), choice.get("finish_reason", "stop"), cached)

    def describe(self) -> dict:
        return {"backend": "openai-compatible", "model": self.model_id, "base_url": self.base_url}


class ScriptedLLM:
    """Test double: returns queued outputs in order and counts tokens by whitespace."""

    def __init__(self, outputs: list[str | dict], model_id: str = "scripted"):
        self.outputs = [o if isinstance(o, str) else json.dumps(o) for o in outputs]
        self.model_id = model_id
        self.calls: list[list[dict]] = []

    def count_tokens(self, text: str) -> int:
        return len(text.split())

    def chat(self, messages: list[dict], *, temperature: float = 0.0, max_tokens: int = 256,
             json_only: bool = False) -> LLMResult:
        self.calls.append(messages)
        if not self.outputs:
            raise AssertionError("ScriptedLLM ran out of outputs")
        text = self.outputs.pop(0)
        prompt = sum(self.count_tokens(m["content"]) for m in messages)
        return LLMResult(text, prompt, self.count_tokens(text), 0.0, self.model_id)

    def describe(self) -> dict:
        return {"backend": "scripted", "model": self.model_id}


def make_llm(settings) -> LLMClient:
    if settings.llm_backend == "hf":
        return HFLocalLLM(settings.llm_model, settings.llm_revision or None, settings.llm_dtype,
                          settings.llm_threads, settings.llm_seed, settings.llm_prefix_cache, settings.llm_cache_slots,
                          settings.llm_thinking, settings.llm_device)
    if settings.llm_backend == "openai":
        return OpenAICompatLLM(settings.llm_model, settings.llm_base_url, settings.llm_api_key)
    raise ValueError(f"unknown SM_LLM_BACKEND '{settings.llm_backend}' (use 'hf' or 'openai')")
