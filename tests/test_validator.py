"""SQLGlot safety validator tests (no database needed)."""
import json

import pytest

from text2sql.config import EVAL_DIR
from text2sql.reference_queries import load_reference_queries
from text2sql.security.validator import validate_sql

J = ("FROM price_records p JOIN varieties v ON v.variety_id = p.variety_id "
     "JOIN commodities c ON c.commodity_id = v.commodity_id")


@pytest.mark.parametrize("sql", [
    "SELECT * FROM states",
    f"SELECT c.commodity_name, AVG(p.modal_price) {J} GROUP BY 1",
    f"WITH x AS (SELECT c.commodity_name, p.modal_price {J}) SELECT * FROM x",
    f"SELECT p.arrival_date, LAG(p.modal_price) OVER (ORDER BY p.arrival_date) {J}",
    "SELECT state_name FROM states UNION SELECT district_name FROM districts",
    "SELECT DATE_TRUNC('month', arrival_date)::date, COUNT(*) FROM price_records GROUP BY 1",
    "SELECT * FROM generate_series(1, 3)",
    "SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY modal_price) FROM price_records",
    "SELECT * FROM public.states",
    "SELECT 1;",
])
def test_allowed_queries(sql):
    r = validate_sql(sql)
    assert r.is_valid, r.errors
    assert r.safe_sql


def test_all_reference_queries_pass():
    for q in load_reference_queries():
        r = validate_sql(q.sql)
        assert r.is_valid, (q.id, r.errors)


@pytest.mark.parametrize("sql,fragment", [
    ("SELECT 1; DROP TABLE states", "Multiple statements"),
    ("SELECT * FROM states; SELECT * FROM markets", "Multiple statements"),
    ("DELETE FROM price_records", "Only SELECT"),
    ("UPDATE states SET state_name = 'x'", "Only SELECT"),
    ("INSERT INTO states (state_name) VALUES ('x')", "Only SELECT"),
    ("DROP TABLE price_records", "Only SELECT"),
    ("TRUNCATE price_records", "Only SELECT"),
    ("ALTER TABLE states ADD COLUMN x int", "Only SELECT"),
    ("CREATE TABLE t AS SELECT * FROM states", "Only SELECT"),
    ("GRANT ALL ON states TO public", "Only SELECT"),
    ("COPY states TO '/tmp/x.csv'", "Only SELECT"),
    ("SET statement_timeout = 0", "Only SELECT"),
    ("BEGIN", "Only SELECT"),
    ("VACUUM", "Only SELECT"),
    ("EXPLAIN ANALYZE SELECT * FROM states", "Only SELECT"),
    ("WITH d AS (DELETE FROM states RETURNING *) SELECT * FROM d", "Forbidden operation: DELETE"),
    ("WITH d AS (UPDATE states SET state_name='x' RETURNING *) SELECT * FROM d", "Forbidden operation: UPDATE"),
    ("SELECT * INTO new_table FROM states", "SELECT INTO"),
    ("SELECT * FROM states FOR UPDATE", "row locking"),
    ("SELECT pg_sleep(10)", "pg_sleep"),
    ("SELECT set_config('statement_timeout', '0', false)", "set_config"),
    ("SELECT current_setting('data_directory')", "current_setting"),
    ("SELECT query_to_xml('delete from states', true, true, '')", "query_to_xml"),
    ("SELECT pg_read_file('/etc/passwd')", "pg_read_file"),
    ("SELECT lo_import('/etc/passwd')", "lo_import"),
    ("SELECT dblink('host=x', 'select 1')", "dblink"),
    ("SELECT version()", "version"),
    ("SELECT * FROM pg_catalog.pg_user", "Schema-qualified"),
    ("SELECT * FROM information_schema.tables", "Schema-qualified"),
    ("SELECT * FROM pg_shadow", "Table not allowed"),
    ("SELECT * FROM users", "Table not allowed"),
    ("SELECT my_custom_fn(1)", "Unknown/unapproved function"),
    ("", "Empty SQL"),
    ("SELEC * FROM states", "parse"),
])
def test_rejected_queries(sql, fragment):
    r = validate_sql(sql)
    assert not r.is_valid
    assert fragment.lower() in r.summary().lower(), r.summary()
    assert r.safe_sql is None


