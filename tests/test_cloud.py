"""Live-demo (CLOUD_DEMO=1) tests: settings, database URL, budget/pacing, cache, recorded runs, app."""
import sqlite3
import sys
import types

import pytest

from text2sql.cloud import support
from text2sql.cloud.budget import Budget, BudgetExceeded, Limits, PacedLLM
from text2sql.config import EVAL_DIR, PROJECT_ROOT, get_settings, normalize_database_url
from text2sql.llm.base import LLMError

URL = "postgresql://reader:pw@ep-example-123.eu-central-1.aws.neon.tech/agmarknet"
CLOUD_ENV = ("CLOUD_DEMO", "LLM_PROVIDER", "GROQ_API_KEY", "READONLY_DATABASE_URL", "MAX_SQL_ATTEMPTS", "CHROMA_DIR")


# ---------------- settings ----------------
def test_local_defaults_unchanged(monkeypatch):
    for k in ("CLOUD_DEMO", "MAX_SQL_ATTEMPTS", "CHROMA_DIR"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("READONLY_DATABASE_URL", URL)
    s = get_settings()
    assert not s.cloud_demo and s.max_attempts == 3 and not s.uses_database_url
    assert s.chroma_dir == PROJECT_ROOT / ".chroma"
    assert "neon.tech" not in s.readonly_url()      # the URL is ignored outside the live demo


def test_cloud_settings(monkeypatch):
    monkeypatch.setenv("CLOUD_DEMO", "1")
    monkeypatch.setenv("READONLY_DATABASE_URL", URL)
    monkeypatch.setenv("MAX_SQL_ATTEMPTS", "5")
    monkeypatch.delenv("CHROMA_DIR", raising=False)
    s = get_settings()
    assert s.cloud_demo and s.max_attempts == 2 and s.uses_database_url
    assert s.chroma_dir.name == "text2sql_chroma" and PROJECT_ROOT not in s.chroma_dir.parents
    url = s.readonly_url()
    assert url.startswith("postgresql+psycopg://reader:pw@ep-example-123") and "sslmode=require" in url
    assert "neon.tech" not in repr(s)                # the URL field is excluded from repr


def test_url_normalisation():
    assert normalize_database_url("postgres://u:p@h/db").startswith("postgresql+psycopg://u:p@h/db")
    assert "sslmode=disable" in normalize_database_url("postgresql://u:p@localhost/db?sslmode=disable")
    assert normalize_database_url(URL, database="other").split("?")[0].endswith("/other")
    with pytest.raises(ValueError):
        normalize_database_url("mysql://u:p@h/db")


class _FakeEngine:
    def __init__(self, connect_args, error=None):
        self.args, self.error = connect_args, error

    def connect(self):
        if self.error and (self.error != "options" or "options" in self.args):
            from sqlalchemy.exc import OperationalError
            msg = "unsupported startup parameter: options" if self.error == "options" else self.error
            raise OperationalError("connect", {}, Exception(msg))
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def dispose(self):
        pass


def test_engine_falls_back_when_startup_options_rejected(monkeypatch):
    from text2sql.db import engine as engine_mod
    made = []
    monkeypatch.setattr(engine_mod, "create_engine",
                        lambda url, connect_args=None, **kw: made.append(_FakeEngine(connect_args, "options")) or made[-1])
    eng = engine_mod.readonly_engine(get_settings(cloud_demo=True, readonly_database_url=URL))
    assert len(made) == 2 and "options" in made[0].args and "options" not in eng.args
    assert eng.args["connect_timeout"] == 15


def test_engine_reraises_other_connection_errors(monkeypatch):
    from sqlalchemy.exc import OperationalError

    from text2sql.db import engine as engine_mod
    monkeypatch.setattr(engine_mod, "create_engine",
                        lambda url, connect_args=None, **kw: _FakeEngine(connect_args, "password authentication failed"))
    with pytest.raises(OperationalError, match="password authentication"):
        engine_mod.readonly_engine(get_settings(cloud_demo=True, readonly_database_url=URL))


# ---------------- budget ----------------
class Clock:
    def __init__(self, t=1_800_000_000.0):   # 2027-01-15 08:00 UTC
        self.t, self.slept = t, []

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


def make_budget(**lim):
    clock = Clock()
    return Budget(Limits(**lim), clock=clock, sleep=clock.sleep), clock


def test_question_allowed_then_minute_wait():
    b, clock = make_budget()
    assert b.question_status().ok
    b.reserve(5_000)                 # the rolling minute now holds 5,000 of 7,000
    st = b.question_status()
    assert not st.ok and st.reason == "minute" and 0 < st.wait_s <= 60 and "try again in about" in st.message
    clock.t += 61
    assert b.question_status().ok


def test_reserve_waits_for_rolling_minute_then_proceeds():
    b, clock = make_budget()
    b.reserve(6_000)
    clock.t += 30
    b.reserve(2_000)                 # waits until the first entry leaves the window
    assert clock.slept[0] == pytest.approx(30.05, abs=0.01)


def test_requests_per_minute_limit():
    b, clock = make_budget(requests_per_minute=2, max_wait_s=90)
    b.reserve(10)
    b.reserve(10)
    b.reserve(10)
    assert clock.slept                # third request waited for the window


def test_reserve_refuses_long_wait():
    b, _ = make_budget(max_wait_s=10)
    b.reserve(6_500)
    with pytest.raises(BudgetExceeded, match="per-minute"):
        b.reserve(2_000)


def test_day_requests_and_reset_at_utc_midnight():
    b, clock = make_budget(requests_per_day=6)
    for _ in range(3):
        b.reserve(100)
        clock.t += 61
    st = b.question_status()
    assert not st.ok and st.reason == "day" and "00:00 UTC" in st.message and st.questions_left == 0
    with pytest.raises(BudgetExceeded):
        for _ in range(4):
            b.reserve(100)
    clock.t += st.resets_in_s + 1
    assert b.question_status().ok


def test_day_token_budget():
    b, _ = make_budget(tokens_per_day=10_000)
    b.reserve(4_000)
    assert b.question_status().reason == "day"


def test_settle_uses_actual_tokens_and_groq_headers():
    b, _ = make_budget()
    e = b.reserve(3_000)
    b.settle(e, {"status": 200, "total_tokens": 1_200, "remaining_requests": 20})
    snap = b.snapshot()
    assert snap["day_tokens"] == 1_200 and snap["minute_tokens"] == 1_200
    assert snap["day_requests"] == 80        # 100 - 20 remaining at Groq: other processes on the key count
    assert b.question_status().ok and snap["questions_left"] == 3
    e = b.reserve(500)
    b.settle(e, {"status": 200, "total_tokens": 500, "remaining_requests": 8})
    assert b.question_status().reason == "day"


def test_settle_rejected_request_uses_no_tokens_and_tpm_header_blocks():
    b, clock = make_budget()
    e = b.reserve(2_000)
    b.settle(e, {"status": 429, "total_tokens": 0, "remaining_tokens": 50, "reset_tokens_s": 12})
    assert b.snapshot()["day_tokens"] == 0
    st = b.question_status()
    assert not st.ok and st.reason == "minute" and st.wait_s == pytest.approx(12, abs=0.1)


class _Usage:
    name = "fake"

    def __init__(self, fail=False):
        self.fail, self.last_usage = fail, None

    def complete(self, system, user, json_mode=False):
        self.last_usage = {"status": 200, "total_tokens": 321}
        if self.fail:
            raise LLMError("boom")
        return "ok"


def test_paced_llm_books_actual_usage_even_on_error():
    b, _ = make_budget()
    llm = PacedLLM(_Usage(), b)
    assert llm.complete("s" * 300, "u") == "ok" and llm.calls == 1 and llm.tokens == 321
    with pytest.raises(LLMError):
        PacedLLM(_Usage(fail=True), b).complete("s", "u")
    assert b.snapshot()["day_tokens"] == 642 and b.snapshot()["day_requests"] == 2


def test_paced_llm_raises_llm_error_when_budget_is_gone():
    b, _ = make_budget(requests_per_day=1)
    llm = PacedLLM(_Usage(), b)
    llm.complete("s", "u")
    with pytest.raises(LLMError, match="today's shared model budget"):
        llm.complete("s", "u")


# ---------------- cache, SQLite shim, recorded runs ----------------
def test_answer_cache():
    c = support.AnswerCache(max_items=2)
    assert c.put("Average onion price in Pune?", {"status": "answered", "x": 1})
    assert c.get("  average ONION price in pune ") == {"status": "answered", "x": 1}
    assert not c.put("q2", {"status": "failed"}) and c.get("q2") is None
    c.put("q3", {"status": "unsupported"})
    c.put("q4", {"status": "no_data"})
    assert c.get("Average onion price in Pune") is None and len(c) == 2     # LRU eviction


def test_sqlite_shim(monkeypatch):
    assert support.ensure_modern_sqlite().startswith("system")               # modern SQLite: no-op
    fake = types.ModuleType("pysqlite3")
    fake.dbapi2, fake.sqlite_version = types.ModuleType("pysqlite3.dbapi2"), "3.46.0"
    monkeypatch.setitem(sys.modules, "pysqlite3", fake)
    monkeypatch.setattr(sqlite3, "sqlite_version_info", (3, 34, 1))
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setitem(sys.modules, "sqlite3", sqlite3)
    monkeypatch.setitem(sys.modules, "sqlite3.dbapi2", sqlite3.dbapi2)
    assert support.ensure_modern_sqlite() == "pysqlite3 3.46.0" and sys.modules["sqlite3"] is fake


def test_recorded_runs_match_documented_numbers():
    runs = support.load_recorded_runs(EVAL_DIR / "results")
    local = [r for r in runs if r["kind"] == "local"]
    assert [r["label"] for r in local] == ["Run 1 (baseline)", "Run 2 (after prompt and error-hint updates)"]
    m1, m2 = local[0]["metrics"], local[1]["metrics"]
    assert round(m1["semantic_accuracy"] * 22) == 17 and round(m1["overall_behavior_accuracy"] * 30) == 25
    assert round(m2["semantic_accuracy"] * 22) == 18 and round(m2["overall_behavior_accuracy"] * 30) == 26
    assert all(len(r["results"]) == 30 for r in local)
    assert not any("mock" in r["file"] for r in runs)


# ---------------- Streamlit app ----------------
@pytest.fixture
def cloud_app(monkeypatch, tmp_path):
    import streamlit as st
    from streamlit.testing.v1 import AppTest
    for k in CLOUD_ENV:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("CLOUD_DEMO", "1")
    monkeypatch.setenv("CHROMA_DIR", str(tmp_path / "chroma"))
    st.cache_resource.clear()

    def run(**env):
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        return AppTest.from_file(str(PROJECT_ROOT / "app.py"), default_timeout=120).run()
    yield run
    st.cache_resource.clear()


def test_cloud_app_without_key_shows_recorded_results(cloud_app, monkeypatch):
    from text2sql.llm import groq as groq_mod
    monkeypatch.setattr(groq_mod, "resolve_api_key", lambda: "")   # ignore any ~/.streamlit/secrets.toml
    at = cloud_app(LLM_PROVIDER="groq")
    assert not at.exception
    assert any("Live answers from openai/gpt-oss-120b via Groq on a Neon copy" in i.value for i in at.info)
    assert any("Live answers are unavailable" in w.value and "GROQ_API_KEY" in w.value for w in at.warning)
    assert [t.label for t in at.tabs] == ["Ask a question", "Recorded benchmark"]
    metrics = [m.value for m in at.metric]
    assert "18 / 22" in metrics and "26 / 30" in metrics                    # run 2 is shown by default
    at.text_area(key="question_input").input("Average price of onion in Pune")
    at.button(key="FormSubmitter:ask-Ask").click().run()
    assert not at.exception and not at.code                                   # nothing ran


@pytest.mark.postgres
def test_cloud_app_answers_within_limits(cloud_app, pg_settings):
    url = (f"postgresql://{pg_settings.readonly_user}:{pg_settings.readonly_password}@localhost:5432/"
           f"{pg_settings.db_name}?sslmode=disable")
    at = cloud_app(LLM_PROVIDER="mock", READONLY_DATABASE_URL=url, EMBEDDING_BACKEND="hash", MAX_RESULT_ROWS="50")
    assert not at.exception and not [w for w in at.warning if "unavailable" in w.value]
    sidebar_text = " ".join(m.value for m in at.sidebar.markdown)
    assert "localhost" not in sidebar_text and "5432" not in sidebar_text and "Neon copy" in sidebar_text

    q = "Average price of Onion at Rivertown market"
    at.text_area(key="question_input").input(q)
    at.button(key="FormSubmitter:ask-Ask").click().run()
    assert not at.exception
    metrics = [m.value for m in at.metric]
    assert any("Answered" in v for v in metrics) and "1 / 2" in metrics
    assert at.session_state["live_count"] == 1

    at.text_area(key="question_input").input(q.upper() + "?")              # repeated -> shared cache
    at.button(key="FormSubmitter:ask-Ask").click().run()
    assert at.session_state["live_count"] == 1
    assert any("shared cache" in c.value for c in at.caption)

    at.query_params["q"] = "x" * 301                                     # ?q= links obey the same limit
    at.run()
    assert any("under 300 characters" in w.value for w in at.warning) and at.session_state["live_count"] == 1

    at.session_state["live_count"] = 5
    at.text_area(key="question_input").input("How many markets are in Alphadist?")
    at.button(key="FormSubmitter:ask-Ask").click().run()
    assert any("5 live questions" in w.value for w in at.warning) and at.session_state["live_count"] == 5


@pytest.mark.postgres
def test_cloud_app_hides_database_error_text(cloud_app, pg_settings):
    from text2sql.cloud.support import AnswerCache  # noqa: F401 - imported for the app module
    url = (f"postgresql://{pg_settings.readonly_user}:{pg_settings.readonly_password}@localhost:5432/"
           f"{pg_settings.db_name}?sslmode=disable")
    at = cloud_app(LLM_PROVIDER="mock", READONLY_DATABASE_URL=url, EMBEDDING_BACKEND="hash")
    import app as app_module  # noqa: F401
    item = {"final": {"status": "failed", "attempts": 2, "message": 'column "zz" does not exist at host db.x'},
            "error_history": [{"attempt": 2, "stage": "execution", "category": "undefined_column",
                               "message": 'column "zz" does not exist', "hint": "Use only listed columns."}]}
    clean = app_module.sanitize_for_visitors(item)
    assert clean["final"]["message"] == ("Could not produce a valid answer after 2 attempt(s). Last problem: "
                                         "undefined_column. Use only listed columns.")
    assert clean["error_history"][0]["message"] == "" and item["error_history"][0]["message"]
