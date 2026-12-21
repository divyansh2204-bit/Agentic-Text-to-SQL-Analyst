"""Database constraint, role and executor tests (PostgreSQL, SYNTHETIC test DB)."""
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, ProgrammingError, InternalError, DBAPIError

from text2sql.db.executor import RESULT_TOO_LARGE, ReadOnlyExecutor, UnsafeConnectionError
from text2sql.security.validator import validate_sql

pytestmark = pytest.mark.postgres


def _ids(conn):
    m = conn.execute(text("SELECT market_id FROM markets LIMIT 1")).scalar()
    v = conn.execute(text("SELECT variety_id FROM varieties LIMIT 1")).scalar()
    return m, v


def _insert(conn, **over):
    m, v = _ids(conn)
    row = {"d": "2030-01-01", "m": m, "v": v, "g": "FAQ", "mn": 10, "mx": 30, "md": 20}
    row.update(over)
    conn.execute(text("INSERT INTO price_records (arrival_date, market_id, variety_id, grade, min_price, max_price, "
                      "modal_price) VALUES (:d, :m, :v, :g, :mn, :mx, :md)"), row)


# ---------------- constraints (admin connection, always rolled back) ----------------
@pytest.mark.parametrize("override", [
    {"g": "Premium"},             # grade CHECK
    {"mn": 0},                    # price > 0
    {"md": -5, "mn": -10},        # price > 0
    {"mn": 50, "md": 20},         # min <= modal
    {"mx": 15, "md": 20},         # modal <= max
    {"m": 999999},                # FK markets
    {"v": 999999},                # FK varieties
])
def test_price_record_constraints(admin_eng, override):
    with admin_eng.connect() as conn:
        with pytest.raises(IntegrityError):
            _insert(conn, **override)
        conn.rollback()


def test_valid_insert_then_duplicate_rejected(admin_eng):
    with admin_eng.connect() as conn:
        _insert(conn)
        with pytest.raises(IntegrityError, match="uq_price_records_obs"):
            _insert(conn)
        conn.rollback()


def test_same_key_different_grade_allowed(admin_eng):
    with admin_eng.connect() as conn:
        _insert(conn, g="FAQ")
        _insert(conn, g="Local")
        conn.rollback()


def test_variety_name_unique_per_commodity_only(admin_eng):
    with admin_eng.connect() as conn:
        c1, c2 = conn.execute(text("SELECT commodity_id FROM commodities ORDER BY commodity_id LIMIT 2")).scalars()
        conn.execute(text("INSERT INTO varieties (commodity_id, variety_name) VALUES (:c, 'ZZ test')"), {"c": c1})
        conn.execute(text("INSERT INTO varieties (commodity_id, variety_name) VALUES (:c, 'ZZ test')"), {"c": c2})
        with pytest.raises(IntegrityError):
            conn.execute(text("INSERT INTO varieties (commodity_id, variety_name) VALUES (:c, 'ZZ test')"), {"c": c1})
        conn.rollback()


def test_commodity_code_and_name_unique(admin_eng):
    with admin_eng.connect() as conn:
        with pytest.raises(IntegrityError):
            conn.execute(text("INSERT INTO commodities (commodity_code, commodity_name) VALUES (23, 'Another')"))
        conn.rollback()
        with pytest.raises(IntegrityError):
            conn.execute(text("INSERT INTO commodities (commodity_code, commodity_name) VALUES (99999, 'Onion')"))
        conn.rollback()


def test_loaded_counts_match_clean_data(ro_engine, synthetic_clean):
    clean = synthetic_clean.clean
    with ro_engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM price_records")).scalar() == len(clean)
        assert conn.execute(text("SELECT COUNT(*) FROM markets")).scalar() == \
            clean[["district", "market"]].drop_duplicates().shape[0]
        assert conn.execute(text("SELECT COUNT(*) FROM varieties")).scalar() == \
            clean[["commodity_code", "variety"]].drop_duplicates().shape[0]
        # Renamed market merged into one canonical market.
        assert conn.execute(text("SELECT COUNT(*) FROM markets WHERE market_name ILIKE '%rivertown%'")).scalar() == 2


