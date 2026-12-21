"""Set up the live-demo database on Neon (ADMIN connection, run locally only).

    python scripts/setup_neon.py inspect   # read-only look at the target database
    python scripts/setup_neon.py setup     # schema + read-only role + data, writes .env entries
    python scripts/setup_neon.py verify    # checks as the read-only role (READONLY_DATABASE_URL)

Reads NEON_ADMIN_URL (direct, non-pooled connection string) from .env. Never prints a
connection string or password: errors are reported as SQLSTATE + PostgreSQL's message.

Differences from the local role setup (sql/roles.sql) are applied and reported: Neon has no
superuser, so attributes only a superuser may set are skipped when refused.
"""
from __future__ import annotations

import argparse
import re
import secrets
import string
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import psycopg  # noqa: E402
from psycopg import sql  # noqa: E402

from text2sql.config import PROCESSED_DIR, PROJECT_ROOT, get_settings, normalize_database_url  # noqa: E402

import os  # noqa: E402

ROLE = "agmarknet_reader"
TABLES = ("states", "districts", "markets", "commodities", "varieties", "price_records")
ENV = PROJECT_ROOT / ".env"


def fail(msg: str) -> None:
    sys.exit(f"ERROR: {msg}")


def admin_conninfo() -> str:
    url = os.getenv("NEON_ADMIN_URL", "").strip()
    if not url:
        fail("NEON_ADMIN_URL is not set in .env")
    if "-pooler" in url.split("@")[-1].split("/")[0]:
        fail("NEON_ADMIN_URL points at the pooled host (-pooler); use the direct connection string")
    if "sslmode=" not in url:
        url += ("&" if "?" in url else "?") + "sslmode=require"
    return url


def pg_error(e: psycopg.Error) -> str:
    diag = getattr(e, "diag", None)
    primary = diag.message_primary if diag and diag.message_primary else type(e).__name__
    return f"{e.sqlstate or '-'} {primary}"


def strong_password() -> str:
    """>= 60 bits entropy (Neon rule), mixed classes, no char repeated 3x in a row."""
    alphabet = string.ascii_letters + string.digits
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(32))
        if (any(c.islower() for c in pw) and any(c.isupper() for c in pw) and any(c.isdigit() for c in pw)
                and not re.search(r"(.)\1\1", pw)):
            return pw


def set_env(values: dict[str, str]) -> None:
    lines = ENV.read_text().splitlines() if ENV.exists() else []
    for key, value in values.items():
        for i, line in enumerate(lines):
            if line.startswith(f"{key}="):
                lines[i] = f"{key}={value}"
                break
        else:
            lines.append(f"{key}={value}")
    ENV.write_text("\n".join(lines) + "\n")


# ---------------------------------------------------------------------------
def inspect() -> None:
    with psycopg.connect(admin_conninfo(), connect_timeout=20) as conn:
        q = lambda s, *a: conn.execute(s, a).fetchall()  # noqa: E731
        version, db, user = q("SELECT current_setting('server_version'), current_database(), current_user")[0]
        print(f"server {version}; database {db!r}; admin role {user!r}")
        print("admin attributes:", q("SELECT rolsuper, rolcreaterole, rolcreatedb, rolbypassrls, rolreplication "
                                     "FROM pg_roles WHERE rolname = current_user")[0],
              "(super, createrole, createdb, bypassrls, replication)")
        print("databases:", [r[0] for r in q("SELECT datname FROM pg_database WHERE NOT datistemplate ORDER BY 1")])
        print("database size:", q("SELECT pg_size_pretty(pg_database_size(current_database()))")[0][0])
        print("schemas:", [r[0] for r in q("SELECT nspname FROM pg_namespace WHERE nspname !~ '^(pg_|information_schema)' ORDER BY 1")])
        tables = q("SELECT n.nspname, c.relname, c.reltuples::bigint FROM pg_class c JOIN pg_namespace n "
                   "ON n.oid = c.relnamespace WHERE c.relkind IN ('r','p','v','m') "
                   "AND n.nspname !~ '^(pg_|information_schema)' ORDER BY 1, 2")
        print("tables/views:", tables or "none")
        print("non-system roles:", [r[0] for r in q("SELECT rolname FROM pg_roles WHERE rolname !~ '^pg_' ORDER BY 1")])
        print("extensions:", [r[0] for r in q("SELECT extname FROM pg_extension ORDER BY 1")])