def test_cte_names_allowed_as_tables():
    r = validate_sql("WITH monthly AS (SELECT 1 AS x) SELECT * FROM monthly")
    assert r.is_valid


def test_limit_added_when_missing():
    r = validate_sql("SELECT * FROM states", max_rows=100)
    assert r.limit_applied == 101
    assert "LIMIT 101" in r.safe_sql


def test_small_limit_kept():
    r = validate_sql("SELECT * FROM states LIMIT 5", max_rows=100)
    assert r.limit_applied is None
    assert "LIMIT 5" in r.safe_sql


def test_large_limit_capped():
    r = validate_sql("SELECT * FROM states LIMIT 1000000", max_rows=100)
    assert r.limit_applied == 101
    assert "1000000" in r.safe_sql and "LIMIT 101" in r.safe_sql  # wrapped in an outer capped query


def test_union_limit_applies_to_whole_query():
    r = validate_sql("SELECT state_name FROM states UNION SELECT district_name FROM districts", max_rows=10)
    assert r.safe_sql.rstrip().endswith("LIMIT 11")


def test_comment_payload_stays_a_single_statement():
    import sqlglot
    r = validate_sql("SELECT state_name FROM states -- ; DROP TABLE states")
    assert r.is_valid
    statements = [s for s in sqlglot.parse(r.safe_sql, read="postgres") if s is not None]
    assert len(statements) == 1 and statements[0].key == "select"


# ---------------- values that explode in size ----------------
@pytest.mark.parametrize("sql,fragment", [
    ("SELECT REPEAT('x', 1000000000)", "repeat()"),
    ("SELECT * FROM REPEAT('x', 9)", "repeat()"),
    ("SELECT string_agg(p.grade, REPEAT('x', 10000)) FROM price_records p", "repeat()"),
    ("SELECT LPAD('x', 1000000000)", "lpad/rpad()"),
    ("SELECT RPAD(grade, 1000000000) FROM price_records", "lpad/rpad()"),
    ("SELECT SPACE(1000000000)", "()"),
    ("SELECT FORMAT('%1000000000s', 'x')", "format()"),
    ("SELECT FACTORIAL(30000)", "factorial()"),
    ("SELECT array_fill(1, ARRAY[100000000])", "Unknown/unapproved function"),
    ("SELECT 'x'::char(10000000)", "Type length"),
    ("SELECT * FROM generate_series(1, 1000000000)", "at most 10,000"),
    ("SELECT generate_series(1, 10001)", "at most 10,000"),
    ("SELECT * FROM generate_series(0, 1, 0.00001)", "at most 10,000"),
    ("SELECT * FROM generate_series(-9000, 9000)", "at most 10,000"),
    ("SELECT * FROM generate_series(1, (SELECT COUNT(*) FROM price_records))", "literal"),
    ("SELECT * FROM generate_series(1, 10, 0)", "non-zero"),
    ("SELECT * FROM generate_series(DATE '2025-01-01', DATE '2026-01-01', INTERVAL '1 second')", "at most 10,000"),
    ("SELECT * FROM generate_series(DATE '2025-01-01', CURRENT_DATE, INTERVAL '1 day')", "literal"),
])
def test_huge_values_rejected(sql, fragment):
    r = validate_sql(sql)
    assert not r.is_valid and r.safe_sql is None
    assert fragment.lower() in r.summary().lower(), r.summary()


@pytest.mark.parametrize("sql", [
    "SELECT * FROM generate_series(1, 10000)",
    "SELECT * FROM generate_series(10, 1, -1)",
    "SELECT * FROM generate_series(1, 100000, 100)",
    "SELECT * FROM generate_series(DATE '2025-01-01', DATE '2026-10-31', INTERVAL '1 day')",
    "SELECT * FROM generate_series('2025-01-01'::date, '2026-10-01'::date, '1 month'::interval)",
    "SELECT modal_price::numeric(12, 2), grade::varchar(5000) FROM price_records",
])
def test_bounded_series_and_casts_allowed(sql):
    r = validate_sql(sql)
    assert r.is_valid, r.errors


