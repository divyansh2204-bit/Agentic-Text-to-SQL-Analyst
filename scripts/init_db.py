"""Create the database, schema and read-only role (ADMIN account, setup only).

    python scripts/init_db.py            # create db (if missing), (re)create schema, role
    python scripts/init_db.py --role-only

If READONLY_DB_PASSWORD is not set, a random one is generated and written to
.env (which is git-ignored).
"""
from __future__ import annotations

import argparse
import secrets
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from text2sql.config import PROJECT_ROOT, get_settings  # noqa: E402
from text2sql.db import setup  # noqa: E402
from text2sql.db.engine import admin_engine  # noqa: E402


def ensure_env_password() -> None:
    env = PROJECT_ROOT / ".env"
    if not env.exists():
        shutil.copy(PROJECT_ROOT / ".env.example", env)
    lines = env.read_text().splitlines()
    for i, line in enumerate(lines):
        if line.startswith("READONLY_DB_PASSWORD="):
            if line.split("=", 1)[1].strip():
                return
            lines[i] = f"READONLY_DB_PASSWORD={secrets.token_urlsafe(24)}"
            break
    else:
        lines.append(f"READONLY_DB_PASSWORD={secrets.token_urlsafe(24)}")
    env.write_text("\n".join(lines) + "\n")
    print("Generated READONLY_DB_PASSWORD in .env")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--role-only", action="store_true")
    args = ap.parse_args()
    ensure_env_password()
    import os
    from dotenv import load_dotenv
    load_dotenv(PROJECT_ROOT / ".env", override=True)
    settings = get_settings()
    if os.getenv("READONLY_DB_PASSWORD"):
        settings = get_settings(readonly_password=os.environ["READONLY_DB_PASSWORD"])

    if not args.role_only:
        created = setup.create_database(settings)
        print(f"Database {settings.db_name!r} {'created' if created else 'already exists'}")
        eng = admin_engine(settings)
        setup.apply_schema(eng)
        print("Schema applied (sql/schema.sql)")
    eng = admin_engine(settings)
    setup.create_readonly_role(eng, settings)
    print(f"Read-only role {settings.readonly_user!r} configured with SELECT on {', '.join(setup.APP_TABLES)}")


if __name__ == "__main__":
    main()
