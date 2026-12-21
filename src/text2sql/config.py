"""Central configuration loaded from environment variables / `.env`.

Two database URLs are kept strictly apart:

* ``ADMIN_DATABASE_URL`` - used ONLY by setup scripts (create database, schema,
  role, load data). Never used to run model-generated SQL.
* ``READONLY_DATABASE_URL`` (or the READONLY_* parts) - the dedicated read-only
  role used by the agent and the Streamlit app.

Live demo (``CLOUD_DEMO=1``): ``READONLY_DATABASE_URL`` (a full URL, e.g. Neon) replaces
the host/user parts, SQL attempts are capped at 2, and ChromaDB is built in a temp dir.
Without ``CLOUD_DEMO=1`` the URL is ignored, so a URL kept in .env never redirects the
local app or the test suite to the cloud database.
"""
from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env", override=False)


def _env(name: str, default: str | None = None) -> str | None:
    value = os.getenv(name)
    return value if value not in (None, "") else default


def _cloud_demo() -> bool:
    return (_env("CLOUD_DEMO", "0") or "0").strip().lower() in ("1", "true", "yes", "on")


def _chroma_dir() -> Path:
    """CHROMA_DIR if set; otherwise .chroma locally, a temp dir in the live demo."""
    if _env("CHROMA_DIR"):
        return PROJECT_ROOT / _env("CHROMA_DIR")
    return Path(tempfile.gettempdir()) / "text2sql_chroma" if _cloud_demo() else PROJECT_ROOT / ".chroma"


CLOUD_MAX_ATTEMPTS = 2
LOCAL_MAX_ATTEMPTS = 3


@dataclass(frozen=True)
class Settings:
    cloud_demo: bool = field(default_factory=_cloud_demo)
    # --- database -----------------------------------------------------------
    db_host: str = field(default_factory=lambda: _env("DB_HOST", "localhost"))
    db_port: int = field(default_factory=lambda: int(_env("DB_PORT", "5432")))
    db_name: str = field(default_factory=lambda: _env("DB_NAME", "agmarknet"))
    admin_user: str = field(default_factory=lambda: _env("ADMIN_DB_USER", os.getenv("USER", "postgres")))
    admin_password: str = field(default_factory=lambda: _env("ADMIN_DB_PASSWORD", ""))
    readonly_user: str = field(default_factory=lambda: _env("READONLY_DB_USER", "agmarknet_reader"))
    readonly_password: str = field(default_factory=lambda: _env("READONLY_DB_PASSWORD", ""))
    readonly_database_url: str = field(default_factory=lambda: _env("READONLY_DATABASE_URL", ""), repr=False)

    # --- query safety -------------------------------------------------------
    statement_timeout_ms: int = field(default_factory=lambda: int(_env("STATEMENT_TIMEOUT_MS", "5000")))
    max_result_rows: int = field(default_factory=lambda: int(_env("MAX_RESULT_ROWS", "500")))
    max_attempts: int = field(default_factory=lambda: int(_env(
        "MAX_SQL_ATTEMPTS", str(CLOUD_MAX_ATTEMPTS if _cloud_demo() else LOCAL_MAX_ATTEMPTS))))

    # --- LLM ----------------------------------------------------------------
    llm_provider: str = field(default_factory=lambda: _env("LLM_PROVIDER", "ollama"))
    ollama_base_url: str = field(default_factory=lambda: _env("OLLAMA_BASE_URL", "http://localhost:11434"))
    ollama_model: str = field(default_factory=lambda: _env("OLLAMA_MODEL", "qwen2.5-coder:7b"))
    llm_timeout_s: int = field(default_factory=lambda: int(_env("LLM_TIMEOUT_S", "120")))
    groq_model: str = field(default_factory=lambda: _env("GROQ_MODEL", "openai/gpt-oss-120b"))
    groq_fallback_model: str = field(default_factory=lambda: _env("GROQ_FALLBACK_MODEL", "openai/gpt-oss-20b"))
    groq_timeout_s: int = field(default_factory=lambda: int(_env("GROQ_TIMEOUT_S", "30")))

    # --- retrieval ----------------------------------------------------------
    chroma_dir: Path = field(default_factory=lambda: _chroma_dir())
    embedding_backend: str = field(default_factory=lambda: _env("EMBEDDING_BACKEND", "default"))
    top_k_schema: int = field(default_factory=lambda: int(_env("TOP_K_SCHEMA", "6")))
    top_k_examples: int = field(default_factory=lambda: int(_env("TOP_K_EXAMPLES", "3")))

    def __post_init__(self) -> None:
        if self.cloud_demo and self.max_attempts > CLOUD_MAX_ATTEMPTS:
            object.__setattr__(self, "max_attempts", CLOUD_MAX_ATTEMPTS)

    @property
    def uses_database_url(self) -> bool:
        return self.cloud_demo and bool(self.readonly_database_url)

    def _url(self, user: str, password: str, database: str | None = None) -> str:
        auth = user if not password else f"{user}:{password}"
        return f"postgresql+psycopg://{auth}@{self.db_host}:{self.db_port}/{database or self.db_name}"

    def admin_url(self, database: str | None = None) -> str:
        return self._url(self.admin_user, self.admin_password, database)

    def readonly_url(self, database: str | None = None) -> str:
        if self.uses_database_url:
            return normalize_database_url(self.readonly_database_url, database)
        return self._url(self.readonly_user, self.readonly_password, database)


def normalize_database_url(url: str, database: str | None = None) -> str:
    """postgres(ql):// URL -> SQLAlchemy psycopg URL with sslmode=require unless given."""
    from sqlalchemy.engine import make_url

    u = make_url(url.strip())
    if not u.drivername.startswith(("postgresql", "postgres")):
        raise ValueError("READONLY_DATABASE_URL must be a postgresql:// URL")
    u = u.set(drivername="postgresql+psycopg")
    if database:
        u = u.set(database=database)
    if "sslmode" not in u.query:
        u = u.update_query_dict({"sslmode": "require"})
    return u.render_as_string(hide_password=False)


def get_settings(**overrides) -> Settings:
    settings = Settings()
    if overrides:
        from dataclasses import replace
        settings = replace(settings, **overrides)
    return settings


RAW_DIR = PROJECT_ROOT / "data" / "raw"
REFERENCE_DIR = PROJECT_ROOT / "data" / "reference"
PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"
QUALITY_DIR = PROJECT_ROOT / "data" / "quality"
SQL_DIR = PROJECT_ROOT / "sql"
EVAL_DIR = PROJECT_ROOT / "evaluation"
