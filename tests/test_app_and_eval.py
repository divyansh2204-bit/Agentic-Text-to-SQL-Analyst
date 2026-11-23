"""Streamlit UI and evaluation-runner tests (mock LLM, SYNTHETIC test DB)."""
import json

import pytest

from text2sql.config import EVAL_DIR, PROJECT_ROOT

pytestmark = pytest.mark.postgres


def test_benchmark_file_structure():
    bench = json.loads((EVAL_DIR / "benchmark.json").read_text())
    assert len(bench) == 30
    counts = {}
    for b in bench:
        counts[b["category"]] = counts.get(b["category"], 0) + 1
        assert b["verification_status"] == "NEEDS HUMAN VERIFICATION"
        if b["expected_behavior"] == "answer":
            assert b["reference_sql"]
        else:
            assert b["reference_sql"] is None
    assert counts == {"simple": 8, "intermediate": 8, "complex": 6, "ambiguous": 4, "unsupported": 4}


def test_evaluate_item_and_metrics(make_agent, executor, pg_settings):
    from text2sql.evaluation.runner import compute_metrics, evaluate_item, render_markdown
    from text2sql.llm.mock import MockLLM

    ref_sql = ("SELECT m.market_name, COUNT(*) AS records FROM price_records p JOIN markets m "
               "ON m.market_id = p.market_id GROUP BY m.market_name")
    wrong_sql = "SELECT m.market_name, COUNT(*) + 1 AS records FROM price_records p JOIN markets m " \
                "ON m.market_id = p.market_id GROUP BY m.market_name"
    items = [
        {"id": "T1", "category": "simple", "question": "Records per market", "expected_behavior": "answer",
         "reference_sql": ref_sql, "compare": {}},
        {"id": "T2", "category": "simple", "question": "Records per market please", "expected_behavior": "answer",
         "reference_sql": ref_sql, "compare": {}},
        {"id": "T3", "category": "ambiguous", "question": "Which market is the best?",
         "expected_behavior": "clarify", "reference_sql": None},
        {"id": "T4", "category": "unsupported", "question": "Forecast onion prices next month",
         "expected_behavior": "abstain", "reference_sql": None},
    ]
    llm = MockLLM(sql_overrides={"Records per market": ref_sql, "Records per market please": wrong_sql})
    agent = make_agent(llm, explain_with_llm=False)
    results = [evaluate_item(agent, executor, it, pg_settings.max_result_rows) for it in items]
    assert [r.correct for r in results] == [True, False, True, True]
    assert results[1].executed and not results[1].correct  # executable but wrong is NOT correct
    m = compute_metrics(results)
    assert m["execution_success_rate"] == 1.0
    assert m["semantic_accuracy"] == 0.5
    assert m["executable_but_wrong"] == 1
    assert m["first_attempt_success"] == 0.5
    assert m["clarification_accuracy"] == 1.0 and m["abstention_accuracy"] == 1.0
    md = render_markdown({"llm": "mock", "started_at": "now", "duration_s": 1, "database": "t",
                          "max_attempts": 3, "embeddings": "hash"}, m, results)
    assert "semantic_accuracy" in md and "T2" in md


def test_streamlit_app_renders_answer(pg_settings, tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    env = {"DB_NAME": pg_settings.db_name, "READONLY_DB_USER": pg_settings.readonly_user,
           "READONLY_DB_PASSWORD": pg_settings.readonly_password, "LLM_PROVIDER": "mock",
           "EMBEDDING_BACKEND": "hash", "CHROMA_DIR": str(tmp_path / "chroma"), "MAX_RESULT_ROWS": "50"}
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    at = AppTest.from_file(str(PROJECT_ROOT / "app.py"), default_timeout=120).run()
    assert not at.exception
    at.text_area(key="question_input").input("Average price of Onion at Rivertown market")
    at.button(key="FormSubmitter:ask-Ask").click().run()
    assert not at.exception
    metrics = [m.value for m in at.metric]
    assert any("Answered" in v for v in metrics)
    assert "1 / 3" in metrics
    assert len(at.code) >= 1  # generated SQL is displayed


def test_streamlit_app_shows_unsupported(pg_settings, tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    for k, v in {"DB_NAME": pg_settings.db_name, "READONLY_DB_USER": pg_settings.readonly_user,
                 "READONLY_DB_PASSWORD": pg_settings.readonly_password, "LLM_PROVIDER": "mock",
                 "EMBEDDING_BACKEND": "hash", "CHROMA_DIR": str(tmp_path / "chroma")}.items():
        monkeypatch.setenv(k, v)
    at = AppTest.from_file(str(PROJECT_ROOT / "app.py"), default_timeout=120).run()
    at.text_area(key="question_input").input("Delete all records for Alphadist")
    at.button(key="FormSubmitter:ask-Ask").click().run()
    assert not at.exception
    assert any("can't be answered" in e.value for e in at.error)
