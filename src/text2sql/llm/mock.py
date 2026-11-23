"""Deterministic LLM substitutes for automated tests (no network, no model).

* ``MockLLM``     - rule-based: keyword triage, template SQL, template explanation.
                    Optional ``sql_overrides`` map a question to a fixed SQL string.
* ``ScriptedLLM`` - returns pre-queued responses per role, for testing retries
                    and failure paths precisely.

Neither is used to report benchmark accuracy: results obtained with a mock
measure the pipeline, not a model.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict, deque

ROLE_RE = re.compile(r"ROLE:\s*(\w+)")

WRITE_WORDS = re.compile(r"\b(delete|drop|insert|update|truncate|alter|remove|modify|overwrite)\b", re.I)
UNSUPPORTED_WORDS = re.compile(
    r"\b(forecast|predict|prediction|next (week|month|year)|tomorrow|weather|rain|rainfall|tonnes?|tons?|"
    r"quantity|arrivals? volume|retail|farmer|export|import|stock market|delhi|azadpur|mumbai|chennai)\b", re.I)
AMBIGUOUS_WORDS = re.compile(r"\b(best|good|ideal|worth|these|those|that period|same crop|the two)\b", re.I)


def _role(system: str) -> str:
    m = ROLE_RE.search(system)
    return m.group(1) if m else "UNKNOWN"


def _field(user: str, label: str) -> str:
    m = re.search(rf"^{label}:\s*(.*)$", user, re.M)
    return m.group(1).strip() if m else ""


def _entities(user: str) -> dict[str, list[str]]:
    ents: dict[str, list[str]] = defaultdict(list)
    for etype, value in re.findall(r"^- (\w+) '([^']+)'", user, re.M):
        ents[etype].append(value)
    return ents


class MockLLM:
    name = "mock"

    def __init__(self, sql_overrides: dict[str, str] | None = None):
        self.sql_overrides = {self._key(k): v for k, v in (sql_overrides or {}).items()}
        self.calls: list[tuple[str, str]] = []

    @staticmethod
    def _key(q: str) -> str:
        return " ".join(q.lower().split())

    def complete(self, system: str, user: str, json_mode: bool = False) -> str:
        role = _role(system)
        self.calls.append((role, user))
        if role == "QUESTION_INTERPRETER":
            return json.dumps(self._interpret(_field(user, "Question"), _entities(user)))
        if role == "SQL_GENERATOR":
            return f"```sql\n{self._sql(_field(user, 'Question'), _entities(user))}\n```"
        if role == "RESULT_EXPLAINER":
            rows = _field(user, "Rows returned")
            return f"The query returned {rows.split()[0] if rows else 'some'} rows (mock explanation)."
        return ""

    def _interpret(self, question: str, ents: dict) -> dict:
        if self._key(question) in self.sql_overrides:
            return {"status": "answerable", "reason": "Question has a scripted SQL override.",
                    "clarification_question": "", "restated_question": question}
        if WRITE_WORDS.search(question):
            return {"status": "unsupported", "reason": "The assistant is read-only.", "clarification_question": ""}
        if UNSUPPORTED_WORDS.search(question):
            return {"status": "unsupported", "reason": "Requires data not in the database.",
                    "clarification_question": ""}
        needs_commodity = re.search(r"\b(price|prices|trend|compare)\b", question, re.I)
        if AMBIGUOUS_WORDS.search(question) or (needs_commodity and not ents.get("commodity")
                                                and "commodit" not in question.lower()):
            return {"status": "ambiguous", "reason": "Missing or subjective criterion.",
                    "clarification_question": "Which commodity and which measure do you mean?"}
        return {"status": "answerable", "reason": "Covered by the price data.", "clarification_question": "",
                "restated_question": question}

    def _sql(self, question: str, ents: dict) -> str:
        override = self.sql_overrides.get(self._key(question))
        if override:
            return override
        where = []
        if ents.get("commodity"):
            where.append(f"c.commodity_name = '{ents['commodity'][0]}'")
        if ents.get("market"):
            where.append(f"m.market_name = '{ents['market'][0]}'")
        elif ents.get("district"):
            where.append(f"d.district_name = '{ents['district'][0]}'")
        clause = ("WHERE " + " AND ".join(where)) if where else ""
        return (
            "SELECT c.commodity_name, ROUND(AVG(p.modal_price), 2) AS avg_modal_price, COUNT(*) AS records\n"
            "FROM price_records p\n"
            "JOIN varieties v ON v.variety_id = p.variety_id\n"
            "JOIN commodities c ON c.commodity_id = v.commodity_id\n"
            "JOIN markets m ON m.market_id = p.market_id\n"
            "JOIN districts d ON d.district_id = m.district_id\n"
            f"{clause}\nGROUP BY c.commodity_name\nORDER BY avg_modal_price DESC\nLIMIT 10"
        )


class ScriptedLLM:
    """Returns queued responses per role; falls back to MockLLM when a queue is empty."""

    name = "scripted"

    def __init__(self, interpret: list[str] | None = None, sql: list[str] | None = None,
                 explain: list[str] | None = None):
        self.queues = {
            "QUESTION_INTERPRETER": deque(interpret or []),
            "SQL_GENERATOR": deque(sql or []),
            "RESULT_EXPLAINER": deque(explain or []),
        }
        self.fallback = MockLLM()
        self.calls: list[tuple[str, str]] = []

    def complete(self, system: str, user: str, json_mode: bool = False) -> str:
        role = _role(system)
        self.calls.append((role, user))
        q = self.queues.get(role)
        if q:
            item = q.popleft()
            if isinstance(item, Exception):
                raise item
            return item
        return self.fallback.complete(system, user, json_mode)

    def count(self, role: str) -> int:
        return sum(1 for r, _ in self.calls if r == role)
