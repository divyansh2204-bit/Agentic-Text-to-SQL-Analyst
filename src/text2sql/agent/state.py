"""Workflow state shared by all LangGraph nodes."""
from __future__ import annotations

from typing import Any, TypedDict


class AgentState(TypedDict, total=False):
    # input
    question: str
    # interpretation
    interpretation: dict[str, Any]       # status, reason, clarification_question, restated_question, source
    entities: list[dict[str, Any]]       # EntityMatch dicts
    # retrieval
    schema_context: list[dict[str, Any]]  # retrieved schema docs (id, title, text, distance)
    examples: list[dict[str, Any]]        # retrieved reference queries
    # generation / validation / execution
    attempts: int                         # SQL generation attempts so far (max = settings.max_attempts)
    sql: str | None                       # raw SQL from the model (latest attempt)
    safe_sql: str | None                  # validated + LIMIT-enforced SQL actually executed
    validation: dict[str, Any]
    execution: dict[str, Any]             # ok, row_count, truncated, elapsed_ms, error, error_code
    result: Any                           # pandas DataFrame of the latest successful execution
    verification: dict[str, Any]          # ok, issues, warnings
    last_error: dict[str, Any] | None     # stage, category, message, code, retryable
    error_history: list[dict[str, Any]]   # one entry per failed attempt
    feedback: str                         # error analysis text fed to the next generation
    # output
    final: dict[str, Any]                 # status, message, explanation, chart, ...
    trace: list[dict[str, Any]]           # node-by-node log (name, ms, note)
