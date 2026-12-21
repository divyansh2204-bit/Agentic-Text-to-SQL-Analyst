# Architecture

This document describes how the Agentic Text-to-SQL Analyst is put together: the data pipeline, the
database, the LangGraph workflow, retrieval with ChromaDB, the retry logic and the security model.

```
                  ┌──────────────────────────── offline / setup (admin account) ───────────────────────────┐
 data/raw/*.csv ─►│ prepare_data.py: profile → alias mappings → clean → de-dup → data-quality report        │
                  │ init_db.py: database, schema.sql, read-only role      load_data.py: COPY into 6 tables   │
                  │ build_index.py: schema docs + reference SQL → ChromaDB                                  │
                  └──────────────────────────────────────────────────────────────────────────────────────────┘
                  ┌──────────────────────────── online (read-only role only) ──────────────────────────────┐
 user question ──►│ Streamlit (app.py) → LangGraph agent → Ollama (qwen2.5-coder:7b) / mock LLM            │
                  │                         │  ↕ ChromaDB (schema docs, SQL examples)                        │
                  │                         │  ↕ EntityLinker (vocabulary from PostgreSQL)                  │
                  │                         └─► SQLGlot validator → ReadOnlyExecutor → PostgreSQL           │
                  └──────────────────────────────────────────────────────────────────────────────────────────┘
```

## 1. Code layout

| Path | Responsibility |
|---|---|
| `src/text2sql/config.py` | Settings from `.env` (DB, role, timeouts, LLM, retrieval). Two separate URLs: admin and read-only. |
| `src/text2sql/data/cleaning.py` | Raw CSV reading, profiling, market/commodity mappings, cleaning, de-duplication, functional-dependency checks. |
| `src/text2sql/data/report.py` | Renders `data/quality/DATA_QUALITY_REPORT.md`. |
| `src/text2sql/data/synthetic.py` | SYNTHETIC test data (tests only, fictional names). |
| `src/text2sql/db/setup.py` | Create DB, apply `sql/schema.sql`, create read-only role, load data (admin only). |
| `src/text2sql/db/engine.py` | SQLAlchemy engines (admin vs read-only). |
| `src/text2sql/db/executor.py` | Executes validated SQL: role check, `BEGIN READ ONLY`, timeout, row cap, rollback. |
| `src/text2sql/security/validator.py` | SQLGlot AST validation and LIMIT enforcement. |
| `src/text2sql/retrieval/knowledge.py` | Pinned schema map + retrievable schema/business-rule documents + live coverage doc. |
| `src/text2sql/retrieval/store.py` | ChromaDB collections and embedding functions. |
| `src/text2sql/retrieval/entities.py` | Entity linker: question words → canonical DB names. |
| `src/text2sql/reference_queries.py` | Parser for `sql/reference_queries.sql`. |
| `src/text2sql/llm/` | `OllamaLLM`, `MockLLM`, `ScriptedLLM`, `make_llm`. |
| `src/text2sql/agent/` | LangGraph state, prompts and graph. |
| `src/text2sql/presentation/charts.py` | Chart selection (or a reason for no chart), Plotly figures, formatting. |
| `src/text2sql/evaluation/` | Result-equivalence comparator, benchmark runner, metrics. |

## 2. Data pipeline

`scripts/prepare_data.py` runs the stages below on the four real Agmarknet CSVs (148,493 rows).

1. **Read as text.** No type coercion on read, so nothing is silently converted. Every row keeps
   `source_file` and `source_row` for traceability.
2. **Profile.** Per-file statistics (rows, empties, invalid dates, non-numeric / non-positive prices,
   Min/Modal/Max violations, grades, `Variety='Other'` share, commodity spellings per code, raw market names
   with first and last dates, raw duplicate keys). These are saved in `data/quality/profile.json` and in the report.
3. **Mappings (human-reviewable CSVs in `data/reference/`).**
   - `market_aliases.csv`: `raw_name → canonical_name` per district, with `rule`
     (`identity`, `whitespace`, `apmc_affix`, `whitespace+apmc_affix`), `confidence` (`high` / `needs_review`)
     and `review_note`. Only whitespace and `APMC` prefix/suffix variants are merged. Heuristics flag
     possible same-market pairs with different wording (spelling similarity, same leading word, shared
     distinctive word, ignoring generic words such as *krushi*, *bazar* and district names). These are
     marked `needs_review` and **not merged**. Agmarknet's `Main(Sub-yard)` names are treated as distinct
     markets. The file is created once; re-runs respect manual edits unless `--regenerate-aliases` is passed.
   - `commodity_aliases.csv`: one canonical name per `Commodity_Code` (the most frequent spelling).
