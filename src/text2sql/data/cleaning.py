"""Profiling, standardisation and de-duplication of Agmarknet price CSVs.

Pipeline (see docs/ARCHITECTURE.md, "Data pipeline"):

1. ``read_raw_files``   - read every CSV as text, remember file + row number.
2. ``profile_raw``      - per-file profile (saved in the data-quality report).
3. ``build_market_aliases`` / ``build_commodity_aliases`` - reviewable mappings.
4. ``clean``            - whitespace, dates, numbers, mappings, validation, de-dup.
"""
from __future__ import annotations

import csv
import difflib
import re
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

EXPECTED_COLUMNS = [
    "Arrival_Date", "Commodity", "Commodity_Code", "District", "Grade", "Market",
    "Max_Price", "Min_Price", "Modal_Price", "State", "Variety",
]
TEXT_COLUMNS = ["Commodity", "District", "Grade", "Market", "State", "Variety"]
PRICE_COLUMNS = ["Min_Price", "Max_Price", "Modal_Price"]

# Every grade observed in the four source files (see data-quality report).
# Mirrored by the CHECK constraint in sql/schema.sql.
ALLOWED_GRADES = (
    "FAQ", "Non-FAQ", "Local", "Small", "Medium", "Large", "Ref grade-1", "Ref grade-2",
)

# Natural key of one observation after standardisation.
DEDUP_KEY = ["arrival_date", "state", "district", "market", "commodity_code", "variety", "grade"]

