"""Data cleaning, profiling and mapping tests (SYNTHETIC data, no database needed)."""
import datetime as dt

import pandas as pd
import pytest

from text2sql.data import cleaning


@pytest.mark.parametrize("raw,expected", [
    ("  Nasik  APMC ", "Nasik APMC"),
    ("Premium Krushi Utpanna Bazar  APMC", "Premium Krushi Utpanna Bazar APMC"),
    ("Onion", "Onion"),
    ("\tRed\n", "Red"),
])
def test_normalize_whitespace(raw, expected):
    assert cleaning.normalize_whitespace(raw) == expected


@pytest.mark.parametrize("raw,canonical,rule", [
    ("Nasik", "Nasik", "identity"),
    ("Nasik APMC", "Nasik", "apmc_affix"),
    ("APMC Nasik", "Nasik", "apmc_affix"),
    ("APMC Nasik ", "Nasik", "whitespace+apmc_affix"),
    ("Lasalgaon(Niphad) ", "Lasalgaon(Niphad)", "whitespace"),
    ("Binny Mill (FF&V) Bengaluru APMC", "Binny Mill (FF&V) Bengaluru", "apmc_affix"),
])
def test_canonical_market_name(raw, canonical, rule):
    assert cleaning.canonical_market_name(raw) == (canonical, rule)


def test_market_aliases_merge_only_clear_variants(synthetic_raw):
    aliases = cleaning.build_market_aliases(synthetic_raw)
    rt = aliases[aliases["raw_name"].str.contains("Rivertown") & ~aliases["raw_name"].str.contains(r"\(")]
    assert set(rt["canonical_name"]) == {"Rivertown"}
    assert set(rt["raw_name"]) == {"Rivertown", "Rivertown APMC", "APMC Rivertown "}
    # Sub-yard stays separate and is not flagged.
    east = aliases[aliases["raw_name"] == "Rivertown(East)"].iloc[0]
    assert east["canonical_name"] == "Rivertown(East)"
    assert east["confidence"] == "high"


def test_uncertain_market_merge_flagged_not_merged(synthetic_raw):
    aliases = cleaning.build_market_aliases(synthetic_raw)
    seaview = aliases[aliases["raw_name"].str.startswith("Seaview")]
    assert len(seaview) == 2
    assert seaview["canonical_name"].nunique() == 2, "uncertain merge must be left unmerged"
    assert set(seaview["confidence"]) == {"needs_review"}
    assert seaview["review_note"].str.contains("NOT merged").all()


def test_subyard_pair_detection():
    assert cleaning._is_subyard_pair("Pune", "Pune(Moshi)")
    assert cleaning._is_subyard_pair("Pune(Moshi)", "Pune(Pimpri)")
    assert not cleaning._is_subyard_pair("Binny Mill (F&V), Bengaluru", "Binny Mill (FF&V) Bengaluru")
    assert cleaning._merge_candidate_reason("Chandvad", "Chandwad") is not None
    assert cleaning._merge_candidate_reason("Malegaon", "Pimpalgaon") is None


def test_commodity_canonical_name_per_code(synthetic_raw):
    aliases = cleaning.build_commodity_aliases(synthetic_raw)
    code8 = aliases[aliases["commodity_code"] == 8]
    assert len(code8) == 2
    assert code8["canonical_name"].nunique() == 1
    counts = synthetic_raw.assign(n=synthetic_raw["Commodity"].map(cleaning.normalize_whitespace)) \
        .query("Commodity_Code == '8'")["n"].value_counts()
    assert code8["canonical_name"].iloc[0] == counts.idxmax()


def test_dates_parsed_as_day_first(synthetic_clean):
    clean = synthetic_clean.clean
    assert isinstance(clean["arrival_date"].iloc[0], dt.date)
    assert set(pd.to_datetime(clean["arrival_date"]).dt.day.unique()) <= {1, 10, 17, 20}
    assert dt.date(2025, 6, 17) in set(clean["arrival_date"])  # planted '17/06/2025' -> 17 June


