"""Result-set equivalence for semantic correctness (not SQL string matching).

A prediction is equivalent to the reference when:
* it has the same number of rows;
* every reference column can be matched to a distinct predicted column with
  the same values (column names and column order are ignored; extra
  predicted columns are allowed);
* the rows, restricted to the matched columns, are the same multiset
  (or the same sequence when ``order_matters``).

Values are normalised: numbers compared with tolerance, dates/timestamps as
ISO dates, 'YYYY-MM' strings as the first of the month, strings trimmed and
case-folded.
"""
from __future__ import annotations

import datetime as dt
import itertools
import math
import re
from decimal import Decimal

import pandas as pd

_YM = re.compile(r"^\d{4}-\d{2}$")
_YMD = re.compile(r"^(\d{4}-\d{2}-\d{2})([ T]00:00:00(\+00(:00)?)?)?$")


def _norm(v):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    if v is pd.NaT:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float, Decimal)):
        return float(v)
    if isinstance(v, pd.Timestamp):
        return v.date().isoformat() if v == v.normalize() else v.isoformat()
    if isinstance(v, dt.datetime):
        return v.date().isoformat() if v.time() == dt.time(0) else v.isoformat()
    if isinstance(v, dt.date):
        return v.isoformat()
    s = str(v).strip()
    if _YM.match(s):
        return f"{s}-01"
    m = _YMD.match(s)
    if m:
        return m.group(1)
    try:
        return float(s)
    except ValueError:
        return s.casefold()


def _close(a, b, abs_tol: float, rel_tol: float) -> bool:
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, float) and isinstance(b, float):
        return abs(a - b) <= max(abs_tol, rel_tol * abs(b))
    return a == b


def _sort_key(v):
    if v is None:
        return (0, 0.0, "")
    if isinstance(v, float):
        return (1, v, "")
    return (2, 0.0, str(v))


def _column_values(df: pd.DataFrame, col_idx: int) -> list:
    return [_norm(v) for v in df.iloc[:, col_idx].tolist()]


def _same_multiset(a: list, b: list, abs_tol: float, rel_tol: float) -> bool:
    if len(a) != len(b):
        return False
    return all(_close(x, y, abs_tol, rel_tol) for x, y in zip(sorted(a, key=_sort_key), sorted(b, key=_sort_key)))


def results_equivalent(pred: pd.DataFrame | None, ref: pd.DataFrame, order_matters: bool = False,
                       abs_tol: float = 0.01, rel_tol: float = 1e-4) -> tuple[bool, str]:
    if pred is None:
        return False, "no predicted result"
    if len(pred) != len(ref):
        return False, f"row count differs (pred {len(pred)} vs ref {len(ref)})"
    if len(ref.columns) == 0:
        return True, "empty reference"
    if len(pred.columns) < len(ref.columns):
        return False, f"too few columns (pred {len(pred.columns)} vs ref {len(ref.columns)})"
    if len(ref) == 0:
        return True, "both empty"

    ref_cols = [_column_values(ref, i) for i in range(len(ref.columns))]
    pred_cols = [_column_values(pred, j) for j in range(len(pred.columns))]
    candidates = []
    for i, rc in enumerate(ref_cols):
        cands = [j for j, pc in enumerate(pred_cols) if _same_multiset(rc, pc, abs_tol, rel_tol)]
        if not cands:
            return False, f"no predicted column matches reference column {ref.columns[i]!r}"
        candidates.append(cands)

    ref_rows = list(zip(*ref_cols))
    tried = 0
    for assignment in itertools.product(*candidates):
        if len(set(assignment)) != len(assignment):
            continue
        tried += 1
        if tried > 5000:
            break
        pred_rows = list(zip(*[pred_cols[j] for j in assignment]))
        if order_matters:
            ok = all(all(_close(a, b, abs_tol, rel_tol) for a, b in zip(r1, r2))
                     for r1, r2 in zip(pred_rows, ref_rows))
        else:
            keyed_p = sorted(pred_rows, key=lambda r: tuple(_sort_key(v) for v in r))
            keyed_r = sorted(ref_rows, key=lambda r: tuple(_sort_key(v) for v in r))
            ok = all(all(_close(a, b, abs_tol, rel_tol) for a, b in zip(r1, r2))
                     for r1, r2 in zip(keyed_p, keyed_r))
        if ok:
            mapping = {ref.columns[i]: pred.columns[j] for i, j in enumerate(assignment)}
            return True, f"equivalent (column mapping {mapping})"
    return False, "columns match individually but rows do not line up"