4. **Clean.** Trim and collapse whitespace. Parse `DD/MM/YYYY` strictly. Validate numbers. Quarantine rows with a
   reason (`non_positive_price`, `price_order_violation`, `invalid_date`, `unknown_grade`,
   `market_not_in_alias_file`, ...).
5. **De-duplicate** on `(date, state, district, market, commodity_code, variety, grade)` after
   standardisation. Exact duplicates are dropped. For conflicting prices the first occurrence (file order, row order) is
   kept and **every** row of the group is written to `data/quality/duplicate_conflicts.csv`.
6. **Functional dependencies** are checked on the cleaned data (see section 3).

Result: 143,980 clean rows. 17 rows were rejected, 4,061 exact duplicates dropped, and 420 conflict groups logged (435 rows dropped).
Most duplicates come from the overlap windows in which both the old and the renamed market name were
published.

## 3. Database schema

Six normalised tables. See [`sql/schema.sql`](../sql/schema.sql) and [ER_DIAGRAM.md](ER_DIAGRAM.md).

```
states(state_id PK, state_name UNIQUE)
districts(district_id PK, state_id FK, district_name, UNIQUE(state_id, district_name))
markets(market_id PK, district_id FK, market_name, UNIQUE(district_id, market_name))
commodities(commodity_id PK, commodity_code UNIQUE, commodity_name UNIQUE)
varieties(variety_id PK, commodity_id FK, variety_name, UNIQUE(commodity_id, variety_name))
price_records(price_record_id PK, arrival_date, market_id FK, variety_id FK, grade CHECK(8 values),
              min_price/max_price/modal_price NUMERIC(12,2) CHECK > 0, CHECK(min <= modal <= max),
              UNIQUE(arrival_date, market_id, variety_id, grade))
```

**Why `price_records` has no `commodity_id`.** The profile shows that a variety name does *not*
determine the commodity: `Other` is used by 111 commodities and `Local` by 13. A variety is therefore identified by
`(commodity_id, variety_name)`. Once a record points at a `variety_id`, the commodity is fixed
(`variety_id → commodity_id`), so storing `commodity_id` again would create a transitive dependency and allow
inconsistent rows.

**Grade** stays on `price_records` with a CHECK constraint, which keeps the six-table design. Eight values were observed
(Local, FAQ, Non-FAQ, Small, Medium, Large, Ref grade-1, Ref grade-2). Grade is part of the natural key
because the same market, variety and day can have one price per grade.

**Indexes:** the unique key `(arrival_date, market_id, variety_id, grade)` supports date-range scans.
`(variety_id, arrival_date)` and `(market_id, arrival_date)` support commodity and market time series.
Each FK column on a dimension table is indexed.

## 4. Agent workflow (LangGraph)

`src/text2sql/agent/graph.py` builds a `StateGraph(AgentState)` with eight nodes and conditional edges.

| # | Node | What it does | Next |
|---|---|---|---|
| 1 | `interpret_question` | Runs the entity linker. Applies deterministic guardrails (write intent, injection markers), then asks the LLM for JSON `{status: answerable / ambiguous / unsupported, reason, clarification_question, restated_question}`. | answerable → 2, otherwise → 8 |
| 2 | `retrieve_context` | Queries ChromaDB for the top-k schema/business-rule docs and the top-k reference SQL examples. | 3 |
| 3 | `generate_sql` | Increments `attempts`. Prompt = pinned schema map + retrieved docs + recognised names + examples + feedback from earlier failures. Extracts the SQL from the reply. | 4 (or 7 if the LLM is unreachable) |
| 4 | `validate_sql` | SQLGlot validation (section 6). Produces `safe_sql`, re-rendered from the AST with a LIMIT. | valid → 5, invalid → 7 |
| 5 | `execute_sql` | `ReadOnlyExecutor` runs `safe_sql` as the read-only role. | ok → 6, DB error → 7 |
| 6 | `verify_results` | Sanity checks: every recognised name is used in the SQL; empty result (with suggestions for unknown literals); all-NULL result; truncation warning. | ok → 8, issue → 7 |
| 7 | `analyze_error` | Classifies the failure (SQLSTATE → `undefined_column`, `grouping_error`, `timeout`, ...; or `safety_policy`, `empty_result`, `missing_filter`) and writes a targeted hint. Appends to `error_history`. | retry → 3, limit reached / not retryable → 8 |
| 8 | `generate_response` | Builds the final status (`answered`, `no_data`, `clarification_needed`, `unsupported`, `failed`), the chart spec (or a reason for no chart) and an explanation. LLM-written explanations are checked: if they quote numbers that are not in the result, they are replaced by a deterministic summary. | END |

**State** (`agent/state.py`): `question`, `interpretation`, `entities`, `schema_context`, `examples`,
`attempts`, `sql` (raw), `safe_sql` (executed), `validation`, `execution`, `result` (DataFrame),
`verification`, `last_error`, `error_history`, `feedback`, `final`, `trace` (per-node timings).

