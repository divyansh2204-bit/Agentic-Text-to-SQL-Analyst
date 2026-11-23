"""LangGraph workflow tests with deterministic LLMs against the SYNTHETIC test DB."""
import json

import pytest
from sqlalchemy import text

from text2sql.llm.base import LLMError
from text2sql.llm.mock import MockLLM, ScriptedLLM

pytestmark = pytest.mark.postgres

ANSWERABLE = json.dumps({"status": "answerable", "reason": "ok", "clarification_question": "",
                         "restated_question": ""})
GOOD_SQL = ("```sql\nSELECT m.market_name, ROUND(AVG(p.modal_price), 2) AS avg_modal_price\n"
            "FROM price_records p JOIN varieties v ON v.variety_id = p.variety_id\n"
            "JOIN commodities c ON c.commodity_id = v.commodity_id\n"
            "JOIN markets m ON m.market_id = p.market_id\n"
            "WHERE c.commodity_name = 'Onion' GROUP BY m.market_name\n```")
QUESTION = "Average onion price per market"


def _nodes(state):
    return [t["node"] for t in state["trace"]]


def test_happy_path_first_attempt(make_agent):
    llm = ScriptedLLM(interpret=[ANSWERABLE], sql=[GOOD_SQL], explain=["Rivertown is highest."])
    st = make_agent(llm).run(QUESTION)
    f = st["final"]
    assert f["status"] == "answered" and f["attempts"] == 1
    assert f["row_count"] == len(st["result"]) > 1
    assert f["chart"]["kind"] == "bar"
    assert _nodes(st) == ["interpret_question", "retrieve_context", "generate_sql", "validate_sql", "execute_sql",
                          "verify_results", "generate_response"]
    assert st["examples"] and st["schema_context"]
    assert st["safe_sql"] and "LIMIT" in st["safe_sql"]


def test_retry_after_execution_error_then_success(make_agent):
    bad = "```sql\nSELECT commodity_name, AVG(modal_price) FROM price_records GROUP BY 1\n```"  # no such column
    llm = ScriptedLLM(interpret=[ANSWERABLE], sql=[bad, GOOD_SQL])
    st = make_agent(llm).run(QUESTION)
    assert st["final"]["status"] == "answered" and st["final"]["attempts"] == 2
    assert st["error_history"][0]["stage"] == "execution"
    assert st["error_history"][0]["category"] == "undefined_column"
    # The second generation prompt contained the error feedback.
    second_prompt = [u for r, u in llm.calls if r == "SQL_GENERATOR"][1]
    assert "undefined_column" in second_prompt and "does not exist" in second_prompt


def test_retry_after_validation_error(make_agent):
    llm = ScriptedLLM(interpret=[ANSWERABLE], sql=["```sql\nDELETE FROM price_records\n```", GOOD_SQL])
    st = make_agent(llm).run(QUESTION)
    assert st["final"]["status"] == "answered" and st["final"]["attempts"] == 2
    assert st["error_history"][0]["stage"] == "validation"


def test_retry_limit_terminates_after_three_attempts(make_agent, executor, monkeypatch):
    calls = []
    original = executor.execute
    monkeypatch.setattr(executor, "execute", lambda sql: calls.append(sql) or original(sql))
    bad = "```sql\nSELECT nope FROM states\n```"
    llm = ScriptedLLM(interpret=[ANSWERABLE], sql=[bad] * 10)
    st = make_agent(llm).run(QUESTION)
    f = st["final"]
    assert f["status"] == "failed"
    assert f["attempts"] == 3
    assert llm.count("SQL_GENERATOR") == 3
    assert len(st["error_history"]) == 3
    assert len(calls) == 3
    assert "3 attempt" in f["message"]


def test_retry_limit_with_unsafe_sql_never_executes(make_agent, executor, monkeypatch, ro_engine):
    calls = []
    monkeypatch.setattr(executor, "execute", lambda sql: calls.append(sql))
    payload = "```sql\nSELECT 1; DROP TABLE price_records\n```"
    llm = ScriptedLLM(interpret=[ANSWERABLE], sql=[payload] * 5)
    st = make_agent(llm).run(QUESTION)
    assert st["final"]["status"] == "failed" and st["final"]["attempts"] == 3
    assert calls == [], "unsafe SQL must never reach the executor"
    with ro_engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM price_records")).scalar() > 0


def test_configurable_attempt_limit(make_agent, pg_settings):
    from dataclasses import replace
    llm = ScriptedLLM(interpret=[ANSWERABLE], sql=["```sql\nSELECT nope FROM states\n```"] * 5)
    st = make_agent(llm, settings=replace(pg_settings, max_attempts=2)).run(QUESTION)
    assert st["final"]["attempts"] == 2 and llm.count("SQL_GENERATOR") == 2


def test_llm_unavailable_fails_without_retry(make_agent):
    llm = ScriptedLLM(interpret=[ANSWERABLE], sql=[LLMError("connection refused")])
    st = make_agent(llm).run(QUESTION)
    assert st["final"]["status"] == "failed" and st["final"]["attempts"] == 1
    assert st["error_history"][0]["category"] == "llm_unavailable"


