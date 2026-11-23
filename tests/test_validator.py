"""SQLGlot safety validator tests (no database needed)."""
import pytest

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
