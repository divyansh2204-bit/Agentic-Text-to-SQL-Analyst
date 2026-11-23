"""Chart selection and result formatting.

`choose_chart` only proposes a chart when the shape of the result supports
one; otherwise it returns None with a reason (shown in the UI) - no
meaningless visualisations for single values, wide tables or ID columns.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import asdict, dataclass, field

import pandas as pd

TIME_NAMES = {"month", "arrival_date", "date", "day", "week", "year_month", "period", "quarter"}
ID_LIKE_SUFFIXES = ("_id", "_code")
ID_LIKE_NAMES = {"rnk", "rank", "row_number", "rn", "year", "yr"}
MAX_BAR_CATEGORIES = 40
MAX_COLOR_CATEGORIES = 12


@dataclass
class ChartSpec:
    kind: str                     # line | bar
    x: str
    y: list[str]
    color: str | None = None
    title: str = ""
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def _is_temporal(s: pd.Series) -> bool:
    if pd.api.types.is_datetime64_any_dtype(s):
        return True
    non_null = s.dropna()
    return len(non_null) > 0 and all(isinstance(v, (dt.date, dt.datetime, pd.Timestamp)) for v in non_null.head(20))


def _numeric_value_columns(df: pd.DataFrame) -> list[str]:
    cols = []
    for c in df.columns:
        lc = c.lower()
        if lc.endswith(ID_LIKE_SUFFIXES) or lc in ID_LIKE_NAMES:
            continue
        if pd.api.types.is_numeric_dtype(df[c]) and not pd.api.types.is_bool_dtype(df[c]):
            cols.append(c)
    return cols


def _categorical_columns(df: pd.DataFrame) -> list[str]:
    cats = []
    for c in df.columns:
        lc = c.lower()
        if _is_temporal(df[c]):
            continue
        if df[c].dtype == object or lc in {"year", "yr"} or pd.api.types.is_string_dtype(df[c]):
            cats.append(c)
    return cats


def _pick_measures(values: list[str]) -> list[str]:
    """Prefer price-like measures; never mix prices with percentages/counts on one axis."""
    price_like = [c for c in values if "price" in c.lower() or c.lower().startswith("avg")]
    if price_like:
        return price_like[:4]
    return values[:1]


def choose_chart(df: pd.DataFrame | None) -> tuple[ChartSpec | None, str]:
    if df is None or df.empty:
        return None, "No rows to chart."
    if len(df) == 1:
        return None, "Single-row result: shown as a table, a chart would add nothing."
    values = _numeric_value_columns(df)
    if not values:
        return None, "No numeric measure in the result."
    temporal = [c for c in df.columns if _is_temporal(df[c]) or (c.lower() in TIME_NAMES and not
                                                                    pd.api.types.is_numeric_dtype(df[c]))]
    cats = [c for c in _categorical_columns(df) if c not in temporal]

    if temporal:
        x = temporal[0]
        color = next((c for c in cats if 1 < df[c].nunique() <= MAX_COLOR_CATEGORIES), None)
        if cats and color is None and any(df[c].nunique() > MAX_COLOR_CATEGORIES for c in cats):
            return None, "Too many series for a readable line chart."
        if df[x].nunique() < 2:
            return None, "Only one time point."
        measures = _pick_measures(values)
        if color:
            measures = measures[:1]
        return ChartSpec("line", x, measures, color, title=f"{', '.join(measures)} by {x}"), "time series"

    if cats:
        x = cats[0]
        if df[x].nunique() > MAX_BAR_CATEGORIES:
            return None, f"{df[x].nunique()} categories - too many for a readable bar chart."
        color = None
        if len(cats) > 1 and 1 < df[cats[1]].nunique() <= MAX_COLOR_CATEGORIES:
            color = cats[1]
        elif df[x].duplicated().any():
            return None, "Repeated categories without a second grouping column - table is clearer."
        measures = _pick_measures(values)[:1] if color else _pick_measures(values)[:2]
        return ChartSpec("bar", x, measures, color, title=f"{', '.join(measures)} by {x}"), "category comparison"

    return None, "No category or time column to plot against."


def build_figure(df: pd.DataFrame, spec: ChartSpec):
    import plotly.express as px

    data = df.copy()
    if spec.kind == "line":
        data = data.sort_values(spec.x)
        if len(spec.y) > 1:
            long = data.melt(id_vars=[spec.x], value_vars=spec.y, var_name="series", value_name="value")
            fig = px.line(long, x=spec.x, y="value", color="series", markers=True, title=spec.title)
        else:
            fig = px.line(data, x=spec.x, y=spec.y[0], color=spec.color, markers=True, title=spec.title)
    else:
        if len(spec.y) > 1:
            long = data.melt(id_vars=[spec.x], value_vars=spec.y, var_name="series", value_name="value")
            fig = px.bar(long, x=spec.x, y="value", color="series", barmode="group", title=spec.title)
        else:
            fig = px.bar(data, x=spec.x, y=spec.y[0], color=spec.color,
                         barmode="group" if spec.color else "relative", title=spec.title)
    fig.update_layout(margin=dict(l=10, r=10, t=50, b=10), legend_title_text="")
    return fig


def format_result(df: pd.DataFrame) -> pd.DataFrame:
    """Display formatting: round floats to 2 dp; keep everything else."""
    out = df.copy()
    for c in out.columns:
        if pd.api.types.is_float_dtype(out[c]):
            out[c] = out[c].round(2)
    return out


def fallback_explanation(df: pd.DataFrame, truncated: bool = False) -> str:
    """Deterministic summary used when the LLM explanation is unavailable."""
    if df is None or df.empty:
        return "The query ran successfully but returned no rows for these filters."
    n = len(df)
    first = df.iloc[0]
    parts = [f"The query returned {n} row{'s' if n != 1 else ''}"
             + (" (truncated to the row limit)" if truncated else "") + "."]
    shown = ", ".join(f"{c} = {first[c]}" for c in df.columns[:4])
    parts.append(f"First row: {shown}.")
    return " ".join(parts)