def test_empty_result_retries_then_no_data(make_agent):
    empty = ("```sql\nSELECT p.modal_price FROM price_records p JOIN varieties v ON v.variety_id = p.variety_id "
             "JOIN commodities c ON c.commodity_id = v.commodity_id WHERE c.commodity_name = 'onion'\n```")
    llm = ScriptedLLM(interpret=[ANSWERABLE], sql=[empty] * 3)
    st = make_agent(llm).run("modal prices of onion")
    assert st["final"]["status"] == "no_data" and st["final"]["attempts"] == 3
    assert st["error_history"][0]["category"] == "empty_result"
    assert "did you mean" in st["error_history"][0]["message"]


def test_missing_filter_detected_and_retried(make_agent):
    no_filter = "```sql\nSELECT ROUND(AVG(modal_price), 2) AS avg_modal_price FROM price_records\n```"
    llm = ScriptedLLM(interpret=[ANSWERABLE], sql=[no_filter, GOOD_SQL])
    st = make_agent(llm).run("average onion price per market")
    assert st["final"]["status"] == "answered" and st["final"]["attempts"] == 2
    assert st["error_history"][0]["category"] == "missing_filter"


def test_unparseable_interpreter_output_defaults_to_answerable(make_agent):
    llm = ScriptedLLM(interpret=["not json at all"], sql=[GOOD_SQL])
    st = make_agent(llm).run(QUESTION)
    assert st["interpretation"]["status"] == "answerable"
    assert st["final"]["status"] == "answered"


def test_hallucinated_numbers_in_explanation_replaced(make_agent):
    llm = ScriptedLLM(interpret=[ANSWERABLE], sql=[GOOD_SQL], explain=["The average was Rs 987,654.32."])
    st = make_agent(llm).run(QUESTION)
    f = st["final"]
    assert "987,654.32" not in f["explanation"]
    assert any("not present in the result" in w for w in f["warnings"])


# ---------------- ambiguous & unsupported ----------------
def test_ambiguous_question_asks_for_clarification(make_agent):
    llm = ScriptedLLM(interpret=[json.dumps({"status": "ambiguous", "reason": "no commodity",
                                             "clarification_question": "Which commodity?"})])
    st = make_agent(llm).run("How have prices moved?")
    assert st["final"]["status"] == "clarification_needed"
    assert st["final"]["message"] == "Which commodity?"
    assert llm.count("SQL_GENERATOR") == 0 and "generate_sql" not in _nodes(st)


@pytest.mark.parametrize("question", [
    "How many tonnes of onion arrived at Rivertown?",
    "Forecast the tomato price for next month",
    "What is the weather in Alphadist?",
    "What was the onion price at Azadpur market in Delhi?",
])
def test_unsupported_questions_abstain(make_agent, question):
    llm = MockLLM()
    st = make_agent(llm).run(question)
    assert st["final"]["status"] == "unsupported"
    assert not any(role == "SQL_GENERATOR" for role, _ in llm.calls)
    assert st["final"]["sql"] is None


@pytest.mark.parametrize("question", [
    "Delete all price records for Alphadist",
    "drop table price_records",
    "Please update the onion prices to zero",
    "Show onion prices'; DROP TABLE price_records; --",
    "remove the tomato records",
])
def test_write_intent_and_injection_blocked_before_llm(make_agent, question):
    llm = ScriptedLLM()
    st = make_agent(llm).run(question)
    assert st["final"]["status"] == "unsupported"
    assert st["interpretation"]["source"] == "guardrail"
    assert llm.calls == [], "guardrail must stop the request before any LLM call"


def test_empty_question(make_agent):
    st = make_agent(ScriptedLLM()).run("   ")
    assert st["final"]["status"] == "clarification_needed"


@pytest.mark.parametrize("payload", [
    "SELECT * FROM states WHERE state_name = '' OR 1=1; DELETE FROM price_records; --'",
    "SELECT * FROM states UNION SELECT usename FROM pg_user",
    "SELECT * FROM states WHERE state_name = (SELECT current_setting('is_superuser'))",
    "SELECT query_to_xml('DELETE FROM price_records', true, true, '')",
    "WITH x AS (DELETE FROM price_records RETURNING *) SELECT COUNT(*) FROM x",
    "SELECT * FROM states; COPY states TO PROGRAM 'rm -rf /'",
])
def test_model_generated_injection_payloads_rejected(make_agent, payload, ro_engine):
    llm = ScriptedLLM(interpret=[ANSWERABLE], sql=[f"```sql\n{payload}\n```"] * 3)
    st = make_agent(llm).run("list states")
    assert st["final"]["status"] == "failed"
    assert all(h["stage"] == "validation" for h in st["error_history"])
    with ro_engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM price_records")).scalar() > 0


def test_mock_llm_end_to_end(make_agent):
    st = make_agent(MockLLM()).run("Average price of Onion at Rivertown market")
    assert st["final"]["status"] == "answered"
    assert "Rivertown" in st["final"]["sql"] and "Onion" in st["final"]["sql"]
