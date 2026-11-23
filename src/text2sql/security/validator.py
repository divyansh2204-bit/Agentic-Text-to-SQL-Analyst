"""AST-based SQL safety validation with SQLGlot.

Policy (allow-list first, deny-list as a second net):

1. Exactly one statement; it must parse in the PostgreSQL dialect.
2. Root must be a SELECT or a set operation (UNION / INTERSECT / EXCEPT) of SELECTs.
   CTEs (WITH) are allowed only if every CTE body is itself read-only.
3. No DML/DDL/DCL/utility node anywhere in the tree (INSERT, UPDATE, DELETE,
   MERGE, CREATE, DROP, ALTER, TRUNCATE, GRANT, COPY, SET, transaction
   control, unparsed commands such as VACUUM/EXPLAIN), no SELECT INTO,
   no row locks (FOR UPDATE / FOR SHARE).
4. Only the six application tables (plus the query's own CTE names) may be
   referenced; schema qualifiers other than `public` are rejected, which
   blocks pg_catalog / information_schema.
5. Functions: anything matching the deny-list (pg_*, lo_*, dblink*,
   set_config, *_to_xml, ...) is rejected; functions SQLGlot does not know
   (parsed as "Anonymous") must be on an explicit allow-list.
6. The SQL that is executed is re-rendered from the validated AST, with a
   LIMIT enforced, so what runs is exactly what was checked.

The database role is read-only as well (sql/roles.sql); this validator is
defence in depth, not the only control.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

logging.getLogger("sqlglot").setLevel(logging.ERROR)

ALLOWED_TABLES = frozenset({"states", "districts", "markets", "commodities", "varieties", "price_records"})
ALLOWED_SCHEMAS = frozenset({"", "public"})

# Node types that must never appear anywhere in a query tree.
_FORBIDDEN_NODE_NAMES = (
    "Insert", "Update", "Delete", "Merge", "Create", "Drop", "Alter", "AlterTable", "TruncateTable",
    "Grant", "Revoke", "Copy", "Set", "SetItem", "Transaction", "Commit", "Rollback", "Command",
    "Use", "Pragma", "Describe", "Analyze", "Into", "Lock", "LoadData", "Attach", "Detach",
    "Kill", "Refresh", "Cache", "Uncache",
)
FORBIDDEN_NODES = tuple(getattr(exp, n) for n in _FORBIDDEN_NODE_NAMES if hasattr(exp, n))

DENIED_FUNCTION_PATTERNS = [
    r"^pg_", r"^lo_", r"^dblink", r"^set_config$", r"^current_setting$", r"_to_xml(schema)?$",
    r"^query_to_", r"^xml", r"^txid_", r"^nextval$", r"^setval$", r"^currval$", r"^lastval$",
    r"^version$", r"^inet_", r"^has_.*_privilege$", r"^copy", r"^ts_debug$",
    r"^to_regclass$", r"^to_regproc",
]
_DENIED_RE = re.compile("|".join(DENIED_FUNCTION_PATTERNS), re.IGNORECASE)

# PostgreSQL functions SQLGlot parses as `Anonymous` that are safe for analytics.
ALLOWED_ANONYMOUS_FUNCTIONS = frozenset({
    "make_date", "age", "date_part", "justify_days", "justify_interval", "to_number", "initcap",
    "btrim", "ltrim", "rtrim", "replace", "translate", "regexp_replace", "regexp_match", "split_part",
    "width_bucket", "percentile_cont", "percentile_disc", "mode", "rank", "dense_rank", "percent_rank",
    "cume_dist", "ntile", "row_number", "lag", "lead", "first_value", "last_value", "nth_value",
    "generate_series", "string_agg", "array_agg", "bool_and", "bool_or", "every", "num_nonnulls",
    "num_nulls", "isfinite", "make_interval", "date_bin", "trunc", "sign", "div", "mod", "scale",
    "stddev_samp", "stddev_pop", "var_samp", "var_pop", "regr_slope", "regr_intercept", "regr_r2",
    "covar_pop", "covar_samp", "corr", "unnest", "array_length", "cardinality", "concat_ws",
    "left", "right", "lpad", "rpad", "position", "strpos", "length", "char_length", "lower", "upper",
    "to_char", "to_date", "to_timestamp", "extract", "date_trunc",
})


@dataclass
class ValidationResult:
    is_valid: bool
    errors: list[str] = field(default_factory=list)
    safe_sql: str | None = None          # re-rendered SQL with enforced LIMIT
    tables: list[str] = field(default_factory=list)
    limit_applied: int | None = None

    def summary(self) -> str:
        return "valid" if self.is_valid else "; ".join(self.errors)


def _function_name(node: exp.Func) -> str:
    if isinstance(node, exp.Anonymous):
        return str(node.name).lower()
    return node.sql_name().lower()


def _cte_names(tree: exp.Expression) -> set[str]:
    return {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}


def _enforce_limit(tree: exp.Expression, max_rows: int) -> tuple[exp.Expression, int | None]:
    """Ensure the outermost query returns at most ``max_rows + 1`` rows.

    One extra row lets the executor detect (and report) truncation.
    """
    cap = max_rows + 1
    limit = tree.args.get("limit")
    if limit is not None:
        value = limit.args.get("expression")
        if isinstance(value, exp.Literal) and not value.is_string:
            try:
                if int(value.this) <= cap:
                    return tree, None
            except ValueError:
                pass
    # Missing, too large, or non-literal limit -> wrap to be safe.
    if limit is None and isinstance(tree, (exp.Select, exp.SetOperation)):
        return tree.limit(cap, copy=True), cap
    wrapped = exp.select("*").from_(tree.subquery("limited_q")).limit(cap)
    return wrapped, cap


def validate_sql(sql: str, max_rows: int = 500) -> ValidationResult:
    errors: list[str] = []
    if not sql or not sql.strip():
        return ValidationResult(False, ["Empty SQL"])
    if "\x00" in sql:
        return ValidationResult(False, ["NUL byte in SQL"])

    try:
        statements = [s for s in sqlglot.parse(sql, read="postgres") if s is not None]
    except ParseError as e:
        msg = str(e).splitlines()[0] if str(e) else "parse error"
        return ValidationResult(False, [f"SQL could not be parsed as PostgreSQL: {msg}"])
    except Exception as e:  # sqlglot tokenizer errors etc.
        return ValidationResult(False, [f"SQL could not be parsed: {type(e).__name__}: {e}"])

    if len(statements) == 0:
        return ValidationResult(False, ["No SQL statement found"])
    if len(statements) > 1:
        return ValidationResult(False, [f"Multiple statements are not allowed (found {len(statements)})"])

    tree = statements[0]
    if not isinstance(tree, (exp.Select, exp.SetOperation)):
        return ValidationResult(False, [f"Only SELECT queries are allowed (got {type(tree).__name__.upper()})"])

    for node in tree.walk():
        if isinstance(node, FORBIDDEN_NODES):
            kind = type(node).__name__
            label = {"Into": "SELECT INTO", "Lock": "row locking (FOR UPDATE/SHARE)",
                     "Command": "unparsed/utility command"}.get(kind, kind.upper())
            errors.append(f"Forbidden operation: {label}")

    ctes = _cte_names(tree)
    tables: set[str] = set()
    for table in tree.find_all(exp.Table):
        name = (table.name or "").lower()
        schema = (table.db or "").lower()
        catalog = (table.catalog or "").lower()
        if isinstance(table.this, exp.Func):  # table function e.g. generate_series(...)
            continue
        if catalog or schema not in ALLOWED_SCHEMAS:
            errors.append(f"Schema-qualified access is not allowed: {table.sql('postgres')}")
            continue
        if name in ctes:
            continue
        if name not in ALLOWED_TABLES:
            errors.append(f"Table not allowed: {name!r}. Allowed: {', '.join(sorted(ALLOWED_TABLES))}")
        else:
            tables.add(name)

    for func in tree.find_all(exp.Func):
        fname = _function_name(func)
        if _DENIED_RE.search(fname):
            errors.append(f"Function not allowed: {fname}()")
        elif isinstance(func, exp.Anonymous) and fname not in ALLOWED_ANONYMOUS_FUNCTIONS:
            errors.append(f"Unknown/unapproved function: {fname}()")

    if errors:
        return ValidationResult(False, sorted(set(errors)), tables=sorted(tables))

    limited, applied = _enforce_limit(tree, max_rows)
    try:
        safe_sql = limited.sql(dialect="postgres", pretty=True)
    except Exception as e:
        return ValidationResult(False, [f"Could not render validated SQL: {e}"])
    return ValidationResult(True, [], safe_sql=safe_sql, tables=sorted(tables), limit_applied=applied)
