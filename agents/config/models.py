"""
Model configuration and the shared LLM client.

Works with any OpenAI-compatible endpoint that serves Nemotron:
- OpenRouter (default): set OPENROUTER_API_KEY
- NVIDIA API catalog:   API_BASE_URL=https://integrate.api.nvidia.com/v1 and LLM_API_KEY=nvapi-...
- A NIM you host:       API_BASE_URL=http://localhost:8000/v1 (no key needed)
"""

from __future__ import annotations

import os
import threading

import openai

# ---------------------------------------------------------------------------
# Model names (override with env vars; see .env.example)
# ---------------------------------------------------------------------------
NEMOTRON_SUPER = os.environ.get("NEMOTRON_SUPER_MODEL", "nvidia/nemotron-3-super-120b-a12b:free")
NEMOTRON_NANO = os.environ.get("NEMOTRON_NANO_MODEL", "nvidia/nemotron-nano-9b-v2")
API_BASE_URL = os.environ.get("API_BASE_URL", "https://openrouter.ai/api/v1")

_client: openai.OpenAI | None = None
_lock = threading.Lock()


def get_client() -> openai.OpenAI:
    """Return one shared OpenAI-compatible client (connection pooling, built-in retries)."""
    global _client
    if _client is None:
        with _lock:
            if _client is None:
                api_key = os.environ.get("LLM_API_KEY") or os.environ.get("OPENROUTER_API_KEY")
                local = API_BASE_URL.startswith(("http://localhost", "http://127.0.0.1"))
                if not api_key and not local:
                    raise EnvironmentError(
                        "No API key. Set OPENROUTER_API_KEY (or LLM_API_KEY with API_BASE_URL) in .env."
                    )
                _client = openai.OpenAI(
                    api_key=api_key or "not-needed",
                    base_url=API_BASE_URL,
                    max_retries=int(os.environ.get("LLM_MAX_RETRIES", "3")),
                    timeout=float(os.environ.get("LLM_TIMEOUT_S", "120")),
                    default_headers={"HTTP-Referer": "https://lexsimple.vercel.app", "X-Title": "LexSimple"},
                )
    return _client


def call_nemotron(
    messages: list[dict],
    model: str = NEMOTRON_SUPER,
    tools: list[dict] | None = None,
    json_mode: bool = False,
    temperature: float = 0.3,
) -> openai.types.chat.ChatCompletion:
    """
    Call a Nemotron model.

    Args:
        messages:    Chat messages (system + user + assistant history).
        model:       Which Nemotron variant to use.
        tools:       Optional list of function-calling tool schemas.
        json_mode:   If True, force structured JSON output.
        temperature: Sampling temperature (lower = more deterministic).
    """
    kwargs: dict = {"model": model, "messages": messages, "temperature": temperature}
    if tools:
        kwargs["tools"] = tools
        kwargs["tool_choice"] = "auto"
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}
    return get_client().chat.completions.create(**kwargs)