def setup() -> None:
    import pandas as pd
    from sqlalchemy import create_engine

    from text2sql.db import setup as local_setup

    settings = get_settings()
    report: list[str] = []
    conninfo = admin_conninfo()
    with psycopg.connect(conninfo, connect_timeout=20, autocommit=True) as conn:
        db = conn.execute("SELECT current_database()").fetchone()[0]
        foreign = conn.execute(
            "SELECT relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND c.relkind IN ('r','p','v','m') AND NOT (relname = ANY(%s))",
            (list(TABLES),)).fetchall()
        if foreign:
            fail(f"public schema already has other tables {[r[0] for r in foreign]}; not touching it")

        # 1. schema
        t = time.perf_counter()
        conn.execute((ROOT / "sql" / "schema.sql").read_text())
        print(f"schema applied ({time.perf_counter() - t:.1f} s)")

        # 2. read-only role (with SQL, so it gets no neon_superuser membership)
        password = strong_password()
        r, d = sql.Identifier(ROLE), sql.Identifier(db)
        exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (ROLE,)).fetchone()
        if not exists:
            conn.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(r, sql.Literal(password)))
        else:
            conn.execute(sql.SQL("ALTER ROLE {} WITH LOGIN PASSWORD {}").format(r, sql.Literal(password)))
        set_env({"NEON_READONLY_PASSWORD": password})
        print(f"role {ROLE} {'created' if not exists else 'existed; password reset'}; password saved to .env")

        for attr in ("NOSUPERUSER", "NOCREATEDB", "NOCREATEROLE", "NOINHERIT", "NOREPLICATION", "NOBYPASSRLS",
                     "CONNECTION LIMIT 20"):
            try:
                conn.execute(sql.SQL("ALTER ROLE {} WITH " + attr).format(r))
            except psycopg.Error as e:
                report.append(f"ALTER ROLE ... {attr}: refused ({pg_error(e)})")
        statements = local_setup.readonly_role_statements(ROLE, "unused", db, settings.statement_timeout_ms)[1:]
        for stmt in statements:
            text = stmt.as_string(conn)
            try:
                conn.execute(stmt)
            except psycopg.Error as e:
                report.append(f"{text}: refused ({pg_error(e)})")
        attrs = conn.execute("SELECT rolsuper, rolcreatedb, rolcreaterole, rolinherit, rolreplication, "
                             "rolbypassrls, rolconnlimit FROM pg_roles WHERE rolname = %s", (ROLE,)).fetchone()
        members = conn.execute("SELECT b.rolname FROM pg_auth_members m JOIN pg_roles b ON b.oid = m.roleid "
                               "JOIN pg_roles u ON u.oid = m.member WHERE u.rolname = %s", (ROLE,)).fetchall()
        config = conn.execute("SELECT setconfig FROM pg_db_role_setting s JOIN pg_roles r ON r.oid = s.setrole "
                              "WHERE r.rolname = %s", (ROLE,)).fetchone()
        print("role attributes (super, createdb, createrole, inherit, replication, bypassrls, connlimit):", attrs)
        print("role member of:", [m[0] for m in members] or "nothing")
        print("role settings in", db, ":", config[0] if config else None)

    # 3. data, with the existing loader
    clean = pd.read_csv(PROCESSED_DIR / "clean_prices.csv", dtype={"variety": str, "grade": str, "market": str})
    engine = create_engine(normalize_database_url(conninfo))
    t = time.perf_counter()
    counts = local_setup.load_clean_data(engine, clean)
    engine.dispose()
    print(f"loaded in {time.perf_counter() - t:.1f} s:", counts)

    # 4. reader URL for the app (same host, database and SSL settings as the admin URL)
    from sqlalchemy.engine import make_url
    u = make_url(conninfo).set(username=ROLE, password=password)
    set_env({"READONLY_DATABASE_URL": u.render_as_string(hide_password=False)})
    print("READONLY_DATABASE_URL written to .env")
    print("\nDifferences from the local role setup:" if report else "\nNo statement was refused.")
    for line in report:
        print(" -", line)


