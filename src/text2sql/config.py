"""Central configuration loaded from environment variables / `.env`.

Two database URLs are kept strictly apart:

* ``ADMIN_DATABASE_URL`` - used ONLY by setup scripts (create database, schema,
  role, load data). Never used to run model-generated SQL.
* ``READONLY_DATABASE_URL`` (or the READONLY_* parts) - the dedicated read-only
  role used by the agent and the Streamlit app.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env", override=False)


def _env(name: str, default: str | None = None) -> str | None:
    value = os.getenv(name)
    return value if value not in (None, "") else default


@dataclass(frozen=True)
class Settings:
    # --- database -----------------------------------------------------------
    db_host: str = field(default_factory=lambda: _env("DB_HOST", "localhost"))
    db_port: int = field(default_factory=lambda: int(_env("DB_PORT", "5432")))
    db_name: str = field(default_factory=lambda: _env("DB_NAME", "agmarknet"))
    admin_user: str = field(default_factory=lambda: _env("ADMIN_DB_USER", os.getenv("USER", "postgres")))
    admin_password: str = field(default_factory=lambda: _env("ADMIN_DB_PASSWORD", ""))
    readonly_user: str = field(default_factory=lambda: _env("READONLY_DB_USER", "agmarknet_reader"))
    readonly_password: str = field(default_factory=lambda: _env("READONLY_DB_PASSWORD", ""))

    # --- query safety -------------------------------------------------------
    statement_timeout_ms: int = field(default_factory=lambda: int(_env("STATEMENT_TIMEOUT_MS", "5000")))
    max_result_rows: int = field(default_factory=lambda: int(_env("MAX_RESULT_ROWS", "500")))
    max_attempts: int = field(default_factory=lambda: int(_env("MAX_SQL_ATTEMPTS", "3")))

    # --- LLM ----------------------------------------------------------------
    llm_provider: str = field(default_factory=lambda: _env("LLM_PROVIDER", "ollama"))
    ollama_base_url: str = field(default_factory=lambda: _env("OLLAMA_BASE_URL", "http://localhost:11434"))
    ollama_model: str = field(default_factory=lambda: _env("OLLAMA_MODEL", "qwen2.5-coder:7b"))
    llm_timeout_s: int = field(default_factory=lambda: int(_env("LLM_TIMEOUT_S", "120")))

    # --- retrieval ----------------------------------------------------------
    chroma_dir: Path = field(default_factory=lambda: PROJECT_ROOT / _env("CHROMA_DIR", ".chroma"))
    embedding_backend: str = field(default_factory=lambda: _env("EMBEDDING_BACKEND", "default"))
    top_k_schema: int = field(default_factory=lambda: int(_env("TOP_K_SCHEMA", "6")))
    top_k_examples: int = field(default_factory=lambda: int(_env("TOP_K_EXAMPLES", "3")))

    def _url(self, user: str, password: str, database: str | None = None) -> str:
        auth = user if not password else f"{user}:{password}"
        return f"postgresql+psycopg://{auth}@{self.db_host}:{self.db_port}/{database or self.db_name}"

    def admin_url(self, database: str | None = None) -> str:
        return self._url(self.admin_user, self.admin_password, database)

    def readonly_url(self, database: str | None = None) -> str:
        return self._url(self.readonly_user, self.readonly_password, database)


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
