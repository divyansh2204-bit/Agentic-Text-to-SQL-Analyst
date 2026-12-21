"""SQLAlchemy engine factories.

`admin_engine` is for setup scripts only. Agent code must use
`readonly_engine`, and the executor additionally verifies the connected
role is not privileged before running any model-generated SQL.
"""
from __future__ import annotations

from sqlalchemy import Engine, create_engine
from sqlalchemy.exc import OperationalError

from text2sql.config import Settings


def admin_engine(settings: Settings, database: str | None = None, autocommit: bool = False) -> Engine:
    kwargs = {"isolation_level": "AUTOCOMMIT"} if autocommit else {}
    return create_engine(settings.admin_url(database), pool_pre_ping=True, **kwargs)


def readonly_engine(settings: Settings, database: str | None = None) -> Engine:
    if settings.uses_database_url:
        return _url_readonly_engine(settings, database)
    return create_engine(
        settings.readonly_url(database),
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=2,
        # libpq options: server-side read-only default + timeout, even before
        # the per-transaction settings applied by the executor.
        connect_args={
            "options": f"-c default_transaction_read_only=on -c statement_timeout={settings.statement_timeout_ms}",
            "application_name": "text2sql-agent",
        },
    )


def _startup_options_rejected(error: Exception) -> bool:
    text = str(error).lower()
    return "startup parameter" in text or ("options" in text and "unsupported" in text)


def _url_readonly_engine(settings: Settings, database: str | None = None) -> Engine:
    """Live demo: full READONLY_DATABASE_URL (e.g. Neon, sslmode=require).

    Tries the same server-side startup options as locally. Some poolers reject startup
    options; then it connects without them. Nothing is lost: the role itself carries
    default_transaction_read_only and statement_timeout, and the executor always runs
    BEGIN READ ONLY + SET LOCAL statement_timeout.
    """
    url = settings.readonly_url(database)
    common = {"pool_pre_ping": True, "pool_size": 2, "max_overflow": 2, "pool_recycle": 300}
    base_args = {"application_name": "text2sql-agent", "connect_timeout": 15}
    options = {"options": f"-c default_transaction_read_only=on -c statement_timeout={settings.statement_timeout_ms}"}
    engine = create_engine(url, connect_args={**base_args, **options}, **common)
    try:
        with engine.connect():
            pass
        return engine
    except OperationalError as e:
        engine.dispose()
        if not _startup_options_rejected(e):
            raise
    return create_engine(url, connect_args=base_args, **common)
