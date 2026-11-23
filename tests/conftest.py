"""Shared fixtures.

PostgreSQL-backed tests run against a throw-away database ``agmarknet_test``
loaded with SYNTHETIC data (src/text2sql/data/synthetic.py) and a dedicated
read-only role ``agmarknet_test_reader``. They are skipped automatically when
no PostgreSQL server is reachable. Nothing touches the real ``agmarknet`` DB.
"""
from __future__ import annotations

import secrets
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from text2sql.config import get_settings  # noqa: E402
from text2sql.data import cleaning, synthetic  # noqa: E402

TEST_DB = "agmarknet_test"
TEST_ROLE = "agmarknet_test_reader"


@pytest.fixture(scope="session")
def synthetic_raw(tmp_path_factory):
    paths = synthetic.write_synthetic_csvs(tmp_path_factory.mktemp("synthetic_raw"))
    return cleaning.read_raw_files(paths)


@pytest.fixture(scope="session")
def synthetic_clean(synthetic_raw):
    markets = cleaning.build_market_aliases(synthetic_raw)
    commodities = cleaning.build_commodity_aliases(synthetic_raw)
    return cleaning.clean(synthetic_raw, markets, commodities)


def _postgres_available(settings) -> bool:
    try:
        from sqlalchemy import text
        from text2sql.db.engine import admin_engine
        eng = admin_engine(settings, database="postgres")
        with eng.connect() as c:
            c.execute(text("SELECT 1"))
        eng.dispose()
        return True
    except Exception:  # noqa: BLE001
        return False


@pytest.fixture(scope="session")
def pg_settings(synthetic_clean):
    settings = get_settings(db_name=TEST_DB, readonly_user=TEST_ROLE,
                            readonly_password=secrets.token_urlsafe(16),
                            statement_timeout_ms=2000, max_result_rows=50, max_attempts=3,
                            llm_provider="mock", embedding_backend="hash")
    if not _postgres_available(settings):
        pytest.skip("PostgreSQL not reachable - skipping database tests")
    from text2sql.db import setup
    from text2sql.db.engine import admin_engine

    setup.drop_database(settings, TEST_DB)
    setup.create_database(settings, TEST_DB)
    eng = admin_engine(settings)
    setup.apply_schema(eng)
    setup.create_readonly_role(eng, settings, TEST_DB)
    setup.load_clean_data(eng, synthetic_clean.clean)
    eng.dispose()
    yield settings
    setup.drop_database(settings, TEST_DB)
    from sqlalchemy import text
    from psycopg import sql
    eng = admin_engine(settings, database="postgres", autocommit=True)
    with eng.connect() as c:
        c.connection.driver_connection.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(TEST_ROLE)))
        c.execute(text("SELECT 1"))
    eng.dispose()


@pytest.fixture(scope="session")
def ro_engine(pg_settings):
    from text2sql.db.engine import readonly_engine
    eng = readonly_engine(pg_settings)
    yield eng
    eng.dispose()


@pytest.fixture(scope="session")
def admin_eng(pg_settings):
    from text2sql.db.engine import admin_engine
    eng = admin_engine(pg_settings)
    yield eng
    eng.dispose()


@pytest.fixture(scope="session")
def executor(pg_settings, ro_engine):
    from text2sql.db.executor import ReadOnlyExecutor
    return ReadOnlyExecutor(ro_engine, pg_settings)


@pytest.fixture(scope="session")
def knowledge_store(tmp_path_factory):
    from text2sql.reference_queries import load_reference_queries
    from text2sql.retrieval.knowledge import SCHEMA_DOCS
    from text2sql.retrieval.store import KnowledgeStore
    store = KnowledgeStore(tmp_path_factory.mktemp("chroma"), "hash")
    store.build(SCHEMA_DOCS, load_reference_queries())
    return store


@pytest.fixture(scope="session")
def linker(ro_engine):
    from text2sql.retrieval.entities import EntityLinker
    return EntityLinker.from_engine(ro_engine)


@pytest.fixture
def make_agent(pg_settings, executor, knowledge_store, linker):
    """Factory: build an agent around a given (mock/scripted) LLM."""
    from text2sql.agent.graph import AgentDeps, TextToSQLAgent

    def _make(llm, **kw):
        deps = AgentDeps(llm=llm, executor=executor, settings=kw.pop("settings", pg_settings),
                         store=knowledge_store, linker=linker, **kw)
        return TextToSQLAgent(deps)
    return _make