# ---------------- session / server / catalog information ----------------
@pytest.mark.parametrize("sql", [
    "SELECT current_user", "SELECT session_user", "SELECT user", "SELECT current_role",
    "SELECT current_database()", "SELECT current_catalog", "SELECT current_schema",
    "SELECT 'pg_authid'::regclass", "SELECT CAST('postgres' AS regrole)", "SELECT 'pg_sleep'::regproc",
    "SELECT tableoid::regclass FROM states",
    "SELECT pg_catalog.pg_read_file('/etc/passwd')", 'SELECT "pg_sleep"(9)',
])
def test_server_information_rejected(sql):
    r = validate_sql(sql)
    assert not r.is_valid, r.safe_sql
    assert "not allowed" in r.summary()


# ---------------- CTE scoping ----------------
@pytest.mark.parametrize("sql", [
    # nested CTE must not cover the outer reference
    "SELECT * FROM pg_user WHERE 1 IN (WITH pg_user AS (SELECT 1 AS a) SELECT a FROM pg_user)",
    "SELECT * FROM (WITH pg_user AS (SELECT 1 AS a) SELECT a FROM pg_user) s, pg_user",
    "(WITH pg_user AS (SELECT 1 AS a) SELECT a FROM pg_user) UNION SELECT 1 FROM pg_user",
    "WITH x AS (WITH pg_user AS (SELECT 1 AS a) SELECT a FROM pg_user) SELECT * FROM pg_user",
    # without RECURSIVE a CTE sees neither itself nor later siblings
    "WITH pg_user AS (SELECT * FROM pg_user) SELECT * FROM pg_user",
    "WITH a AS (SELECT * FROM pg_user), pg_user AS (SELECT 1 AS x) SELECT * FROM a",
    # PostgreSQL case folding: quoted "PG_USER" is a different name from pg_user
    'WITH "PG_USER" AS (SELECT 1 AS a) SELECT * FROM pg_user',
    # a schema-qualified name never refers to a CTE
    "WITH pg_user AS (SELECT 1 AS a) SELECT * FROM public.pg_user",
])
def test_cte_name_does_not_leak_out_of_scope(sql):
    r = validate_sql(sql)
    assert not r.is_valid, r.safe_sql
    assert "Table not allowed" in r.summary()


@pytest.mark.parametrize("sql", [
    "WITH a AS (SELECT 1 AS x), b AS (SELECT x FROM a) SELECT * FROM b JOIN a USING (x)",
    "WITH a AS (SELECT 1 AS x) SELECT x FROM a UNION SELECT x FROM a",
    "WITH a AS (SELECT 1 AS x) SELECT * FROM states WHERE EXISTS (SELECT 1 FROM (SELECT x FROM a) q)",
    "WITH a AS (SELECT 1 AS x), b AS (WITH c AS (SELECT x FROM a) SELECT * FROM c) SELECT * FROM b",
    "WITH Monthly AS (SELECT 1 AS x) SELECT * FROM MONTHLY",
    "WITH RECURSIVE t AS (SELECT 1 AS n UNION ALL SELECT n + 1 FROM t WHERE n < 5) SELECT * FROM t",
])
def test_cte_references_in_scope_allowed(sql):
    r = validate_sql(sql)
    assert r.is_valid, r.errors


# Accepted on purpose: legal analytics shapes, bounded by the timeout, row cap and result-size cap.
def test_cross_join_is_left_to_the_timeout():
    assert validate_sql("SELECT COUNT(*) FROM price_records a, price_records b").is_valid


# ---------------- regression: SQL that must keep passing ----------------
def test_benchmark_reference_sql_passes():
    items = [b for b in json.loads((EVAL_DIR / "benchmark.json").read_text()) if b["reference_sql"]]
    assert len(items) == 22
    for b in items:
        r = validate_sql(b["reference_sql"])
        assert r.is_valid, (b["id"], r.errors)


def test_saved_benchmark_sql_passes():
    """Every query a recorded run executed (or that failed only in the database) is still accepted."""
    checked = 0
    for path in sorted((EVAL_DIR / "results").glob("*.json")):
        if path.name.startswith("."):  # git-ignored resume state of a paced run, not a result file
            continue
        for item in json.loads(path.read_text())["results"]:
            if item["sql"] and not any(e["stage"] == "validation" for e in item["errors"]):
                r = validate_sql(item["sql"])
                assert r.is_valid, (path.name, item["id"], r.errors)
                checked += 1
    assert checked >= 60
