"""Result formatting, chart selection and result-equivalence tests (no database needed)."""
import datetime as dt

import pandas as pd

from text2sql.agent.graph import extract_sql, ungrounded_numbers
from text2sql.evaluation.compare import results_equivalent
from text2sql.presentation.charts import build_figure, choose_chart, fallback_explanation, format_result


# ---------------- chart selection ----------------
def test_time_series_gives_line_chart():
    df = pd.DataFrame({"month": [dt.date(2026, m, 1) for m in range(1, 6)], "avg_modal_price": [1.0, 2, 3, 4, 5],
                       "records": [10, 11, 12, 13, 14]})
    spec, _ = choose_chart(df)
    assert spec.kind == "line" and spec.x == "month" and spec.y == ["avg_modal_price"]
    assert build_figure(df, spec) is not None


def test_time_series_with_series_column():
    df = pd.DataFrame({"month": [dt.date(2026, m, 1) for m in (1, 2)] * 2, "district_name": ["A", "A", "B", "B"],
                       "avg_modal_price": [1.0, 2, 3, 4]})
    spec, _ = choose_chart(df)
    assert spec.kind == "line" and spec.color == "district_name"


def test_wide_comparison_plots_multiple_measures():
    df = pd.DataFrame({"month": [dt.date(2026, m, 1) for m in (1, 2, 3)], "nashik_avg_modal_price": [1.0, 2, 3],
                       "pune_avg_modal_price": [2.0, 3, 4]})
    spec, _ = choose_chart(df)
    assert spec.kind == "line" and len(spec.y) == 2
    assert build_figure(df, spec) is not None


def test_category_gives_bar_chart():
    df = pd.DataFrame({"market_name": ["A", "B", "C"], "avg_modal_price": [3.0, 2.0, 1.0]})
    spec, _ = choose_chart(df)
    assert spec.kind == "bar" and spec.x == "market_name"


def test_single_row_no_chart():
    spec, reason = choose_chart(pd.DataFrame({"avg_modal_price": [123.4]}))
    assert spec is None and "Single-row" in reason


def test_no_numeric_no_chart():
    spec, reason = choose_chart(pd.DataFrame({"district_name": ["A", "B"]}))
    assert spec is None and "numeric" in reason


def test_too_many_categories_no_chart():
    df = pd.DataFrame({"commodity_name": [f"c{i}" for i in range(60)], "avg_modal_price": range(60)})
    spec, reason = choose_chart(df)
    assert spec is None and "too many" in reason


def test_id_columns_not_used_as_measures():
    df = pd.DataFrame({"market_id": [1, 2], "market_name": ["A", "B"]})
    spec, _ = choose_chart(df)
    assert spec is None


def test_empty_result_no_chart():
    assert choose_chart(pd.DataFrame())[0] is None


def test_format_result_rounds_floats():
    out = format_result(pd.DataFrame({"x": [1.23456], "y": ["a"]}))
    assert out["x"].iloc[0] == 1.23 and out["y"].iloc[0] == "a"


def test_fallback_explanation():
    assert "no rows" in fallback_explanation(pd.DataFrame())
    text = fallback_explanation(pd.DataFrame({"a": [1, 2]}), truncated=True)
    assert "2 rows" in text and "truncated" in text


# ---------------- explanation grounding ----------------
def test_ungrounded_numbers_detected_and_rounding_tolerated():
    df = pd.DataFrame({"month": ["2026-01-01"], "avg_modal_price": [2185.71]})
    assert ungrounded_numbers("Average was Rs 2,185.71 (about 2,186) in January 2026.", df) == []
    assert ungrounded_numbers("Average was Rs 3,000.", df) == ["3,000"]


def test_extract_sql_variants():
    assert extract_sql("```sql\nSELECT 1\n```") == "SELECT 1"
    assert extract_sql("Here you go:\nSELECT a FROM b") == "SELECT a FROM b"
    assert extract_sql("```\nWITH x AS (SELECT 1) SELECT * FROM x\n```").startswith("WITH")


# ---------------- result equivalence ----------------
REF = pd.DataFrame({"district_name": ["Pune", "Nashik"], "avg_modal_price": [1627.28, 1262.97]})


def test_equivalent_ignores_column_names_order_and_row_order():
    pred = pd.DataFrame({"avg": [1262.97, 1627.28], "district": ["Nashik", "Pune"]})
    assert results_equivalent(pred, REF)[0]


def test_equivalent_allows_extra_columns_and_rounding():
    pred = pd.DataFrame({"d": ["Pune", "Nashik"], "avg": [1627.2801, 1262.9712], "records": [1, 2]})
    assert results_equivalent(pred, REF)[0]


def test_wrong_values_not_equivalent():
    pred = pd.DataFrame({"d": ["Pune", "Nashik"], "avg": [1700.0, 1262.97]})
    ok, reason = results_equivalent(pred, REF)
    assert not ok and "no predicted column" in reason


def test_rows_must_line_up():
    pred = pd.DataFrame({"d": ["Pune", "Nashik"], "avg": [1262.97, 1627.28]})  # values swapped between rows
    ok, reason = results_equivalent(pred, REF)
    assert not ok and "line up" in reason


def test_row_count_mismatch():
    assert not results_equivalent(REF.head(1), REF)[0]


def test_missing_column_not_equivalent():
    assert not results_equivalent(REF[["district_name"]], REF)[0]


def test_dates_and_month_strings_normalised():
    ref = pd.DataFrame({"month": [dt.date(2026, 1, 1)], "n": [5]})
    pred = pd.DataFrame({"month": ["2026-01"], "n": [5.0]})
    assert results_equivalent(pred, ref)[0]
    pred2 = pd.DataFrame({"month": [pd.Timestamp("2026-01-01")], "n": [5]})
    assert results_equivalent(pred2, ref)[0]


def test_order_matters_flag():
    pred = REF.iloc[::-1].reset_index(drop=True)
    assert results_equivalent(pred, REF, order_matters=False)[0]
    assert not results_equivalent(pred, REF, order_matters=True)[0]


def test_case_insensitive_strings_and_null_handling():
    ref = pd.DataFrame({"m": ["Jan", "Feb"], "pct": [None, 2.5]})
    pred = pd.DataFrame({"m": ["jan", "FEB"], "pct": [float("nan"), 2.5]})
    assert results_equivalent(pred, ref)[0]


def test_column_location_hint():
    from text2sql.agent.graph import column_location_hint
    assert "belongs to table price_records" in column_location_hint("column v.grade does not exist")
    assert "commodities" in column_location_hint("column p.commodity_name does not exist")
    assert "Similar" in column_location_hint('column "commodity" does not exist')
    assert column_location_hint("syntax error") == ""
