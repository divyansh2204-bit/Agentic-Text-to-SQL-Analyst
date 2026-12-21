"""LLM abstraction. Every provider implements `complete(system, user, json_mode)`."""
from __future__ import annotations

from typing import Protocol, runtime_checkable


class LLMError(RuntimeError):
    """The LLM backend failed (unreachable, timeout, bad response)."""


@runtime_checkable
class LLM(Protocol):
    name: str

    def complete(self, system: str, user: str, json_mode: bool = False) -> str: ...


def make_llm(settings) -> LLM:
    provider = settings.llm_provider.lower()
    if provider == "ollama":
        from text2sql.llm.ollama import OllamaLLM
        return OllamaLLM(settings.ollama_base_url, settings.ollama_model, settings.llm_timeout_s)
    if provider == "groq":
        from text2sql.llm.groq import GroqLLM
        return GroqLLM(settings.groq_model, settings.groq_fallback_model, settings.groq_timeout_s)
    if provider == "mock":
        from text2sql.llm.mock import MockLLM
        return MockLLM()
    raise ValueError(f"Unknown LLM_PROVIDER {settings.llm_provider!r} (use 'ollama', 'groq' or 'mock')")
