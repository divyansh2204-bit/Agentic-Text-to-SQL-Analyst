"""Shared request/token budget for the live demo (one Groq free-plan key for every visitor).

Two layers:

* ``Budget.question_status()`` - checked before a question starts: refuses when the UTC-day
  budget cannot cover a worst-case question, or asks the visitor to wait when the rolling
  minute is full. Gives a wait time and a remaining-questions estimate.
* ``PacedLLM`` - wraps the LLM. Before every call it reserves the call's estimated tokens
  (sleeping briefly if the rolling minute needs room); afterwards it replaces the estimate
  with the tokens Groq reported and syncs Groq's rate-limit headers, so requests made by
  other processes on the same key (e.g. a benchmark run) are taken into account.

The budget lives in process memory (``st.cache_resource``) and restarts with the app;
Groq's own limits remain the final guard and a 429 is shown as a friendly message.
"""
from __future__ import annotations

import datetime as dt
import threading
import time
from dataclasses import dataclass, field

from text2sql.llm.base import LLMError

CHARS_PER_TOKEN = 3.0          # conservative for English + SQL
OUTPUT_TOKENS_ESTIMATE = 400   # per call, before the real number is known


@dataclass(frozen=True)
class Limits:
    tokens_per_minute: int = 7_000       # Groq free plan: 8K TPM per model
    tokens_per_day: int = 180_000        # Groq free plan: 200K TPD per model
    requests_per_day: int = 90           # Groq free plan: 100 RPD per model
    requests_per_minute: int = 8         # Groq free plan: 10 RPM per model
    groq_requests_per_day: int = 100     # used to read x-ratelimit-remaining-requests
    question_tokens: int = 3_500         # typical answered question (3 calls)
    question_requests: int = 3
    worst_question_tokens: int = 7_000   # 2 SQL attempts + interpret + explain
    worst_question_requests: int = 4
    max_wait_s: float = 45.0             # longest a single call may wait for the rolling minute


class BudgetExceeded(LLMError):
    """Raised instead of calling the model when the shared budget has no room."""


@dataclass
class QuestionStatus:
    ok: bool
    wait_s: float = 0.0
    reason: str = ""                     # "", "minute", "day"
    message: str = ""
    questions_left: int = 0
    resets_in_s: float = 0.0


@dataclass
class _Entry:
    t: float
    tokens: int
    requests: int = 1


def estimate_tokens(*texts: str) -> int:
    return int(sum(len(t or "") for t in texts) / CHARS_PER_TOKEN) + OUTPUT_TOKENS_ESTIMATE