### Retry logic

* `attempts` counts SQL **generations**. `MAX_SQL_ATTEMPTS=3` (configurable) is the total, not "3 retries".
* Every failure path (validation, execution, verification) goes through `analyze_error`. That node
  appends `{attempt, stage, category, message, hint, sql}` to `error_history`. The next generation prompt contains
  the full history, so the model sees each earlier SQL and why it failed.
* `route_after_error` ends the loop when `attempts >= max_attempts` or when the error is not retryable
  (LLM unreachable). The graph then always reaches `generate_response` and terminates. LangGraph's
  `recursion_limit=40` is a second backstop.
* Outcomes after the limit is reached:
  * last problem was an empty result → `no_data` (the query was valid; there may be no data);
  * last problem was a missing filter → `answered` with a warning;
  * otherwise → `failed`, with the last error shown.
* Tests cover these paths: `tests/test_agent.py::test_retry_limit_terminates_after_three_attempts` (3 generations,
  3 executions, then `failed`) and `test_retry_limit_with_unsafe_sql_never_executes` (unsafe SQL is
  never executed, even across retries).

## 5. ChromaDB retrieval

Two collections, stored persistently in `.chroma/` (git-ignored):

* `schema_docs_<backend>`: 16 static documents (one per table, plus business rules: price semantics,
  aggregation, date handling, exact names, district-vs-market disambiguation, market renames, grades and
  varieties, window functions, volatility, out-of-scope data) and one **coverage** document generated
  from the live database (date range, districts, market counts).
* `sql_examples_<backend>`: the 12 AI-assisted reference queries, executed but not independently verified, embedded as
  `question | title | concepts`. The SQL is kept in metadata.

**Pinned vs retrieved.** The compact schema map (six tables and their join paths) is always included in the
prompt, because a missing table guarantees a broken query and the whole map is only about 20 lines.
Retrieval decides which *detailed* docs and which *examples* are included.

**Embeddings.** `EMBEDDING_BACKEND=default` uses Chroma's ONNX `all-MiniLM-L6-v2` (about 80 MB, downloaded once
to `~/.cache/chroma`). `hash` is a deterministic offline feature-hashing embedding, used by the test suite.
The index is rebuilt automatically when a content fingerprint changes.

**Entity linking** (`retrieval/entities.py`) complements semantic retrieval. It loads the real vocabulary
(states, districts, markets, commodities) with the read-only role and matches question words to canonical
names. It handles aliases inside parentheses (`ladies finger` → `Bhindi(Ladies Finger)`), a small synonym list
(`cucumber` → `Cucumbar(Kheera)`), place synonyms (`Nasik` → `Nashik`) and fuzzy single words
(`tomatoe`). The generator gets lines such as `commodity 'Onion': use commodities.commodity_name = 'Onion'`.
The same vocabulary is used to suggest corrections when a query returns no rows.

## 6. Security

### Controls (defence in depth)

| Layer | Control | Where |
|---|---|---|
| Question | Write-intent and injection guardrail before any LLM call | `agent/graph.py` (`WRITE_INTENT`, `SQL_INJECTION_HINT`) |
| SQL AST | Exactly one statement; root must be SELECT or a set operation | `security/validator.py` |
| SQL AST | No INSERT/UPDATE/DELETE/MERGE/DDL/GRANT/COPY/SET/transaction/utility commands anywhere in the tree (including data-modifying CTEs); no `SELECT INTO`; no `FOR UPDATE/SHARE` | validator |
| SQL AST | Only the six application tables (plus CTE names); schema qualifiers other than `public` are rejected, which blocks `pg_catalog` and `information_schema` | validator |
| SQL AST | Function deny-list (`pg_*`, `lo_*`, `dblink*`, `set_config`, `current_setting`, `*_to_xml`, `query_to_*`, `version`, `inet_*`, privilege probes, sequence functions). Functions SQLGlot does not recognise must be on an allow-list | validator |
| SQL AST | No functions that build huge values from tiny input (`REPEAT`, `LPAD`, `RPAD`, `SPACE`, `FORMAT`, `FACTORIAL`), no `char(n)`/`bit(n)` casts above 1,000, `generate_series` only with literal bounds spanning at most 10,000 values; no session/server identity (`current_user`, `current_database()`, ...) and no OID-alias casts (`::regclass`, `::regrole`, ...) | validator |
| SQL AST | A CTE name only covers unqualified references inside the scope where PostgreSQL would resolve it (with PostgreSQL case folding), so a nested CTE named `pg_user` cannot hide an outer read of `pg_user` | validator |
| SQL AST | The executed SQL is re-rendered from the validated AST, and a LIMIT (`MAX_RESULT_ROWS + 1`) is enforced on the outer query | validator |
| Connection | Agent and app only use `READONLY_DB_USER`. The executor refuses to run if the role is superuser, has CREATEROLE/CREATEDB/BYPASSRLS, any INSERT/UPDATE/DELETE/TRUNCATE on the tables, or CREATE on `public` | `db/executor.py` |
| Transaction | `BEGIN READ ONLY`, `SET LOCAL statement_timeout`, always `ROLLBACK`; at most `MAX_RESULT_ROWS` fetched; the result size is measured in PostgreSQL first and nothing is fetched above 5 MB (`RESULT_TOO_LARGE`, with a hint) | executor |
| Database role | `agmarknet_reader`: LOGIN, NOSUPERUSER, NOCREATEDB, NOCREATEROLE, NOINHERIT, NOBYPASSRLS. SELECT on the six tables only. `default_transaction_read_only=on`, `statement_timeout`, `idle_in_transaction_session_timeout` set per database. CONNECT only. PUBLIC's privileges on the database and on `public` are revoked | `sql/roles.sql`, `db/setup.py` |
| Secrets | Credentials only in `.env` (git-ignored). The UI shows the role name, never the password. A read-only password is generated by `init_db.py` | `config.py`, `scripts/init_db.py` |