# ---------------- read-only role ----------------
@pytest.mark.parametrize("stmt", [
    "INSERT INTO states (state_name) VALUES ('x')",
    "UPDATE states SET state_name = 'x'",
    "DELETE FROM price_records",
    "CREATE TABLE t (x int)",
    "DROP TABLE states",
])
def test_readonly_role_cannot_write(ro_engine, stmt):
    with ro_engine.connect() as conn:
        with pytest.raises((ProgrammingError, InternalError, DBAPIError)):
            conn.execute(text(stmt))
        conn.rollback()


def test_readonly_role_cannot_write_even_in_read_write_transaction(ro_engine):
    with ro_engine.connect() as conn:
        conn.exec_driver_sql("SET TRANSACTION READ WRITE")
        with pytest.raises((ProgrammingError, DBAPIError), match="permission denied"):
            conn.execute(text("INSERT INTO states (state_name) VALUES ('x')"))
        conn.rollback()


def test_readonly_role_session_settings(ro_engine, pg_settings):
    with ro_engine.connect() as conn:
        assert conn.execute(text("SHOW default_transaction_read_only")).scalar() == "on"
        assert conn.execute(text("SELECT current_user")).scalar() == pg_settings.readonly_user


# ---------------- executor ----------------
def test_executor_verifies_role(executor, pg_settings):
    assert executor.verify_role() == pg_settings.readonly_user


def test_executor_refuses_admin_connection(admin_eng, pg_settings):
    with pytest.raises(UnsafeConnectionError, match="SUPERUSER|INSERT"):
        ReadOnlyExecutor(admin_eng, pg_settings).execute("SELECT 1")


def test_executor_runs_validated_query(executor):
    v = validate_sql("SELECT state_name FROM states ORDER BY 1", 50)
    r = executor.execute(v.safe_sql)
    assert r.ok and list(r.dataframe["state_name"]) == ["Synthetic State A", "Synthetic State B"]


def test_executor_converts_decimals_to_float(executor):
    v = validate_sql("SELECT AVG(modal_price) AS a FROM price_records", 50)
    r = executor.execute(v.safe_sql)
    assert isinstance(r.dataframe["a"].iloc[0], float)


def test_executor_row_limit_and_truncation(executor, pg_settings):
    v = validate_sql("SELECT * FROM price_records", pg_settings.max_result_rows)
    r = executor.execute(v.safe_sql)
    assert r.ok and r.row_count == pg_settings.max_result_rows and r.truncated


def test_executor_timeout(executor):
    # pg_sleep is blocked by the validator; call the executor directly to prove the DB timeout works.
    r = executor.execute("SELECT pg_sleep(5)")
    assert not r.ok and r.timed_out and r.error_code == "57014"


def test_executor_reports_database_errors(executor):
    r = executor.execute("SELECT no_such_column FROM states")
    assert not r.ok and r.error_code == "42703" and "no_such_column" in r.error


def test_executor_write_blocked_even_if_validator_bypassed(executor, ro_engine):
    r = executor.execute("DELETE FROM price_records")
    assert not r.ok and r.error_code in ("25006", "42501")  # read-only transaction / insufficient privilege
    with ro_engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM price_records")).scalar() > 0


def test_executor_rejects_oversized_result_before_fetching(executor):
    # REPEAT is blocked by the validator; call the executor directly to prove the size cap works.
    r = executor.execute("SELECT REPEAT('x', 20000000) AS big")
    assert not r.ok and r.error_code == RESULT_TOO_LARGE and r.dataframe.empty
    assert "19.1 MB" in r.error and "Hint:" in r.error


def test_executor_size_cap_covers_values_the_validator_cannot_bound(executor):
    # Exponential growth through nested REPLACE uses only ordinary functions.
    sql = "'xxxxxxxxxx'"
    for _ in range(6):
        sql = f"REPLACE({sql}, 'x', 'xxxxxxxxxx')"
    v = validate_sql(f"SELECT {sql} AS big")
    assert v.is_valid
    r = executor.execute(v.safe_sql)
    assert not r.ok and r.error_code == RESULT_TOO_LARGE


def test_executor_size_probe_keeps_duplicate_columns_and_order(executor):
    v = validate_sql("SELECT state_name AS a, state_name AS a FROM states ORDER BY state_name DESC", 50)
    r = executor.execute(v.safe_sql)
    assert r.ok and list(r.dataframe.columns) == ["a", "a"]
    assert list(r.dataframe.iloc[:, 0]) == ["Synthetic State B", "Synthetic State A"]
