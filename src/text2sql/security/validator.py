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
   blocks pg_catalog / information_schema. A CTE name counts only for
   unqualified references inside the scope where PostgreSQL would resolve it,
   so a nested CTE called pg_user cannot hide an outer read of pg_user.
5. Functions: anything matching the deny-list (pg_*, lo_*, dblink*,
   set_config, *_to_xml, ...) is rejected; functions SQLGlot does not know
   (parsed as "Anonymous") must be on an explicit allow-list.
   Functions that build arbitrarily large values from tiny input (REPEAT,
   LPAD, RPAD, SPACE, FORMAT, ...) are rejected; generate_series needs literal
   bounds spanning at most MAX_SERIES_VALUES values. Session/server identity
   (current_user, current_database, ...) and OID-alias casts such as
   'x'::regclass, which look objects up in the catalog, are rejected too.
6. The SQL that is executed is re-rendered from the validated AST, with a
   LIMIT enforced, so what runs is exactly what was checked.

The database role is read-only as well (sql/roles.sql); this validator is
defence in depth, not the only control.
"""
from __future__ import annotations

import datetime as dt
import logging
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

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
    r"version$", r"^inet_", r"^has_.*_privilege$", r"^copy", r"^ts_debug$",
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

# Known to SQLGlot (so not covered by the allow-list above) but able to turn a few
# bytes of SQL into a huge value. LIMIT caps rows, not the size of one cell.
HUGE_VALUE_FUNCTIONS = tuple(getattr(exp, n) for n in ("Repeat", "Pad", "Space", "Format", "Factorial")
                             if hasattr(exp, n))
# Session / server identity: never needed to answer a price question.
IDENTITY_FUNCTIONS = tuple(getattr(exp, n) for n in (
    "CurrentUser", "SessionUser", "CurrentRole", "CurrentDatabase", "CurrentCatalog", "CurrentSchema",
    "CurrentSchemas") if hasattr(exp, n))
# SQLGlot parses these PostgreSQL keywords as plain columns when unquoted.
IDENTITY_KEYWORDS = frozenset({"user", "current_role", "current_user", "session_user", "system_user",
                               "current_catalog", "current_schema"})
SERIES_NODES = tuple(getattr(exp, n) for n in ("GenerateSeries", "ExplodingGenerateSeries") if hasattr(exp, n))
MAX_SERIES_VALUES = 10_000
MAX_TYPE_LENGTH = 1_000   # 'x'::char(10000000) pads to 10 MB; varchar(n) does not pad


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


def _fold(identifier: exp.Expression | None) -> str:
    """Name as PostgreSQL resolves it: unquoted folds to lower case, quoted is exact."""
    if not isinstance(identifier, exp.Identifier):
        return ""
    return identifier.name if identifier.args.get("quoted") else identifier.name.lower()


def _is_cte_reference(table: exp.Table, name: str) -> bool:
    """True if an unqualified `name` resolves to a CTE that is in scope at `table`.

    Walks outwards from the reference. A query's WITH list is visible throughout that
    query; inside the list, a CTE sees only earlier siblings (all of them, itself
    included, under WITH RECURSIVE).
    """
    def defines(ctes: list[exp.Expression]) -> bool:
        return any(isinstance(c.args.get("alias"), exp.TableAlias) and _fold(c.args["alias"].this) == name
                   for c in ctes)

    child, node = table, table.parent
    while node is not None:
        if isinstance(node, exp.With):
            siblings = node.expressions
            if not node.args.get("recursive"):
                siblings = siblings[:next(i for i, c in enumerate(siblings) if c is child)]
            if defines(siblings):
                return True
            node = node.parent  # the query owning this WITH: its list was just handled
        else:
            with_ = node.args.get("with_") or node.args.get("with")
            if with_ is not None and defines(with_.expressions):
                return True
        child, node = node, node.parent if node is not None else None
    return False


# --- generate_series bounds -------------------------------------------------
_UNIT_SECONDS = {"second": 1, "minute": 60, "hour": 3600, "day": 86400, "week": 7 * 86400,
                 "month": 28 * 86400, "year": 365 * 86400}  # shortest month/year: never undercounts
_INTERVAL_RE = re.compile(r"^\s*([+-]?\d+(?:\.\d+)?)\s*([a-z]+?)s?\s*$", re.I)


def _literal_number(node: exp.Expression | None) -> Decimal | None:
    if isinstance(node, exp.Neg):
        value = _literal_number(node.this)
        return None if value is None else -value
    if isinstance(node, exp.Literal) and not node.is_string:
        try:
            return Decimal(node.this)
        except InvalidOperation:
            return None
    return None


def _literal_datetime(node: exp.Expression | None) -> dt.datetime | None:
    if not (isinstance(node, exp.Cast) and isinstance(node.this, exp.Literal) and node.this.is_string
            and node.to.this in (exp.DataType.Type.DATE, exp.DataType.Type.TIMESTAMP)):
        return None
    try:
        return dt.datetime.fromisoformat(node.this.this.strip()).replace(tzinfo=None)
    except ValueError:
        return None


def _interval_seconds(node: exp.Expression | None) -> Decimal | None:
    if isinstance(node, exp.Interval) and isinstance(node.this, exp.Literal):
        text = f"{node.this.this} {node.args['unit'].name if node.args.get('unit') else ''}"
    elif (isinstance(node, exp.Cast) and isinstance(node.this, exp.Literal)
          and node.to.this == exp.DataType.Type.INTERVAL):
        text = node.this.this
    else:
        return None
    m = _INTERVAL_RE.match(text)
    unit = _UNIT_SECONDS.get(m.group(2).lower()) if m else None
    return Decimal(m.group(1)) * unit if unit else None


def _series_error(node: exp.Expression) -> str | None:
    start, end, step = (node.args.get(k) for k in ("start", "end", "step"))
    low, high = _literal_number(start), _literal_number(end)
    if low is not None and high is not None:
        size = Decimal(1) if step is None else _literal_number(step)
        span = high - low
    else:
        first, last = _literal_datetime(start), _literal_datetime(end)
        if first is None or last is None:
            return ("generate_series() needs literal number or DATE bounds "
                    "(or group the real arrival_date values instead)")
        size = _interval_seconds(step)
        span = Decimal(int((last - first).total_seconds()))
    if not size:
        return "generate_series() needs a non-zero literal step"
    if abs(span / size) + 1 > MAX_SERIES_VALUES:
        return f"generate_series() may span at most {MAX_SERIES_VALUES:,} values"
    return None


def _value_errors(tree: exp.Expression) -> list[str]:
    """Constructs that are read-only but can exhaust memory or expose server details."""
    errors = []
    for node in tree.walk():
        if isinstance(node, HUGE_VALUE_FUNCTIONS):
            name = "lpad/rpad" if isinstance(node, exp.Pad) else node.sql_name().lower()
            errors.append(f"Function not allowed: {name}() can build very large values")
        elif isinstance(node, SERIES_NODES):
            problem = _series_error(node)
            if problem:
                errors.append(problem)
        elif isinstance(node, IDENTITY_FUNCTIONS):
            errors.append(f"Function not allowed: {node.sql_name().lower()} (session/server information)")
        elif (isinstance(node, exp.Column) and not node.table and isinstance(node.this, exp.Identifier)
              and not node.this.args.get("quoted") and node.name.lower() in IDENTITY_KEYWORDS):
            errors.append(f"Function not allowed: {node.name.lower()} (session/server information)")
        elif isinstance(node, exp.ObjectIdentifier):
            errors.append(f"Type not allowed: {node.sql('postgres').lower()} (system catalog lookup)")
        elif isinstance(node, exp.DataType) and node.this not in (
                exp.DataType.Type.VARCHAR, exp.DataType.Type.TEXT):
            lengths = [_literal_number(p.this) for p in node.expressions if isinstance(p, exp.DataTypeParam)]
            if any(n is not None and n > MAX_TYPE_LENGTH for n in lengths):
                errors.append(f"Type length not allowed: {node.sql('postgres').lower()} (max {MAX_TYPE_LENGTH})")
    return errors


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

    errors.extend(_value_errors(tree))

    tables: set[str] = set()
    for table in tree.find_all(exp.Table):
        name = _fold(table.this)
        schema = (table.db or "").lower()
        catalog = (table.catalog or "").lower()
        if isinstance(table.this, exp.Func):  # table function e.g. generate_series(...)
            continue
        if catalog or schema not in ALLOWED_SCHEMAS:
            errors.append(f"Schema-qualified access is not allowed: {table.sql('postgres')}")
            continue
        if not schema and _is_cte_reference(table, name):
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