def _fmt_duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    h, m = divmod(seconds // 60, 60)
    return f"{h} h {m} min" if h else f"{m} min" if m else f"{seconds} s"


@dataclass
class Budget:
    limits: Limits = field(default_factory=Limits)
    clock: callable = time.time
    sleep: callable = time.sleep

    def __post_init__(self) -> None:
        self._lock = threading.Lock()
        self._minute: list[_Entry] = []
        self._day = None
        self.day_tokens = 0
        self.day_requests = 0
        self._groq_day_used: int | None = None      # from x-ratelimit-remaining-requests
        self._groq_tpm_block_until = 0.0            # from x-ratelimit-remaining/reset-tokens

    # ------------------------------------------------------------------
    def _roll(self, now: float) -> None:
        day = dt.datetime.fromtimestamp(now, dt.timezone.utc).date()
        if day != self._day:
            self._day, self.day_tokens, self.day_requests, self._groq_day_used = day, 0, 0, None
        self._minute = [e for e in self._minute if now - e.t < 60]

    def _requests_used_today(self) -> int:
        return max(self.day_requests, self._groq_day_used or 0)

    def _seconds_to_utc_midnight(self, now: float) -> float:
        d = dt.datetime.fromtimestamp(now, dt.timezone.utc)
        midnight = dt.datetime.combine(d.date() + dt.timedelta(days=1), dt.time(0), dt.timezone.utc)
        return (midnight - d).total_seconds()

    def _minute_wait(self, tokens: int, requests: int, now: float) -> float:
        """Seconds until the rolling minute has room for `tokens` and `requests`."""
        lim = self.limits
        used_t = sum(e.tokens for e in self._minute)
        used_r = sum(e.requests for e in self._minute)
        wait = max(0.0, self._groq_tpm_block_until - now)
        if used_t + tokens <= lim.tokens_per_minute and used_r + requests <= lim.requests_per_minute:
            return wait
        for e in sorted(self._minute, key=lambda e: e.t):
            used_t -= e.tokens
            used_r -= e.requests
            if used_t + tokens <= lim.tokens_per_minute and used_r + requests <= lim.requests_per_minute:
                return max(wait, e.t + 60 - now)
        return max(wait, 60.0)   # the request alone is larger than a minute's budget

    def questions_left(self) -> int:
        lim = self.limits
        return max(0, min((lim.requests_per_day - self._requests_used_today()) // lim.question_requests,
                          (lim.tokens_per_day - self.day_tokens) // lim.question_tokens))

    # ------------------------------------------------------------------
    def question_status(self) -> QuestionStatus:
        lim = self.limits
        with self._lock:
            now = self.clock()
            self._roll(now)
            resets = self._seconds_to_utc_midnight(now)
            if (self._requests_used_today() + lim.worst_question_requests > lim.requests_per_day
                    or self.day_tokens + lim.worst_question_tokens > lim.tokens_per_day):
                return QuestionStatus(
                    False, reason="day", resets_in_s=resets, questions_left=0,
                    message=("The live demo has used today's shared model budget. It resets at 00:00 UTC "
                             f"(in {_fmt_duration(resets)}). The recorded benchmark is still available."))
            wait = self._minute_wait(lim.question_tokens, lim.question_requests, now)
            left = self.questions_left()
            if wait > 0:
                return QuestionStatus(
                    False, wait_s=wait, reason="minute", resets_in_s=resets, questions_left=left,
                    message=(f"The live demo is busy (shared per-minute model limit). Please try again in about "
                             f"{int(wait) + 1} s. About {left} live questions remain today."))
            return QuestionStatus(True, resets_in_s=resets, questions_left=left)

    def reserve(self, tokens: int) -> _Entry:
        """Reserve one request; waits up to max_wait_s for the rolling minute."""
        lim = self.limits
        while True:
            with self._lock:
                now = self.clock()
                self._roll(now)
                if self._requests_used_today() + 1 > lim.requests_per_day or \
                        self.day_tokens + tokens > lim.tokens_per_day:
                    raise BudgetExceeded("The live demo has used today's shared model budget "
                                         "(resets at 00:00 UTC).")
                wait = self._minute_wait(tokens, 1, now)
                if wait <= 0:
                    entry = _Entry(now, tokens)
                    self._minute.append(entry)
                    self.day_tokens += tokens
                    self.day_requests += 1
                    return entry
            if wait > lim.max_wait_s:
                raise BudgetExceeded(f"The live demo is at its shared per-minute model limit; try again in about "
                                     f"{int(wait) + 1} s.")
            self.sleep(min(wait, lim.max_wait_s) + 0.05)

    def settle(self, entry: _Entry, usage: dict | None) -> None:
        """Replace the reserved estimate with what Groq reported; sync rate-limit headers."""
        if not usage:
            return
        with self._lock:
            actual = int(usage.get("total_tokens") or 0)
            if usage.get("status") == 200 and actual:
                delta = actual - entry.tokens
                entry.tokens = actual
                self.day_tokens += delta
            elif usage.get("status") not in (200, None):
                self.day_tokens -= entry.tokens   # rejected requests use no tokens
                entry.tokens = 0
            remaining = usage.get("remaining_requests")
            if remaining is not None:
                self._groq_day_used = max(self._groq_day_used or 0, self.limits.groq_requests_per_day - remaining)
            rem_tokens, reset = usage.get("remaining_tokens"), usage.get("reset_tokens_s")
            if rem_tokens is not None and reset and rem_tokens < OUTPUT_TOKENS_ESTIMATE * 4:
                self._groq_tpm_block_until = max(self._groq_tpm_block_until, self.clock() + reset)

    def snapshot(self) -> dict:
        with self._lock:
            now = self.clock()
            self._roll(now)
            return {"day_tokens": self.day_tokens, "day_requests": self._requests_used_today(),
                    "minute_tokens": sum(e.tokens for e in self._minute),
                    "questions_left": self.questions_left(),
                    "resets_in_s": self._seconds_to_utc_midnight(now)}


class PacedLLM:
    """LLM wrapper that books every call against a shared Budget."""

    def __init__(self, inner, budget: Budget):
        self.inner = inner
        self.budget = budget
        self.calls = 0
        self.tokens = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.errors = 0              # LLMError raised by the model call (rate limit, timeout, ...)
        self.last_error = ""

    @property
    def name(self) -> str:
        return self.inner.name

    def complete(self, system: str, user: str, json_mode: bool = False) -> str:
        try:
            entry = self.budget.reserve(estimate_tokens(system, user))
        except LLMError as e:
            self.errors += 1
            self.last_error = str(e)
            raise
        try:
            return self.inner.complete(system, user, json_mode=json_mode)
        except LLMError as e:
            self.errors += 1
            self.last_error = str(e)
            raise
        finally:
            usage = getattr(self.inner, "last_usage", None)
            self.budget.settle(entry, usage)
            self.calls += 1
            self.tokens += entry.tokens
            if usage:
                self.prompt_tokens += int(usage.get("prompt_tokens") or 0)
                self.completion_tokens += int(usage.get("completion_tokens") or 0)