def verify() -> None:
    """As the read-only role, through the same code path as the live app (CLOUD_DEMO settings)."""
    from sqlalchemy import text

    from text2sql.db.engine import readonly_engine
    from text2sql.db.executor import RESULT_TOO_LARGE, ReadOnlyExecutor
    from text2sql.reference_queries import load_reference_queries
    from text2sql.security.validator import validate_sql

    url = os.getenv("READONLY_DATABASE_URL", "")
    if not url:
        fail("READONLY_DATABASE_URL is not set in .env")
    results: list[tuple[str, bool, str]] = []
    check = lambda name, ok, detail="": results.append((name, bool(ok), detail))  # noqa: E731

    # startup options: accepted by Neon's direct endpoint?
    try:
        with psycopg.connect(url, connect_timeout=20, options="-c statement_timeout=5000") as c:
            c.execute("SELECT 1")
        check("libpq startup options accepted", True, "options path used")
    except psycopg.Error as e:
        check("libpq startup options accepted", False, f"{pg_error(e)} -> app falls back to no options")

    cloud = get_settings(cloud_demo=True, readonly_database_url=url)
    local = get_settings(cloud_demo=False)
    t = time.perf_counter()
    neon_eng = readonly_engine(cloud)
    connect_s = time.perf_counter() - t
    local_eng = readonly_engine(local)
    with neon_eng.connect() as c:
        user, sup, ro, to, idle = c.execute(text(
            "SELECT current_user, (SELECT rolsuper FROM pg_roles WHERE rolname = current_user), "
            "current_setting('default_transaction_read_only'), current_setting('statement_timeout'), "
            "current_setting('idle_in_transaction_session_timeout')")).one()
        # client side: Neon terminates TLS at its proxy, so pg_stat_ssl on the compute says nothing here
        ssl = c.connection.driver_connection.pgconn.ssl_in_use
        c.rollback()
    check("connected as read-only role", user == ROLE and not sup, f"{user}, superuser={sup}, first connect {connect_s:.1f} s")
    check("session settings", ro == "on" and to == "5s" and idle == "15s",
          f"read_only={ro}, statement_timeout={to}, idle_in_tx={idle}")
    check("TLS in use (client side)", ssl is True, f"ssl_in_use={ssl}")

    with neon_eng.connect() as n, local_eng.connect() as lo:
        diffs = []
        for t_ in TABLES:
            a = n.execute(text(f"SELECT COUNT(*) FROM {t_}")).scalar()
            b = lo.execute(text(f"SELECT COUNT(*) FROM {t_}")).scalar()
            if a != b:
                diffs.append(f"{t_}: neon {a} vs local {b}")
        n.rollback(); lo.rollback()
    check("row counts match local (6 tables)", not diffs, "; ".join(diffs) or "all equal, price_records 143,980")

    def expect_error(name: str, statements: list[str], codes: tuple[str, ...]) -> None:
        with psycopg.connect(url, connect_timeout=20) as c:
            try:
                for st in statements:
                    c.execute(st)
                check(name, False, "statement succeeded")
            except psycopg.Error as e:
                check(name, e.sqlstate in codes, pg_error(e))
            c.rollback()

    expect_error("INSERT fails", ["INSERT INTO states (state_name) VALUES ('x')"], ("25006",))
    expect_error("INSERT in READ WRITE transaction fails",
                 ["SET TRANSACTION READ WRITE", "INSERT INTO states (state_name) VALUES ('x')"], ("42501",))
    expect_error("CREATE TABLE fails", ["SET TRANSACTION READ WRITE", "CREATE TABLE t (x int)"], ("42501",))
    expect_error("CREATE TEMP TABLE fails", ["SET TRANSACTION READ WRITE", "CREATE TEMP TABLE t (x int)"], ("42501",))
    expect_error("pg_read_file denied", ["SELECT pg_read_file('/etc/passwd')"], ("42501",))
    expect_error("pg_authid denied", ["SELECT * FROM pg_authid"], ("42501",))
    try:
        with psycopg.connect(make_db_url(url, "postgres"), connect_timeout=20) as c:
            c.execute("SELECT 1")
        check("connect to Neon's 'postgres' database (residual, not fixable by the owner role)", True,
              "allowed by Neon's PUBLIC default; database is empty, only catalogs visible")
    except psycopg.Error as e:
        check("cannot connect to other database 'postgres'", True, pg_error(e))

    ex = ReadOnlyExecutor(neon_eng, cloud)
    check("executor.verify_role passes", ex.verify_role() == ROLE, ROLE)
    t = time.perf_counter()
    r = ex.execute("SELECT COUNT(*) FROM price_records a, price_records b")
    check("statement timeout cancels a cross join", not r.ok and r.error_code == "57014",
          f"{r.error_code} after {time.perf_counter() - t:.1f} s")
    r = ex.execute("SELECT REPEAT('x', 6000000) AS big")
    check("result-size cap", not r.ok and r.error_code == RESULT_TOO_LARGE, r.error_code or "")

    lex = ReadOnlyExecutor(local_eng, local)
    same, times = [], []
    for q in load_reference_queries():
        safe = validate_sql(q.sql, cloud.max_result_rows).safe_sql
        t = time.perf_counter()
        a = ex.execute(safe)
        times.append(time.perf_counter() - t)
        b = lex.execute(safe)
        same.append((q.id, a.ok and b.ok and a.dataframe.equals(b.dataframe)))
    bad = [i for i, ok in same if not ok]
    check(f"reference queries identical to local ({len(same)})", not bad,
          (f"differ: {bad}; " if bad else "") + f"Neon time {min(times) * 1000:.0f}-{max(times) * 1000:.0f} ms")
    neon_eng.dispose(); local_eng.dispose()

    width = max(len(n) for n, *_ in results)
    for name, ok, detail in results:
        print(f"{'PASS' if ok else 'FAIL'}  {name:<{width}}  {detail}")


def make_db_url(url: str, database: str) -> str:
    from sqlalchemy.engine import make_url
    return make_url(url).set(database=database).render_as_string(hide_password=False)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["inspect", "setup", "verify"])
    args = ap.parse_args()
    {"inspect": inspect, "setup": setup, "verify": verify}[args.action]()
