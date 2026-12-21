"""Groq chat client (hosted, OpenAI-compatible API). Used by the live demo only.

* Model from GROQ_MODEL (default ``openai/gpt-oss-120b``). ``GROQ_FALLBACK_MODEL`` is used
  only when the main model is unavailable (removed / not found), never to get around a
  rate limit, because the fallback model's quota may be shared with other apps.
* temperature 0, seed 7, low reasoning effort and no reasoning text for gpt-oss models,
  JSON mode when asked, an output cap and a timeout.
* The API key comes from the environment or ``st.secrets`` and never appears in an
  error message, a repr or a log line.
* Token usage and Groq's rate-limit headers of the latest call are available in
  ``last_usage`` (per thread, so concurrent Streamlit sessions do not mix them up).
"""
from __future__ import annotations

import os
import re
import sys
import threading
import time

import requests

from text2sql.llm.base import LLMError

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
DEFAULT_MODEL = "openai/gpt-oss-120b"

# Characters some models emit that break SQL or read oddly: CJK brackets, typographic
# spaces and hyphens, curly single quotes, zero-width characters.
_CLEAN = str.maketrans({
    "【": "[", "】": "]", "〔": "[", "〕": "]",
    "\u00a0": " ", "\u2002": " ", "\u2003": " ", "\u2007": " ", "\u2009": " ", "\u200a": " ", "\u202f": " ",
    "\u3000": " ",
    "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2014": "-", "\u2212": "-",
    "\u2018": "'", "\u2019": "'",
    "\u200b": None, "\u200c": None, "\u200d": None, "\u2060": None, "\ufeff": None,
})
SHORT_RETRY_MAX_S = 10.0   # a 429 with a retry-after this short is waited out once (burst limit)
_KEY_LIKE = re.compile(r"gsk_[A-Za-z0-9]+")
_MODEL_GONE = re.compile(r"decommission|not found|does not exist|no longer supported|model_not_found", re.I)


def clean_text(text: str) -> str:
    return text.translate(_CLEAN)


def resolve_api_key() -> str:
    """GROQ_API_KEY from the environment, else from Streamlit secrets (if Streamlit is running)."""
    key = (os.getenv("GROQ_API_KEY") or "").strip()
    if key or "streamlit" not in sys.modules:
        return key
    try:
        import streamlit as st
        return str(st.secrets.get("GROQ_API_KEY", "") or "").strip()
    except Exception:  # noqa: BLE001 - no secrets file / not in a Streamlit run
        return ""


def _parse_seconds(value: str | None) -> float | None:
    """Groq reset headers look like '7.66s', '2m59.56s' or '120ms'."""
    if not value:
        return None
    total, found = 0.0, False
    for number, unit in re.findall(r"([\d.]+)\s*(ms|h|m|s)", value):
        total += float(number) * {"ms": 0.001, "s": 1, "m": 60, "h": 3600}[unit]
        found = True
    if found:
        return total
    try:
        return float(value)
    except ValueError:
        return None


def _int_header(headers, name: str) -> int | None:
    try:
        return int(float(headers.get(name)))
    except (TypeError, ValueError):
        return None


