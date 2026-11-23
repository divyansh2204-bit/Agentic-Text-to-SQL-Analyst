"""Ollama chat client (local, free). Model is configurable via OLLAMA_MODEL."""
from __future__ import annotations

import requests

from text2sql.llm.base import LLMError


class OllamaLLM:
    def __init__(self, base_url: str, model: str, timeout_s: int = 120, num_ctx: int = 8192):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_s = timeout_s
        self.num_ctx = num_ctx
        self.name = f"ollama:{model}"

    def complete(self, system: str, user: str, json_mode: bool = False) -> str:
        payload = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "stream": False,
            # temperature 0 + fixed seed: as deterministic as Ollama allows.
            "options": {"temperature": 0, "seed": 7, "num_ctx": self.num_ctx},
        }
        if json_mode:
            payload["format"] = "json"
        try:
            resp = requests.post(f"{self.base_url}/api/chat", json=payload, timeout=self.timeout_s)
        except requests.RequestException as e:
            raise LLMError(f"Ollama unreachable at {self.base_url}: {e}") from e
        if resp.status_code != 200:
            raise LLMError(f"Ollama HTTP {resp.status_code}: {resp.text[:300]}")
        try:
            return resp.json()["message"]["content"]
        except (ValueError, KeyError) as e:
            raise LLMError(f"Unexpected Ollama response: {resp.text[:300]}") from e

    def health(self) -> tuple[bool, str]:
        try:
            r = requests.get(f"{self.base_url}/api/tags", timeout=5)
            models = [m["name"] for m in r.json().get("models", [])]
        except Exception as e:  # noqa: BLE001
            return False, f"Ollama not reachable: {e}"
        if self.model not in models:
            return False, f"Model {self.model!r} not pulled (available: {models}). Run: ollama pull {self.model}"
        return True, f"{self.model} available"
