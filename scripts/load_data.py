"""Load data/processed/clean_prices.csv into PostgreSQL (ADMIN account, setup only).

Run scripts/prepare_data.py first.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from text2sql.config import PROCESSED_DIR, get_settings  # noqa: E402
from text2sql.db import setup  # noqa: E402
from text2sql.db.engine import admin_engine  # noqa: E402


def main() -> None:
    path = PROCESSED_DIR / "clean_prices.csv"
    if not path.exists():
        sys.exit(f"{path} not found - run scripts/prepare_data.py first")
    clean = pd.read_csv(path, dtype={"variety": str, "grade": str, "market": str})
    counts = setup.load_clean_data(admin_engine(get_settings()), clean)
    for t, n in counts.items():
        print(f"{t:15s} {n:>8,}")


if __name__ == "__main__":
    main()