class GroqLLM:
    def __init__(self, model: str = DEFAULT_MODEL, fallback_model: str = "", timeout_s: float = 30,
                 max_output_tokens: int = 1024, api_key: str | None = None, url: str = GROQ_URL):
        self.model = model or DEFAULT_MODEL
        self.fallback_model = fallback_model or ""
        self.timeout_s = timeout_s
        self.max_output_tokens = max_output_tokens
        self.url = url
        key = api_key if api_key is not None else resolve_api_key()
        self._key = lambda: key     # kept in a closure: never visible in vars(), repr or tracebacks
        self._local = threading.local()

    # never expose the key
    def __repr__(self) -> str:
        return f"GroqLLM(model={self.model!r}, fallback_model={self.fallback_model!r})"

    @property
    def name(self) -> str:
        return f"groq:{self.model}"

    @property
    def has_key(self) -> bool:
        return bool(self._key())

    @property
    def last_usage(self) -> dict | None:
        return getattr(self._local, "usage", None)

    # ------------------------------------------------------------------
    def _payload(self, model: str, system: str, user: str, json_mode: bool) -> dict:
        payload = {
            "model": model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": 0,
            "seed": 7,
            "max_completion_tokens": self.max_output_tokens,
        }
        if model.startswith("openai/gpt-oss"):
            payload["reasoning_effort"] = "low"
            payload["include_reasoning"] = False
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        return payload

    def _safe(self, text: str) -> str:
        text = _KEY_LIKE.sub("[redacted]", text or "")
        if self._key():
            text = text.replace(self._key(), "[redacted]")
        return " ".join(text.split())[:200]

    def _record(self, model: str, resp, data: dict | None) -> None:
        usage = (data or {}).get("usage") or {}
        h = resp.headers
        self._local.usage = {
            "model": model, "status": resp.status_code,
            "prompt_tokens": int(usage.get("prompt_tokens") or 0),
            "completion_tokens": int(usage.get("completion_tokens") or 0),
            "total_tokens": int(usage.get("total_tokens") or 0),
            "remaining_requests": _int_header(h, "x-ratelimit-remaining-requests"),   # per day
            "remaining_tokens": _int_header(h, "x-ratelimit-remaining-tokens"),       # per minute
            "reset_tokens_s": _parse_seconds(h.get("x-ratelimit-reset-tokens")),
        }

    def _post(self, payload: dict):
        try:
            return requests.post(self.url, json=payload, timeout=self.timeout_s,
                                 headers={"Authorization": f"Bearer {self._key()}",
                                          "Content-Type": "application/json"})
        except requests.Timeout as e:
            raise LLMError(f"Groq did not respond within {self.timeout_s:g} s; try again shortly.") from None
        except requests.RequestException as e:
            raise LLMError(f"Groq could not be reached (network error: {type(e).__name__}).") from None

    def complete(self, system: str, user: str, json_mode: bool = False) -> str:
        self._local.usage = None
        if not self._key():
            raise LLMError("Live answers are unavailable: GROQ_API_KEY is not configured.")
        model, use_json, tried_fallback, tried_plain, waited = self.model, json_mode, False, False, False
        while True:
            resp = self._post(self._payload(model, system, user, use_json))
            try:
                data = resp.json()
            except ValueError:
                data = None
            self._record(model, resp, data)
            if resp.status_code == 200:
                try:
                    content = data["choices"][0]["message"].get("content")
                except (TypeError, KeyError, IndexError):
                    raise LLMError("Unexpected response format from Groq.") from None
                if not content or not content.strip():
                    raise LLMError("Groq returned an empty answer (output limit reached); try a simpler question.")
                return clean_text(content)

            message = ""
            if isinstance(data, dict) and isinstance(data.get("error"), dict):
                message = str(data["error"].get("message") or "")
            code = resp.status_code
            if code in (404, 400) and _MODEL_GONE.search(message) and "model" in message.lower() \
                    and self.fallback_model and not tried_fallback and model != self.fallback_model:
                model, tried_fallback = self.fallback_model, True
                continue
            if code == 400 and use_json and "json" in message.lower() and not tried_plain:
                use_json, tried_plain = False, True   # the caller parses JSON leniently
                continue
            if code == 429:
                wait = _parse_seconds(resp.headers.get("retry-after"))
                if wait is not None and wait <= SHORT_RETRY_MAX_S and not waited:
                    time.sleep(wait + 0.2)
                    waited = True
                    continue
                raise LLMError("Groq rate limit reached" + (f"; retry after {wait:.0f} s." if wait else "; try again "
                                                            "in a minute."))
            if code in (401, 403):
                raise LLMError(f"Groq rejected the API key (HTTP {code}). Check GROQ_API_KEY in the app secrets.")
            if code == 413:
                raise LLMError("The request is too large for Groq's token limit (HTTP 413); try a shorter question.")
            if code >= 500:
                raise LLMError(f"Groq service error (HTTP {code}); try again shortly.")
            raise LLMError(f"Groq request failed (HTTP {code}): {self._safe(message) or 'no details'}")