Verified manually as `agmarknet_reader`: INSERT fails ("read-only transaction"); INSERT after `BEGIN READ WRITE` fails
("permission denied"); CREATE TABLE fails; `pg_read_file` fails (permission denied); `pg_shadow` fails (permission denied). A
cross join is cancelled after 5 s (SQLSTATE 57014). The same checks run in `tests/test_database.py`.

### Threat model

| Threat | Mitigation | Residual risk |
|---|---|---|
| User asks the model to modify or delete data | Guardrail → `unsupported`; validator; read-only role | None known for writes: three independent layers |
| Prompt injection makes the model emit `DROP`, a second statement or a data-modifying CTE | AST validation rejects it; the role cannot write | None known for writes |
| Data exfiltration via system catalogs (`pg_user`, `pg_settings`) | Table allow-list and schema-qualifier check; role privileges | The role can still read catalog views PostgreSQL grants to PUBLIC if the validator were bypassed |
| Denial of service (cross joins, `pg_sleep`, huge results) | `pg_sleep` and value-building functions denied; bounded `generate_series`; `statement_timeout`; row cap; 5 MB result-size cap; connection limit 20 | A query can still use up to the timeout in CPU per request (twice: once for the size probe, once to fetch); there is no per-user rate limiting |
| Disabling the timeout from SQL (`set_config`, `SET`) | Both rejected by the validator; `SET LOCAL` per transaction | — |
| Executing generated SQL with the admin account | Separate engines; `verify_role()` refuses privileged roles | A misconfigured `.env` that points `READONLY_DB_USER` at the admin fails closed (the run is refused) |
| Credential leakage | `.env` git-ignored; no credentials in logs/UI | `.env` is plain text on disk |
| Misleading answers (hallucinated numbers) | Results come from SQL only; explanation numbers are checked against the result | A query can be valid but answer a slightly different question. See the benchmark's `executable_but_wrong` count |

### Remaining limitations

* **Local authentication.** Postgres.app's default `pg_hba.conf` uses `trust` for localhost, so passwords are not
  checked locally. Privileges are still enforced (verified above). Use `scram-sha-256` in any shared deployment.
* The function deny-list covers known-dangerous PostgreSQL functions. Unknown functions need an allow-list entry, but
  typed SQLGlot functions are trusted by default.
* Row-level access control is not needed: the data is public, so every row is readable.
* Generated SQL can be semantically wrong while being perfectly safe. The benchmark measures this.

## 7. Evaluation

`scripts/run_evaluation.py` runs `evaluation/benchmark.json` (8 simple, 8 intermediate, 6 complex,
4 ambiguous, 4 unsupported). For answerable items, the reference SQL is executed live and compared with the
agent's result using **result-set equivalence** (`evaluation/compare.py`). Column names, column order and
(unless `order_matters`) row order are ignored, numbers get a tolerance, dates are normalised, and the prediction may
add columns. An executable query whose rows differ is counted as **wrong**. Metrics are defined in
`evaluation/runner.py` and reported in `evaluation/results/`.

## 8. Configuration

All settings are in `.env` (see `.env.example`): database and roles, `STATEMENT_TIMEOUT_MS`, `MAX_RESULT_ROWS`,
`MAX_SQL_ATTEMPTS`, `LLM_PROVIDER` (`ollama` | `mock`), `OLLAMA_MODEL`, `OLLAMA_BASE_URL`,
`EMBEDDING_BACKEND` (`default` | `hash`), `TOP_K_SCHEMA` and `TOP_K_EXAMPLES`.
