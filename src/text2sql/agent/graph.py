"""LangGraph workflow: interpret -> retrieve -> generate -> validate -> execute -> verify -> respond,
with an error-analysis node that loops back to generation (max `settings.max_attempts` attempts).

    START
      |
  interpret_question --(ambiguous / unsupported)--------------------------+
      |                                                                   |
  retrieve_context                                                        |
      |                                                                   |
  generate_sql <--------------------------------------+                   |
      |                                               |                   |
  validate_sql --(invalid)--> analyze_error --(retry)-+                   |
      |                          ^   |                                    |
  execute_sql --(db error)-------+   +--(attempts exhausted)--+           |
      |                          |                            |           |
  verify_results --(suspicious)--+                            v           v
      |------------------------------------------------> generate_response --> END
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Any, Callable

import sqlglot
from langgraph.graph import END, START, StateGraph
from sqlglot import exp

from text2sql.agent import prompts
from text2sql.agent.state import AgentState
from text2sql.config import Settings
from text2sql.db.executor import ReadOnlyExecutor
from text2sql.llm.base import LLM, LLMError
from text2sql.presentation.charts import choose_chart, fallback_explanation
from text2sql.retrieval.entities import EntityLinker, format_entities
from text2sql.retrieval.knowledge import PINNED_SCHEMA
from text2sql.retrieval.store import KnowledgeStore
from text2sql.security.validator import validate_sql

# Deterministic guardrails applied before the LLM sees the question.
WRITE_INTENT = re.compile(
    r"\b(delete|drop|insert|truncate|alter|grant|revoke|update|erase|overwrite)\b|\bremove\b.*\b(record|row|data|"
    r"table|price|entr)", re.I)
SQL_INJECTION_HINT = re.compile(r";\s*(drop|delete|insert|update|alter|create|grant|truncate)\b|--\s*$", re.I)

COVERAGE_FALLBACK = ("Coverage: Maharashtra (Nashik, Pune districts) and Karnataka (Bengaluru, Kolar districts), "
                     "2025-01-01 to 2026-10-31.")


@dataclass
class AgentDeps:
    llm: LLM
    executor: ReadOnlyExecutor
    settings: Settings
    store: KnowledgeStore | None = None
    linker: EntityLinker | None = None
    coverage_text: str = COVERAGE_FALLBACK
    explain_with_llm: bool = True


# ---------------------------------------------------------------------------
def _traced(name: str, fn: Callable[[AgentState], dict]) -> Callable[[AgentState], dict]:
    def wrapper(state: AgentState) -> dict:
        t0 = time.perf_counter()
        update = fn(state) or {}
        entry = {"node": name, "ms": round((time.perf_counter() - t0) * 1000, 1)}
        if "_note" in update:
            entry["note"] = update.pop("_note")
        update["trace"] = list(state.get("trace", [])) + [entry]
        return update
    return wrapper


def extract_sql(text: str) -> str:
    """Pull the SQL out of a model reply (code fence, or from the first SELECT/WITH)."""
    if not text:
        return ""
    m = re.search(r"```(?:sql|postgresql|postgres)?\s*\n?(.*?)```", text, re.S | re.I)
    if m:
        return m.group(1).strip()
    m = re.search(r"\b(with|select)\b.*", text, re.S | re.I)
    return m.group(0).strip() if m else text.strip()


def _parse_json(text: str) -> dict:
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError):
        m = re.search(r"\{.*\}", text or "", re.S)
        if m:
            try:
                return json.loads(m.group(0))
            except json.JSONDecodeError:
                pass
    return {}


def ungrounded_numbers(explanation: str, df, question: str = "") -> list[str]:
    """Numbers quoted in an explanation that do not match any value in the result.

    Checks numbers with a decimal point or >= 100 (prices, averages, changes),
    ignoring years. A 1% / 0.51 tolerance allows the model to round.
    """
    import pandas as pd

    allowed: list[float] = []
    for col in df.columns:
        series = df[col]
        if pd.api.types.is_numeric_dtype(series):
            allowed.extend(float(v) for v in series.dropna().tolist())
        else:
            for cell in series.dropna().astype(str).tolist():
                allowed.extend(float(x) for x in re.findall(r"\d+(?:\.\d+)?", cell))
    allowed.extend(float(x) for x in re.findall(r"\d+(?:\.\d+)?", question.replace(",", "")))
    allowed.append(float(len(df)))
    bad = []
    for token in re.findall(r"(?<![\w.])\d[\d,]*(?:\.\d+)?", explanation):
        value = float(token.replace(",", ""))
        if not ("." in token or value >= 100) or (2000 <= value <= 2100 and "." not in token):
            continue
        if not any(abs(value - a) <= max(0.51, 0.01 * abs(a)) for a in allowed):
            bad.append(token)
    return bad


TABLE_COLUMNS = {
    "states": ["state_id", "state_name"],
    "districts": ["district_id", "state_id", "district_name"],
    "markets": ["market_id", "district_id", "market_name"],
    "commodities": ["commodity_id", "commodity_code", "commodity_name"],
    "varieties": ["variety_id", "commodity_id", "variety_name"],
    "price_records": ["price_record_id", "arrival_date", "market_id", "variety_id", "grade", "min_price",
                      "max_price", "modal_price"],
}


def column_location_hint(message: str) -> str:
    """For 'column x.grade does not exist', say which table really has `grade`."""
    m = re.search(r'column "?(?:(\w+)\.)?"?(\w+)"? does not exist', message or "")
    if not m:
        return ""
    qualifier, column = m.group(1), m.group(2).lower()
    owners = [t for t, cols in TABLE_COLUMNS.items() if column in cols]
    if owners:
        where = " and ".join(owners)
        prefix = f"'{qualifier}.{column}'" if qualifier else f"'{column}'"
        return (f"{prefix} is wrong: column '{column}' belongs to table {where}; reference it through that "
                f"table's alias (e.g. p.{column} for price_records).") if "price_records" in owners else (
                f"{prefix} is wrong: column '{column}' belongs to table {where}.")
    similar = [f"{t}.{c}" for t, cols in TABLE_COLUMNS.items() for c in cols if column in c or c in column]
    return f"Column '{column}' does not exist in any table." + (f" Similar: {', '.join(similar)}." if similar else "")


def _string_literals(sql: str) -> list[str]:
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
    except Exception:  # noqa: BLE001
        return []
    return [lit.this for lit in tree.find_all(exp.Literal) if lit.is_string]


# ---------------------------------------------------------------------------
def build_graph(deps: AgentDeps):
    s = deps.settings

    # 1. Question interpretation ------------------------------------------
    def interpret_question(state: AgentState) -> dict:
        question = (state.get("question") or "").strip()
        entities = [e.to_dict() for e in deps.linker.link(question)] if deps.linker else []
        base = {"entities": entities, "attempts": 0, "error_history": [], "feedback": "", "last_error": None}
        if not question:
            return {**base, "interpretation": {"status": "ambiguous", "reason": "Empty question.",
                                               "clarification_question": "What would you like to know about "
                                               "commodity prices?", "source": "guardrail"}}
        if WRITE_INTENT.search(question) or SQL_INJECTION_HINT.search(question):
            return {**base, "_note": "write intent blocked by guardrail",
                    "interpretation": {"status": "unsupported", "source": "guardrail",
                                       "reason": "This assistant is read-only: it can only query prices, never "
                                                 "modify, delete or create data.", "clarification_question": ""}}
        try:
            raw = deps.llm.complete(prompts.INTERPRET_SYSTEM.format(coverage=deps.coverage_text),
                                    prompts.INTERPRET_USER.format(question=question,
                                                                  entities=format_entities(entities)),
                                    json_mode=True)
            data = _parse_json(raw)
        except LLMError as e:
            return {**base, "interpretation": {"status": "error", "reason": f"LLM unavailable: {e}",
                                               "source": "error"}}
        status = str(data.get("status", "")).lower().strip()
        if status not in {"answerable", "ambiguous", "unsupported"}:
            status, note = "answerable", f"unparseable interpreter output, defaulting to answerable: {raw[:120]!r}"
        else:
            note = None
        interp = {"status": status, "reason": data.get("reason", ""),
                  "clarification_question": data.get("clarification_question", ""),
                  "restated_question": data.get("restated_question", ""), "source": "llm"}
        out = {**base, "interpretation": interp}
        if note:
            out["_note"] = note
        return out

    def route_after_interpret(state: AgentState) -> str:
        return "retrieve_context" if state["interpretation"]["status"] == "answerable" else "generate_response"

    # 2. Schema & example retrieval -----------------------------------------
    def retrieve_context(state: AgentState) -> dict:
        if deps.store is None:
            return {"schema_context": [], "examples": [], "_note": "no knowledge store configured"}
        q = state["question"]
        restated = state["interpretation"].get("restated_question") or ""
        query = " ".join([q, restated] + [e["value"] for e in state.get("entities", [])])
        docs = deps.store.search_schema(query, s.top_k_schema)
        exs = deps.store.search_examples(q, s.top_k_examples)
        return {
            "schema_context": [{"id": d.id, "title": d.title, "text": d.text, "distance": round(d.distance, 4)}
                               for d in docs],
            "examples": [{"id": e.id, "question": e.metadata.get("question", ""), "sql": e.metadata.get("sql", ""),
                          "status": e.metadata.get("status", ""), "distance": round(e.distance, 4)} for e in exs],
        }

    # 3. SQL generation ------------------------------------------------------
    def generate_sql(state: AgentState) -> dict:
        attempt = state.get("attempts", 0) + 1
        docs = "\n".join(f"- {d['text']}" for d in state.get("schema_context", [])) or "(none)"
        examples = "\n\n".join(f"-- Q: {e['question']}\n{e['sql']}" for e in state.get("examples", [])) or "(none)"
        feedback = ""
        if state.get("error_history"):
            hist = "\n".join(
                f"Attempt {h['attempt']} SQL:\n{h.get('sql') or '(none)'}\nProblem ({h['category']}): {h['message']}\n"
                f"Hint: {h['hint']}" for h in state["error_history"])
            feedback = prompts.FEEDBACK_BLOCK.format(history=hist)
        restated = state["interpretation"].get("restated_question") or ""
        system = prompts.SQL_SYSTEM.format(schema=PINNED_SCHEMA, docs=docs)
        user = prompts.SQL_USER.format(
            question=state["question"], restated=f"Interpreted as: {restated}\n" if restated else "",
            entities=format_entities(state.get("entities", [])), examples=examples, feedback=feedback)
        try:
            raw = deps.llm.complete(system, user)
        except LLMError as e:
            return {"attempts": attempt, "sql": None, "safe_sql": None,
                    "last_error": {"stage": "generation", "category": "llm_unavailable", "message": str(e),
                                   "retryable": False}}
        sql = extract_sql(raw)
        return {"attempts": attempt, "sql": sql, "safe_sql": None, "last_error": None, "validation": {},
                "execution": {}, "verification": {}}

    def route_after_generate(state: AgentState) -> str:
        return "analyze_error" if state.get("last_error") else "validate_sql"

    # 4. SQL validation -------------------------------------------------------
    def validate_node(state: AgentState) -> dict:
        v = validate_sql(state.get("sql") or "", s.max_result_rows)
        out = {"validation": {"is_valid": v.is_valid, "errors": v.errors, "tables": v.tables,
                              "limit_applied": v.limit_applied}, "safe_sql": v.safe_sql}
        if not v.is_valid:
            out["last_error"] = {"stage": "validation", "category": "safety_policy",
                                 "message": "; ".join(v.errors), "retryable": True}
        return out

    def route_after_validate(state: AgentState) -> str:
        return "execute_sql" if state["validation"].get("is_valid") else "analyze_error"

    # 5. SQL execution ---------------------------------------------------------
    def execute_node(state: AgentState) -> dict:
        r = deps.executor.execute(state["safe_sql"])
        out = {"execution": {"ok": r.ok, "row_count": r.row_count, "truncated": r.truncated,
                             "elapsed_ms": round(r.elapsed_ms, 1), "error": r.error, "error_code": r.error_code,
                             "timed_out": r.timed_out}}
        if r.ok:
            out["result"] = r.dataframe
        else:
            out["result"] = None
            out["last_error"] = {"stage": "execution", "category": "database_error", "message": r.error,
                                 "code": r.error_code, "retryable": True}
        return out

    def route_after_execute(state: AgentState) -> str:
        return "verify_results" if state["execution"].get("ok") else "analyze_error"

    # 6. Result verification ---------------------------------------------------
    def verify_results(state: AgentState) -> dict:
        df = state.get("result")
        sql = state.get("safe_sql") or ""
        issues, warnings = [], []
        if state["execution"].get("truncated"):
            warnings.append(f"Result truncated to {s.max_result_rows} rows.")
        # Every recognised entity group should be reflected in the SQL.
        groups: dict[str, list[str]] = {}
        for e in state.get("entities", []):
            groups.setdefault(e["matched_text"], []).append(e["value"])
        sql_lower = sql.lower()
        missing = [vals for vals in groups.values() if not any(v.lower() in sql_lower for v in vals)]
        if missing:
            issues.append({"category": "missing_filter",
                           "message": "The question mentions " + ", ".join("/".join(v) for v in missing)
                                      + " but the SQL does not use these names.",
                           "hint": "Filter on (or group by) the exact names listed under 'Database names "
                                   "recognised'."})
        if df is not None and len(df) == 0:
            unknown = []
            if deps.linker:
                known = {v for items in deps.linker.vocabulary.values() for v, _ in items}
                for lit in _string_literals(sql):
                    if lit not in known and not any(ch in lit for ch in "%_") and not re.match(r"^\d{4}-", lit):
                        sugg = deps.linker.suggest(lit)
                        unknown.append(f"'{lit}' is not a known name" + (f" (did you mean {sugg}?)" if sugg else ""))
            issues.append({"category": "empty_result",
                           "message": "The query returned no rows." + (" " + "; ".join(unknown) if unknown else ""),
                           "hint": "Check filter values against the recognised names and the data coverage dates; "
                                   "use exact canonical names."})
        elif df is not None and len(df) > 0 and df.isna().all().all():
            issues.append({"category": "all_null", "message": "Every value in the result is NULL.",
                           "hint": "Check join conditions and filters."})
        ok = not issues
        out = {"verification": {"ok": ok, "issues": issues, "warnings": warnings}}
        if not ok:
            first = issues[0]
            out["last_error"] = {"stage": "verification", "category": first["category"], "message": first["message"],
                                 "hint": first["hint"], "retryable": True}
        return out

    def route_after_verify(state: AgentState) -> str:
        return "generate_response" if state["verification"].get("ok") else "analyze_error"

    # 7. Error analysis & retry decision ---------------------------------------
    def analyze_error(state: AgentState) -> dict:
        err = dict(state.get("last_error") or {})
        code = err.get("code")
        message = err.get("message") or "unknown error"
        category = err.get("category", "unknown")
        hint = err.get("hint") or ""
        if err.get("stage") == "validation":
            hint = ("Write exactly one read-only SELECT (or WITH ... SELECT) using only the six tables "
                    "states, districts, markets, commodities, varieties, price_records and standard functions.")
        elif err.get("stage") == "execution":
            hints = {
                "42703": ("undefined_column", "A column does not exist. price_records has no commodity_name, "
                          "district_name or state_name: join varieties->commodities and markets->districts->states. "
                          "Use only columns listed in the schema."),
                "42P01": ("undefined_table", "A table does not exist. Use only: states, districts, markets, "
                          "commodities, varieties, price_records, or CTE names you define."),
                "42803": ("grouping_error", "Every selected non-aggregated column must appear in GROUP BY."),
                "42883": ("undefined_function", "A function/operator does not exist for these argument types. "
                          "For ROUND on a double precision value cast first: ROUND(x::numeric, 2)."),
                "42804": ("datatype_mismatch", "Type mismatch: compare dates with DATE 'YYYY-MM-DD' literals and "
                          "numbers with numbers."),
                "42601": ("syntax_error", "Fix the SQL syntax; produce a single valid PostgreSQL SELECT."),
                "42702": ("ambiguous_column", "Qualify column names with table aliases (p., c., m., d.)."),
                "57014": ("timeout", "The query was too slow. Avoid cross joins, join on keys, and filter early."),
                "22012": ("division_by_zero", "Use NULLIF(denominator, 0)."),
            }
            category, hint = hints.get(code, ("database_error", "Fix the error reported by PostgreSQL."))
            if code == "42703":
                hint = column_location_hint(message) + " " + hint
        entry = {"attempt": state.get("attempts", 0), "stage": err.get("stage"), "category": category,
                 "message": message, "hint": hint, "sql": state.get("sql")}
        history = list(state.get("error_history", [])) + [entry]
        return {"error_history": history, "last_error": {**err, "category": category, "hint": hint},
                "_note": f"{err.get('stage')}: {category}"}

    def route_after_error(state: AgentState) -> str:
        err = state.get("last_error") or {}
        if not err.get("retryable", True):
            return "generate_response"
        if state.get("attempts", 0) >= s.max_attempts:
            return "generate_response"
        return "generate_sql"

    # 8. Response generation ---------------------------------------------------
    def generate_response(state: AgentState) -> dict:
        interp = state.get("interpretation", {})
        status = interp.get("status")
        base = {"attempts": state.get("attempts", 0), "sql": state.get("safe_sql") or state.get("sql"),
                "chart": None, "chart_reason": "", "explanation": "", "row_count": 0, "truncated": False,
                "warnings": []}
        if status == "unsupported":
            return {"final": {**base, "status": "unsupported", "message": interp.get("reason") or
                              "This question cannot be answered from the commodity price database."}}
        if status == "ambiguous":
            return {"final": {**base, "status": "clarification_needed",
                              "message": interp.get("clarification_question") or "Could you clarify your question?"}}
        if status == "error":
            return {"final": {**base, "status": "failed", "message": interp.get("reason")}}

        verification = state.get("verification", {})
        df = state.get("result")
        executed = state.get("execution", {}).get("ok")
        last = state.get("last_error")
        if not executed or (last and last.get("category") not in ("empty_result", "missing_filter")):
            msg = (f"Could not produce a valid answer after {state.get('attempts', 0)} attempt(s). "
                   f"Last problem ({(last or {}).get('category', 'unknown')}): {(last or {}).get('message', '')}")
            return {"final": {**base, "status": "failed", "message": msg}}

        warnings = list(verification.get("warnings", []))
        if last and last.get("category") == "missing_filter":
            warnings.append("Answer may not use every name mentioned in the question: " + last["message"])
        row_count = 0 if df is None else len(df)
        truncated = bool(state.get("execution", {}).get("truncated"))
        if row_count == 0:
            return {"final": {**base, "status": "no_data", "row_count": 0, "warnings": warnings,
                              "message": "The query ran but found no matching records for these filters.",
                              "explanation": fallback_explanation(df)}}
        spec, reason = choose_chart(df)
        explanation = ""
        if deps.explain_with_llm:
            preview_rows = min(row_count, 15)
            try:
                explanation = deps.llm.complete(
                    prompts.EXPLAIN_SYSTEM,
                    prompts.EXPLAIN_USER.format(question=state["question"], row_count=row_count,
                                                truncated=" (truncated)" if truncated else "",
                                                preview_rows=preview_rows,
                                                preview=df.head(preview_rows).to_csv(index=False))).strip()
            except LLMError:
                explanation = ""
        if explanation:
            bad = ungrounded_numbers(explanation, df, state["question"])
            if bad:
                warnings.append(f"LLM explanation quoted numbers not present in the result ({', '.join(bad[:5])}); "
                                "replaced with a deterministic summary.")
                explanation = ""
        if not explanation:
            explanation = fallback_explanation(df, truncated)
        return {"final": {**base, "status": "answered", "message": "Query executed successfully.",
                          "explanation": explanation, "row_count": row_count, "truncated": truncated,
                          "chart": spec.to_dict() if spec else None, "chart_reason": reason,
                          "warnings": warnings}}

    g = StateGraph(AgentState)
    for name, fn in [
        ("interpret_question", interpret_question), ("retrieve_context", retrieve_context),
        ("generate_sql", generate_sql), ("validate_sql", validate_node), ("execute_sql", execute_node),
        ("verify_results", verify_results), ("analyze_error", analyze_error),
        ("generate_response", generate_response),
    ]:
        g.add_node(name, _traced(name, fn))
    g.add_edge(START, "interpret_question")
    g.add_conditional_edges("interpret_question", route_after_interpret,
                            ["retrieve_context", "generate_response"])
    g.add_edge("retrieve_context", "generate_sql")
    g.add_conditional_edges("generate_sql", route_after_generate, ["validate_sql", "analyze_error"])
    g.add_conditional_edges("validate_sql", route_after_validate, ["execute_sql", "analyze_error"])
    g.add_conditional_edges("execute_sql", route_after_execute, ["verify_results", "analyze_error"])
    g.add_conditional_edges("verify_results", route_after_verify, ["generate_response", "analyze_error"])
    g.add_conditional_edges("analyze_error", route_after_error, ["generate_sql", "generate_response"])
    g.add_edge("generate_response", END)
    return g.compile()


# ---------------------------------------------------------------------------
class TextToSQLAgent:
    """Convenience wrapper: build dependencies from settings and run questions."""

    def __init__(self, deps: AgentDeps):
        self.deps = deps
        self.graph = build_graph(deps)

    def run(self, question: str) -> dict[str, Any]:
        t0 = time.perf_counter()
        state = self.graph.invoke({"question": question, "trace": []}, config={"recursion_limit": 40})
        state["total_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        return state


def build_agent(settings: Settings, llm: LLM | None = None, store: KnowledgeStore | None = None,
                with_store: bool = True, explain_with_llm: bool = True) -> TextToSQLAgent:
    """Wire the production agent: read-only engine, entity linker, ChromaDB store, configured LLM."""
    from text2sql.db.engine import readonly_engine
    from text2sql.llm.base import make_llm
    from text2sql.reference_queries import load_reference_queries
    from text2sql.retrieval.knowledge import SCHEMA_DOCS, coverage_doc

    engine = readonly_engine(settings)
    executor = ReadOnlyExecutor(engine, settings)
    executor.verify_role()  # fail fast if misconfigured with a privileged account
    cov = coverage_doc(engine)
    if with_store and store is None:
        store = KnowledgeStore(settings.chroma_dir, settings.embedding_backend)
        store.build(SCHEMA_DOCS + [cov], load_reference_queries())
    return TextToSQLAgent(AgentDeps(
        llm=llm or make_llm(settings), executor=executor, settings=settings, store=store,
        linker=EntityLinker.from_engine(engine), coverage_text=cov.text, explain_with_llm=explain_with_llm))
