"""SQLAlchemy engine factories.

`admin_engine` is for setup scripts only. Agent code must use
`readonly_engine`, and the executor additionally verifies the connected
role is not privileged before running any model-generated SQL.
"""
from __future__ import annotations

from sqlalchemy import Engine, create_engine

from text2sql.config import Settings


def admin_engine(settings: Settings, database: str | None = None, autocommit: bool = False) -> Engine:
    kwargs = {"isolation_level": "AUTOCOMMIT"} if autocommit else {}
    return create_engine(settings.admin_url(database), pool_pre_ping=True, **kwargs)


def readonly_engine(settings: Settings, database: str | None = None) -> Engine:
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