_WS = re.compile(r"\s+")
_APMC_PREFIX = re.compile(r"^APMC\s+", re.IGNORECASE)
_APMC_SUFFIX = re.compile(r"\s+APMC$", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Basic text helpers
# ---------------------------------------------------------------------------
def normalize_whitespace(value):
    """Trim and collapse internal whitespace. Non-strings pass through."""
    if not isinstance(value, str):
        return value
    return _WS.sub(" ", value).strip()


def strip_apmc_affix(name: str) -> str:
    """Remove a leading 'APMC ' or trailing ' APMC' (Agmarknet's 2025/26 renames)."""
    stripped = _APMC_SUFFIX.sub("", _APMC_PREFIX.sub("", name))
    return stripped.strip() or name


def canonical_market_name(raw_name: str) -> tuple[str, str]:
    """Return (canonical_name, rule) using only the *clear* automatic rules."""
    ws = normalize_whitespace(raw_name)
    canonical = strip_apmc_affix(ws)
    ws_changed = ws != raw_name
    apmc_changed = canonical != ws
    if ws_changed and apmc_changed:
        rule = "whitespace+apmc_affix"
    elif apmc_changed:
        rule = "apmc_affix"
    elif ws_changed:
        rule = "whitespace"
    else:
        rule = "identity"
    return canonical, rule


# ---------------------------------------------------------------------------
# Reading & profiling
# ---------------------------------------------------------------------------
def read_raw_files(paths: list[Path]) -> pd.DataFrame:
    """Read CSVs as strings (no type coercion) and attach provenance columns."""
    frames = []
    for path in sorted(paths):
        df = pd.read_csv(path, dtype=str, keep_default_na=False)
        missing = set(EXPECTED_COLUMNS) - set(df.columns)
        if missing:
            raise ValueError(f"{path.name}: missing columns {sorted(missing)}")
        df = df[EXPECTED_COLUMNS].copy()
        df["source_file"] = path.name
        df["source_row"] = range(2, len(df) + 2)  # 1-based, after header
        frames.append(df)
    if not frames:
        raise FileNotFoundError("No CSV files supplied")
    return pd.concat(frames, ignore_index=True)


def _parse_dates(series: pd.Series) -> pd.Series:
    return pd.to_datetime(series.map(normalize_whitespace), format="%d/%m/%Y", errors="coerce")


def profile_raw(raw: pd.DataFrame) -> dict:
    """Profile each source file before any cleaning (findings go in the report)."""
    profile: dict = {}
    for source, df in raw.groupby("source_file", sort=True):
        dates = _parse_dates(df["Arrival_Date"])
        prices = df[PRICE_COLUMNS].apply(pd.to_numeric, errors="coerce")
        names_per_code = (
            df.groupby("Commodity_Code")["Commodity"].unique().map(sorted)
        )
        multi_spell = {code: list(names) for code, names in names_per_code.items() if len(names) > 1}
        markets = (
            df.assign(_d=dates)
            .groupby("Market")["_d"].agg(["count", "min", "max"])
            .reset_index()
            .sort_values("Market")
        )
        raw_key = ["Arrival_Date", "Market", "Commodity", "Variety", "Grade"]
        profile[source] = {
            "rows": int(len(df)),
            "states": sorted(df["State"].unique().tolist()),
            "districts": sorted(df["District"].unique().tolist()),
            "empty_values_per_column": {
                c: int((df[c].map(normalize_whitespace) == "").sum()) for c in EXPECTED_COLUMNS
            },
            "invalid_dates": int(dates.isna().sum()),
            "date_min": None if dates.isna().all() else str(dates.min().date()),
            "date_max": None if dates.isna().all() else str(dates.max().date()),
            "non_numeric_prices": {c: int(prices[c].isna().sum()) for c in PRICE_COLUMNS},
            "non_positive_prices": {c: int((prices[c] <= 0).sum()) for c in PRICE_COLUMNS},
            "non_integer_prices": {c: int((prices[c] % 1 != 0).sum()) for c in PRICE_COLUMNS},
            "price_order_violations": int(
                ((prices["Min_Price"] > prices["Modal_Price"]) | (prices["Modal_Price"] > prices["Max_Price"])).sum()
            ),
            "grade_counts": df["Grade"].value_counts().to_dict(),
            "variety_other_pct": round(float((df["Variety"].map(normalize_whitespace) == "Other").mean() * 100), 1),
            "distinct_commodity_codes": int(df["Commodity_Code"].nunique()),
            "distinct_commodity_names": int(df["Commodity"].nunique()),
            "codes_with_multiple_spellings": multi_spell,
            "distinct_raw_market_names": int(df["Market"].nunique()),
            "raw_market_names_with_whitespace_issues": sorted(
                m for m in df["Market"].unique() if normalize_whitespace(m) != m
            ),
            "markets": [
                {
                    "raw_name": r.Market,
                    "rows": int(r["count"]),
                    "first_date": str(r["min"].date()) if pd.notna(r["min"]) else None,
                    "last_date": str(r["max"].date()) if pd.notna(r["max"]) else None,
                }
                for _, r in markets.iterrows()
            ],
            "rows_sharing_raw_key": int(df.duplicated(raw_key, keep=False).sum()),
            "exact_duplicate_rows": int(df.duplicated(EXPECTED_COLUMNS, keep=False).sum()),
        }
    return profile


# ---------------------------------------------------------------------------
# Reviewable mappings
# ---------------------------------------------------------------------------
# Generic words that carry no identity (market-type words, legal suffixes,
# administrative words and the district names themselves).
_GENERIC_WORDS = {
    "apmc", "agriculture", "agricultural", "produce", "market", "markets", "comitee", "committee", "yard",
    "krushi", "krishi", "utpann", "utpanna", "bajar", "bazar", "khajgi", "samati", "samiti", "sanchalit",
    "sanchal", "producer", "company", "co", "coltd", "ltd", "limited", "pvt", "farmers", "farmar", "farmer",
    "dist", "tal", "f", "v", "ff", "nashik", "nasik", "pune", "bengaluru", "bangalore", "kolar",
}
_SUBYARD = re.compile(r"^(?P<base>[^()]+)\((?P<sub>[^()]+)\)$")


def _tokens(name: str) -> list[str]:
    return [t for t in re.sub(r"[^a-z0-9 ]", " ", name.lower()).split() if t not in _GENERIC_WORDS]


def _is_subyard_pair(a: str, b: str) -> bool:
    """'Pune' vs 'Pune(Moshi)' or 'Pune(Moshi)' vs 'Pune(Pimpri)' are distinct yards
    (Agmarknet's `Main(Sub-yard)` naming convention)."""
    ma, mb = _SUBYARD.match(a), _SUBYARD.match(b)
    base_a = ma.group("base").strip() if ma else a
    base_b = mb.group("base").strip() if mb else b
    return base_a == base_b and bool(ma or mb)


def _merge_candidate_reason(a: str, b: str) -> str | None:
    """Heuristics that flag *possible* same-market pairs for human review.

    Deliberately permissive: a false flag costs a reviewer a few seconds,
    a missed flag silently splits one market's history in two.
    """
    if _is_subyard_pair(a, b):
        return None
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return None
    ja, jb = " ".join(ta), " ".join(tb)
    ratio = difflib.SequenceMatcher(None, ja, jb).ratio()
    if ratio >= 0.75 and ja[:3] == jb[:3]:
        return f"spelling similarity {ratio:.2f}"
    if ta[0] == tb[0] and len(ta[0]) >= 5:
        return f"same leading word '{ta[0]}'"
    shared = sorted({t for t in ta if len(t) >= 6} & {t for t in tb if len(t) >= 6})
    if shared:
        return f"shared word(s) {shared}"
    return None


def build_market_aliases(raw: pd.DataFrame) -> pd.DataFrame:
    """Build the reviewable raw→canonical market mapping.

    Only clear variants (whitespace, an 'APMC' prefix/suffix) are merged
    automatically. Groups that *look* like the same market under different
    wording are flagged ``needs_review`` and left unmerged.
    """
    dates = _parse_dates(raw["Arrival_Date"])
    stats = (
        raw.assign(_d=dates, _district=raw["District"].map(normalize_whitespace),
                   _state=raw["State"].map(normalize_whitespace))
        .groupby(["_state", "_district", "Market"])["_d"].agg(["count", "min", "max"])
        .reset_index()
    )
    rows = []
    for r in stats.itertuples(index=False):
        canonical, rule = canonical_market_name(r.Market)
        rows.append({
            "state": r._0, "district": r._1, "raw_name": r.Market, "canonical_name": canonical,
            "rule": rule, "confidence": "high", "review_note": "",
            "rows": int(r.count), "first_date": str(r.min.date()), "last_date": str(r.max.date()),
        })
    aliases = pd.DataFrame(rows)

    # Flag possible merges between *canonical* groups within a district.
    for district, grp in aliases.groupby("district"):
        canon = sorted(grp["canonical_name"].unique())
        notes: dict[str, list[str]] = {c: [] for c in canon}
        for i, a in enumerate(canon):
            for b in canon[i + 1:]:
                reason = _merge_candidate_reason(a, b)
                if reason:
                    notes[a].append(f"possibly same market as '{b}' ({reason})")
                    notes[b].append(f"possibly same market as '{a}' ({reason})")
        for c, msgs in notes.items():
            if msgs:
                mask = (aliases["district"] == district) & (aliases["canonical_name"] == c)
                aliases.loc[mask, "confidence"] = "needs_review"
                aliases.loc[mask, "review_note"] = "; ".join(msgs) + " - NOT merged"
    return aliases.sort_values(["state", "district", "canonical_name", "raw_name"]).reset_index(drop=True)


def build_commodity_aliases(raw: pd.DataFrame) -> pd.DataFrame:
    """One canonical name per Commodity_Code: the most frequent spelling (ties: alphabetical)."""
    df = raw.assign(name=raw["Commodity"].map(normalize_whitespace),
                    code=raw["Commodity_Code"].map(normalize_whitespace))
    counts = df.groupby(["code", "name"]).size().reset_index(name="rows")
    counts = counts.sort_values(["code", "rows", "name"], ascending=[True, False, True])
    canonical = counts.drop_duplicates("code").set_index("code")["name"]
    counts["canonical_name"] = counts["code"].map(canonical)
    counts["rule"] = counts.apply(
        lambda r: "canonical" if r["name"] == r["canonical_name"] else "spelling_variant_of_code", axis=1)
    counts["commodity_code"] = counts["code"].astype(int)
    out = counts.rename(columns={"name": "raw_name"})[
        ["commodity_code", "raw_name", "canonical_name", "rule", "rows"]]
    return out.sort_values(["commodity_code", "rule", "raw_name"]).reset_index(drop=True)


def write_mapping(df: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # QUOTE_ALL keeps trailing spaces in raw names visible and lossless.
    df.to_csv(path, index=False, quoting=csv.QUOTE_ALL)


def read_mapping(path: Path) -> pd.DataFrame:
    return pd.read_csv(path, dtype=str, keep_default_na=False)


# ---------------------------------------------------------------------------
# Cleaning
# ---------------------------------------------------------------------------
@dataclass
class CleanResult:
    clean: pd.DataFrame
    rejected: pd.DataFrame
    conflicts: pd.DataFrame
    stats: dict = field(default_factory=dict)


def clean(raw: pd.DataFrame, market_aliases: pd.DataFrame, commodity_aliases: pd.DataFrame) -> CleanResult:
    """Standardise, validate and de-duplicate raw rows.

    Rejected rows (bad date, non-numeric / non-positive prices,
    Min<=Modal<=Max violations, unknown grade) are quarantined with a reason.
    """
    stats: dict = {"input_rows": int(len(raw))}
    df = raw.copy()
    df["raw_market"] = df["Market"]  # exact raw value for alias lookup
    for col in TEXT_COLUMNS + ["Commodity_Code", "Arrival_Date"] + PRICE_COLUMNS:
        df[col] = df[col].map(normalize_whitespace)

    df["arrival_date"] = pd.to_datetime(df["Arrival_Date"], format="%d/%m/%Y", errors="coerce")
    for col in PRICE_COLUMNS:
        df[col.lower()] = pd.to_numeric(df[col], errors="coerce")
    df["commodity_code_num"] = pd.to_numeric(df["Commodity_Code"], errors="coerce")

    # Empty text fields -> missing. Variety/Grade are required by the schema.
    for col in TEXT_COLUMNS:
        df.loc[df[col] == "", col] = pd.NA

    reasons = pd.Series("", index=df.index)

    def flag(mask: pd.Series, reason: str) -> None:
        reasons.loc[mask & (reasons == "")] = reason

    flag(df["arrival_date"].isna(), "invalid_date")
    flag(df["commodity_code_num"].isna(), "invalid_commodity_code")
    for col in TEXT_COLUMNS:
        flag(df[col].isna(), f"missing_{col.lower()}")
    for col in PRICE_COLUMNS:
        flag(df[col.lower()].isna(), f"non_numeric_{col.lower()}")
    flag((df[["min_price", "max_price", "modal_price"]] <= 0).any(axis=1), "non_positive_price")
    flag((df["min_price"] > df["modal_price"]) | (df["modal_price"] > df["max_price"]),
         "price_order_violation(min<=modal<=max)")
    flag(~df["Grade"].isin(ALLOWED_GRADES), "unknown_grade")

    # Market mapping (exact raw value + district).
    m = market_aliases.set_index(["district", "raw_name"])["canonical_name"]
    keys = list(zip(df["District"], df["raw_market"]))
    df["market"] = [m.get(k) for k in keys]
    flag(df["market"].isna(), "market_not_in_alias_file")

    # Commodity canonicalisation by code.
    c = commodity_aliases.assign(commodity_code=commodity_aliases["commodity_code"].astype(int)) \
        .drop_duplicates("commodity_code").set_index("commodity_code")["canonical_name"]
    df["commodity"] = df["commodity_code_num"].map(c)
    flag(df["commodity"].isna() & df["commodity_code_num"].notna(), "commodity_code_not_in_alias_file")

    rejected = df[reasons != ""].assign(reject_reason=reasons[reasons != ""])
    df = df[reasons == ""].copy()

    df = df.rename(columns={"State": "state", "District": "district", "Variety": "variety", "Grade": "grade"})
    df["commodity_code"] = df["commodity_code_num"].astype(int)
    df["arrival_date"] = df["arrival_date"].dt.date
    df = df.sort_values(["source_file", "source_row"]).reset_index(drop=True)

    # De-duplicate on the natural key.
    in_group = df.duplicated(DEDUP_KEY, keep=False)
    groups = df[in_group]
    # A group is an "exact duplicate" group if all rows share one price triple;
    # otherwise it is a conflict (first occurrence kept, every row logged).
    if len(groups):
        group_ids = groups.groupby(DEDUP_KEY, sort=False).ngroup()
        price_sig = groups[["min_price", "max_price", "modal_price"]].astype(str).agg("|".join, axis=1)
        distinct_sigs = price_sig.groupby(group_ids).transform("nunique")
        conflict_rows = groups[distinct_sigs > 1].copy()
        conflict_rows["group_id"] = group_ids[distinct_sigs > 1]
        conflict_rows["kept"] = ~conflict_rows.duplicated(DEDUP_KEY, keep="first")
    else:
        conflict_rows = groups.assign(group_id=pd.Series(dtype=int), kept=pd.Series(dtype=bool))

    first = ~df.duplicated(DEDUP_KEY, keep="first")
    dropped = df[~first]
    dropped_exact = dropped.index.difference(conflict_rows.index)
    stats.update({
        "rejected_rows": int(len(rejected)),
        "reject_reasons": rejected["reject_reason"].value_counts().to_dict(),
        "rows_in_duplicate_groups": int(in_group.sum()),
        "exact_duplicates_dropped": int(len(dropped_exact)),
        "conflict_groups": int(conflict_rows["group_id"].nunique()) if len(conflict_rows) else 0,
        "conflicting_rows_dropped": int((~conflict_rows["kept"]).sum()) if len(conflict_rows) else 0,
    })
    df = df[first].copy()
    stats["output_rows"] = int(len(df))

    out_cols = ["arrival_date", "state", "district", "market", "commodity_code", "commodity",
                "variety", "grade", "min_price", "max_price", "modal_price", "source_file", "source_row"]
    conflict_cols = ["group_id", "kept"] + out_cols + ["raw_market"]
    reject_cols = ["reject_reason", "source_file", "source_row"] + EXPECTED_COLUMNS
    return CleanResult(
        clean=df[out_cols].reset_index(drop=True),
        rejected=rejected.rename(columns={"Market": "Market_ws"}).assign(Market=rejected["raw_market"])[reject_cols]
        .reset_index(drop=True),
        conflicts=conflict_rows[conflict_cols].sort_values(["group_id", "source_row"]).reset_index(drop=True)
        if len(conflict_rows) else pd.DataFrame(columns=conflict_cols),
        stats=stats,
    )


def functional_dependency_checks(clean_df: pd.DataFrame) -> dict:
    """Verify the dependencies the normalised schema relies on."""
    def violations(lhs: list[str], rhs: str) -> int:
        return int((clean_df.groupby(lhs)[rhs].nunique() > 1).sum())

    variety_commodities = clean_df.groupby("variety")["commodity_code"].nunique()
    return {
        "commodity_code -> commodity (violations)": violations(["commodity_code"], "commodity"),
        "commodity -> commodity_code (violations)": violations(["commodity"], "commodity_code"),
        "district -> state (violations)": violations(["district"], "state"),
        "(district, market) -> state (violations)": violations(["district", "market"], "state"),
        "market name -> district (violations, names reused across districts)": violations(["market"], "district"),
        "variety -> commodity (violations)": int((variety_commodities > 1).sum()),
        "variety names used by >1 commodity": variety_commodities[variety_commodities > 1]
        .sort_values(ascending=False).to_dict(),
        "distinct (commodity, variety) pairs": int(clean_df[["commodity_code", "variety"]].drop_duplicates().shape[0]),
        "distinct variety names": int(clean_df["variety"].nunique()),
    }
