"""Execute validated SQL with the read-only role.

Controls applied here (in addition to the validator and the DB role):
* refuses to run on a connection whose role is privileged (superuser,
  CREATEROLE/CREATEDB, or any write privilege on the application tables);
* every query runs in `BEGIN READ ONLY` with `SET LOCAL statement_timeout`,
  and the transaction is always rolled back;
* at most ``max_rows`` rows are returned (truncation is reported);
* the result size is measured inside PostgreSQL first, and nothing is fetched
  if it exceeds ``MAX_RESULT_BYTES``. (The driver buffers the whole result on
  execute, so a check after fetching would be too late to protect memory.)
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from decimal import Decimal

import pandas as pd
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError, OperationalError

from text2sql.config import Settings
from text2sql.security.validator import ALLOWED_TABLES

MAX_RESULT_BYTES = 5 * 1024 * 1024
RESULT_TOO_LARGE = "RESULT_TOO_LARGE"   # not an SQLSTATE: raised by this module
_QUERY_START = re.compile(r"\s*(\(\s*)*(select|with)\b", re.I)


class UnsafeConnectionError(RuntimeError):
    """Raised when the configured connection is not a restricted read-only role."""


@dataclass
class ExecutionResult:
    ok: bool
    dataframe: pd.DataFrame = field(default_factory=pd.DataFrame)
    row_count: int = 0
    truncated: bool = False
    elapsed_ms: float = 0.0
    error: str | None = None
    error_code: str | None = None   # PostgreSQL SQLSTATE, or RESULT_TOO_LARGE
    timed_out: bool = False


def _clean_value(v):
    if isinstance(v, Decimal):
        return float(v)
    return v


class ReadOnlyExecutor:
    def __init__(self, engine: Engine, settings: Settings):
        self.engine = engine
        self.settings = settings
        self._verified_role: str | None = None

    # ------------------------------------------------------------------
    def verify_role(self) -> str:
        """Check the connected role cannot write. Cached after the first success."""
        if self._verified_role:
            return self._verified_role
        with self.engine.connect() as conn:
            row = conn.execute(text(
                "SELECT current_user, r.rolsuper, r.rolcreaterole, r.rolcreatedb, r.rolbypassrls "
                "FROM pg_roles r WHERE r.rolname = current_user")).one()
            user, is_super, create_role, create_db, bypass_rls = row
            problems = []
            if is_super:
                problems.append("is SUPERUSER")
            if create_role:
                problems.append("has CREATEROLE")
            if create_db:
                problems.append("has CREATEDB")
            if bypass_rls:
                problems.append("has BYPASSRLS")
            for table in sorted(ALLOWED_TABLES):
                for priv in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
                    if conn.execute(text("SELECT has_table_privilege(current_user, :t, :p)"),
                                    {"t": table, "p": priv}).scalar():
                        problems.append(f"has {priv} on {table}")
            if conn.execute(text("SELECT has_schema_privilege(current_user, 'public', 'CREATE')")).scalar():
                problems.append("has CREATE on schema public")
            conn.rollback()
        if problems:
            raise UnsafeConnectionError(
                f"Refusing to execute model-generated SQL as role {user!r}: " + ", ".join(problems))
        self._verified_role = user
        return user

    # ------------------------------------------------------------------
    @staticmethod
    def _result_bytes(conn, safe_sql: str) -> int:
        """Size of the result computed by the server (validated SQL is always SELECT/WITH and LIMITed)."""
        if not _QUERY_START.match(safe_sql):
            return 0
        return int(conn.exec_driver_sql(
            f"SELECT COALESCE(SUM(pg_column_size(_probe.*)), 0) FROM (\n{safe_sql}\n) AS _probe").scalar())

    def execute(self, safe_sql: str) -> ExecutionResult:
        """Run SQL that has ALREADY passed `validate_sql` (use its `safe_sql`)."""
        self.verify_role()
        max_rows = self.settings.max_result_rows
        start = time.perf_counter()
        try:
            with self.engine.connect() as conn:
                conn.exec_driver_sql("BEGIN READ ONLY")  # SQLAlchemy autobegin is lazy; this starts it
                conn.exec_driver_sql(f"SET LOCAL statement_timeout = {int(self.settings.statement_timeout_ms)}")
                size = self._result_bytes(conn, safe_sql)
                if size > MAX_RESULT_BYTES:
                    conn.rollback()
                    return ExecutionResult(
                        ok=False, error_code=RESULT_TOO_LARGE, elapsed_ms=(time.perf_counter() - start) * 1000,
                        error=f"Result too large: {size / 1024 / 1024:.1f} MB (limit "
                              f"{MAX_RESULT_BYTES / 1024 / 1024:.0f} MB). Hint: select fewer or shorter columns, "
                              "aggregate to numbers, and do not concatenate long strings.")
                cursor = conn.exec_driver_sql(safe_sql)
                columns = list(cursor.keys())
                rows = cursor.fetchmany(max_rows + 1)
                conn.rollback()
        except (DBAPIError, OperationalError) as e:
            orig = getattr(e, "orig", None)
            sqlstate = getattr(orig, "sqlstate", None)
            message = str(orig).strip() if orig is not None else str(e)
            return ExecutionResult(
                ok=False, error=message.splitlines()[0] if message else "database error",
                error_code=sqlstate, elapsed_ms=(time.perf_counter() - start) * 1000,
                timed_out=sqlstate == "57014")
        elapsed = (time.perf_counter() - start) * 1000
        truncated = len(rows) > max_rows
        rows = rows[:max_rows]
        df = pd.DataFrame([[_clean_value(v) for v in r] for r in rows], columns=columns)
        return ExecutionResult(ok=True, dataframe=df, row_count=len(df), truncated=truncated, elapsed_ms=elapsed)
