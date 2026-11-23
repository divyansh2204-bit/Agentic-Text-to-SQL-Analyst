"""Database initialisation and loading (ADMIN credentials - setup only)."""
from __future__ import annotations

import io
from pathlib import Path

import pandas as pd
from psycopg import sql
from sqlalchemy import Engine, text

from text2sql.config import SQL_DIR, Settings
from text2sql.db.engine import admin_engine

APP_TABLES = ("states", "districts", "markets", "commodities", "varieties", "price_records")


def create_database(settings: Settings, db_name: str | None = None) -> bool:
    """Create the database if missing. Returns True if it was created."""
    db_name = db_name or settings.db_name
    eng = admin_engine(settings, database="postgres", autocommit=True)
    with eng.connect() as conn:
        exists = conn.execute(text("SELECT 1 FROM pg_database WHERE datname = :d"), {"d": db_name}).scalar()
        if not exists:
            raw = conn.connection.driver_connection
            raw.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db_name)))
    eng.dispose()
    return not exists


def drop_database(settings: Settings, db_name: str) -> None:
    eng = admin_engine(settings, database="postgres", autocommit=True)
    with eng.connect() as conn:
        conn.connection.driver_connection.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(db_name)))
    eng.dispose()


def apply_schema(engine: Engine, schema_path: Path = SQL_DIR / "schema.sql") -> None:
    ddl = schema_path.read_text()
    with engine.begin() as conn:
        conn.connection.driver_connection.execute(ddl)


def readonly_role_statements(role: str, password: str, db_name: str, timeout_ms: int) -> list[sql.Composable]:
    """Same statements as sql/roles.sql, safely composed with psycopg.sql."""
    r, d = sql.Identifier(role), sql.Identifier(db_name)
    tables = sql.SQL(", ").join(sql.Identifier(t) for t in APP_TABLES)
    return [
        sql.SQL("ALTER ROLE {} WITH LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT "
                "NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 20").format(r, sql.Literal(password)),
        sql.SQL("ALTER ROLE {} IN DATABASE {} SET default_transaction_read_only = on").format(r, d),
        sql.SQL("ALTER ROLE {} IN DATABASE {} SET statement_timeout = {}").format(r, d, sql.Literal(f"{timeout_ms}ms")),
        sql.SQL("ALTER ROLE {} IN DATABASE {} SET idle_in_transaction_session_timeout = '15s'").format(r, d),
        sql.SQL("ALTER ROLE {} IN DATABASE {} SET search_path = public").format(r, d),
        sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(d),
        sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(d, r),
        sql.SQL("REVOKE ALL ON SCHEMA public FROM PUBLIC"),
        sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(r),
        sql.SQL("REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {}").format(r),
        sql.SQL("REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM {}").format(r),
        sql.SQL("GRANT SELECT ON {} TO {}").format(tables, r),
    ]


def create_readonly_role(engine: Engine, settings: Settings, db_name: str | None = None) -> None:
    if not settings.readonly_password:
        raise ValueError("READONLY_DB_PASSWORD is empty; set it in .env (scripts/init_db.py can generate one).")
    db_name = db_name or settings.db_name
    role = settings.readonly_user
    if role == settings.admin_user:
        raise ValueError("READONLY_DB_USER must differ from ADMIN_DB_USER")
    with engine.begin() as conn:
        raw = conn.connection.driver_connection
        exists = raw.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
        if not exists:
            raw.execute(sql.SQL("CREATE ROLE {} LOGIN").format(sql.Identifier(role)))
        for stmt in readonly_role_statements(role, settings.readonly_password, db_name,
                                             settings.statement_timeout_ms):
            raw.execute(stmt)


def load_clean_data(engine: Engine, clean: pd.DataFrame) -> dict[str, int]:
    """Replace all table contents with the cleaned dataset (single transaction)."""
    clean = clean.copy()
    with engine.begin() as conn:
        raw = conn.connection.driver_connection
        raw.execute("TRUNCATE price_records, varieties, commodities, markets, districts, states RESTART IDENTITY")

        states = sorted(clean["state"].unique())
        raw.cursor().executemany("INSERT INTO states (state_name) VALUES (%s)", [(s,) for s in states])
        state_ids = dict(raw.execute("SELECT state_name, state_id FROM states").fetchall())

        dists = clean[["state", "district"]].drop_duplicates().sort_values(["state", "district"])
        raw.cursor().executemany("INSERT INTO districts (state_id, district_name) VALUES (%s, %s)",
                                 [(state_ids[s], d) for s, d in dists.itertuples(index=False)])
        dist_ids = {(s, d): i for i, s, d in raw.execute(
            "SELECT d.district_id, s.state_name, d.district_name FROM districts d JOIN states s USING (state_id)")}

        mkts = clean[["state", "district", "market"]].drop_duplicates().sort_values(["state", "district", "market"])
        raw.cursor().executemany("INSERT INTO markets (district_id, market_name) VALUES (%s, %s)",
                                 [(dist_ids[(s, d)], m) for s, d, m in mkts.itertuples(index=False)])
        mkt_ids = {(s, d, m): i for i, s, d, m in raw.execute(
            "SELECT m.market_id, s.state_name, d.district_name, m.market_name FROM markets m "
            "JOIN districts d USING (district_id) JOIN states s USING (state_id)")}

        comms = clean[["commodity_code", "commodity"]].drop_duplicates().sort_values("commodity")
        raw.cursor().executemany("INSERT INTO commodities (commodity_code, commodity_name) VALUES (%s, %s)",
                                 [(int(c), n) for c, n in comms.itertuples(index=False)])
        comm_ids = dict(raw.execute("SELECT commodity_code, commodity_id FROM commodities").fetchall())

        vars_ = clean[["commodity_code", "variety"]].drop_duplicates().sort_values(["commodity_code", "variety"])
        raw.cursor().executemany("INSERT INTO varieties (commodity_id, variety_name) VALUES (%s, %s)",
                                 [(comm_ids[int(c)], v) for c, v in vars_.itertuples(index=False)])
        var_ids = {(c, v): i for i, c, v in raw.execute(
            "SELECT v.variety_id, c.commodity_code, v.variety_name FROM varieties v JOIN commodities c USING (commodity_id)")}

        clean["market_id"] = [mkt_ids[k] for k in zip(clean["state"], clean["district"], clean["market"])]
        clean["variety_id"] = [var_ids[(int(c), v)] for c, v in zip(clean["commodity_code"], clean["variety"])]
        cols = ["arrival_date", "market_id", "variety_id", "grade", "min_price", "max_price", "modal_price"]
        buf = io.StringIO()
        clean[cols].to_csv(buf, index=False, header=False)
        buf.seek(0)
        with raw.cursor().copy(f"COPY price_records ({', '.join(cols)}) FROM STDIN WITH (FORMAT csv)") as cp:
            while chunk := buf.read(1 << 20):
                cp.write(chunk)
        raw.execute("ANALYZE")
        counts = {t: raw.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(t))).fetchone()[0]
                  for t in APP_TABLES}
    return counts
