"""Profile, clean and de-duplicate the raw Agmarknet CSVs.

Usage:
    python scripts/prepare_data.py                 # uses existing alias files if present
    python scripts/prepare_data.py --regenerate-aliases

Outputs:
    data/reference/market_aliases.csv      (reviewable; edits are respected on re-run)
    data/reference/commodity_aliases.csv
    data/processed/clean_prices.csv        (input for scripts/load_data.py; not committed)
    data/quality/DATA_QUALITY_REPORT.md, profile.json, rejected_rows.csv, duplicate_conflicts.csv
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from text2sql.config import PROCESSED_DIR, QUALITY_DIR, RAW_DIR, REFERENCE_DIR  # noqa: E402
from text2sql.data import cleaning  # noqa: E402
from text2sql.data.report import render_report  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--raw-dir", type=Path, default=RAW_DIR)
    ap.add_argument("--regenerate-aliases", action="store_true",
                    help="Rebuild alias files from the raw data (overwrites manual edits).")
    args = ap.parse_args()

    files = sorted(args.raw_dir.glob("*.csv"))
    if not files:
        sys.exit(f"No CSV files in {args.raw_dir}. See README 'Getting the data'.")
    print(f"Reading {len(files)} files: {[f.name for f in files]}")
    raw = cleaning.read_raw_files(files)

    profile = cleaning.profile_raw(raw)

    market_path = REFERENCE_DIR / "market_aliases.csv"
    commodity_path = REFERENCE_DIR / "commodity_aliases.csv"
    if args.regenerate_aliases or not market_path.exists():
        cleaning.write_mapping(cleaning.build_market_aliases(raw), market_path)
        print(f"Wrote {market_path}")
    if args.regenerate_aliases or not commodity_path.exists():
        cleaning.write_mapping(cleaning.build_commodity_aliases(raw), commodity_path)
        print(f"Wrote {commodity_path}")
    market_aliases = cleaning.read_mapping(market_path)
    commodity_aliases = cleaning.read_mapping(commodity_path)

    result = cleaning.clean(raw, market_aliases, commodity_aliases)
    fd = cleaning.functional_dependency_checks(result.clean)

    PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
    QUALITY_DIR.mkdir(parents=True, exist_ok=True)
    result.clean.to_csv(PROCESSED_DIR / "clean_prices.csv", index=False)
    result.rejected.to_csv(QUALITY_DIR / "rejected_rows.csv", index=False)
    result.conflicts.to_csv(QUALITY_DIR / "duplicate_conflicts.csv", index=False)
    (QUALITY_DIR / "profile.json").write_text(json.dumps(
        {"profile": profile, "cleaning": result.stats, "functional_dependencies": fd}, indent=2, default=str))
    report = render_report(profile, result.stats, fd, market_aliases, commodity_aliases,
                           result.conflicts, result.rejected)
    (QUALITY_DIR / "DATA_QUALITY_REPORT.md").write_text(report)
    print(json.dumps(result.stats, indent=2))
    print("FD checks:", {k: v for k, v in fd.items() if "violations" in k})


if __name__ == "__main__":
    main()