def test_invalid_rows_rejected_with_reason(synthetic_clean):
    reasons = set(synthetic_clean.rejected["reject_reason"])
    assert "non_positive_price" in reasons
    assert "price_order_violation(min<=modal<=max)" in reasons
    clean = synthetic_clean.clean
    assert (clean[["min_price", "max_price", "modal_price"]] > 0).all().all()
    assert (clean["min_price"] <= clean["modal_price"]).all() and (clean["modal_price"] <= clean["max_price"]).all()


def test_bad_date_and_non_numeric_rejected():
    raw = pd.DataFrame([{
        "Arrival_Date": "31/02/2025", "Commodity": "Onion", "Commodity_Code": "23", "District": "D", "Grade": "FAQ",
        "Market": "M", "Max_Price": "10", "Min_Price": "5", "Modal_Price": "7", "State": "S", "Variety": "Red",
        "source_file": "x.csv", "source_row": 2,
    }, {
        "Arrival_Date": "01/02/2025", "Commodity": "Onion", "Commodity_Code": "23", "District": "D", "Grade": "FAQ",
        "Market": "M", "Max_Price": "ten", "Min_Price": "5", "Modal_Price": "7", "State": "S", "Variety": "Red",
        "source_file": "x.csv", "source_row": 3,
    }])
    res = cleaning.clean(raw, cleaning.build_market_aliases(raw.iloc[[1]]), cleaning.build_commodity_aliases(raw))
    assert len(res.clean) == 0
    assert set(res.rejected["reject_reason"]) == {"invalid_date", "non_numeric_max_price"}


def test_whitespace_cleaned_in_output(synthetic_clean):
    clean = synthetic_clean.clean
    for col in ["state", "district", "market", "commodity", "variety", "grade"]:
        assert (clean[col] == clean[col].str.strip()).all()
        assert not clean[col].str.contains("  ").any()


def test_deduplication_exact_and_conflicts(synthetic_clean):
    stats = synthetic_clean.stats
    clean = synthetic_clean.clean
    assert not clean.duplicated(cleaning.DEDUP_KEY).any()
    assert stats["exact_duplicates_dropped"] >= 1
    assert stats["conflict_groups"] >= 1
    conflicts = synthetic_clean.conflicts
    # Every conflict group logs all rows and keeps exactly one (the first occurrence).
    kept = conflicts.groupby("group_id")["kept"].sum()
    assert (kept == 1).all()
    first_rows = conflicts.sort_values(["source_file", "source_row"]).groupby("group_id").head(1)
    assert first_rows["kept"].all()
    assert stats["output_rows"] == len(clean)


def test_unknown_market_is_rejected(synthetic_raw):
    aliases = cleaning.build_market_aliases(synthetic_raw)
    aliases = aliases[aliases["raw_name"] != "Hillgate"]
    res = cleaning.clean(synthetic_raw, aliases, cleaning.build_commodity_aliases(synthetic_raw))
    assert "market_not_in_alias_file" in set(res.rejected["reject_reason"])


def test_profile_reports_planted_issues(synthetic_raw):
    profile = cleaning.profile_raw(synthetic_raw)
    alpha = profile["SYNTHETIC_alphadist.csv"]
    assert alpha["invalid_dates"] == 0
    assert "8" in alpha["codes_with_multiple_spellings"]
    assert "APMC Rivertown " in alpha["raw_market_names_with_whitespace_issues"]
    assert alpha["exact_duplicate_rows"] == 2
    assert alpha["non_positive_prices"]["Min_Price"] >= 1


def test_functional_dependencies(synthetic_clean):
    fd = cleaning.functional_dependency_checks(synthetic_clean.clean)
    assert fd["commodity_code -> commodity (violations)"] == 0
    assert fd["commodity -> commodity_code (violations)"] == 0
    assert fd["district -> state (violations)"] == 0
    # 'Other' is shared by several commodities -> variety alone does not determine commodity.
    assert fd["variety -> commodity (violations)"] >= 1
    assert "Other" in fd["variety names used by >1 commodity"]
