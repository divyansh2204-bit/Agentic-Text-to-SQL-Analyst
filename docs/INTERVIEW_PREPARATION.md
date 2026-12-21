# Interview Preparation

Grounded questions and answers about this project. Every answer points at real code, files or measured
results in this repository. Where something was *not* done or measured, the answer says so.

---

### 1. Give a 60-second overview of the project.
It is a text-to-SQL agent for Agmarknet wholesale commodity prices. Real CSVs for four districts (148,493 rows) are
profiled, cleaned and loaded into a six-table PostgreSQL schema. A LangGraph workflow with eight nodes does the rest:
it interprets the question (answerable, ambiguous or unsupported), retrieves schema docs and AI-assisted example
SQL from ChromaDB, generates SQL with a local Ollama model (`qwen2.5-coder:7b`), validates it with SQLGlot, executes it
with a read-only role, verifies the result, and retries with targeted error feedback (at most 3 attempts). A Streamlit UI shows
the SQL, table, chart, retries and history. A 30-question benchmark measures result-level correctness.

### 2. Why is this an "agentic" workflow and not a single prompt?
The system makes routing decisions and acts on feedback. `interpret_question` decides whether to answer, clarify or
abstain. After generation, deterministic tools (validator, database, verifier) produce observations; `analyze_error`
turns them into hints, and the graph loops back to generation. The loop has explicit state (`AgentState`), a
termination condition (`attempts >= MAX_SQL_ATTEMPTS`) and a non-retryable path (LLM unavailable). See
`src/text2sql/agent/graph.py`.

### 3. Walk through the LangGraph nodes and edges.
`interpret_question → retrieve_context → generate_sql → validate_sql → execute_sql → verify_results →
generate_response`. Conditional edges send validation errors, DB errors and verification issues to `analyze_error`,
which routes back to `generate_sql` or, once attempts are exhausted, to `generate_response`. Ambiguous and
unsupported questions jump straight from `interpret_question` to `generate_response`. A test asserts the exact node
sequence of the happy path (`tests/test_agent.py::test_happy_path_first_attempt`).

### 4. How do you guarantee the retry loop terminates?
`attempts` is incremented inside `generate_sql`, and `route_after_error` returns `generate_response` once
`attempts >= max_attempts` or the error is non-retryable. `generate_response` has an unconditional edge to `END`.
LangGraph's `recursion_limit=40` is a second guard. `test_retry_limit_terminates_after_three_attempts` checks for exactly 3
generator calls, 3 executions and a final `failed` status; `test_configurable_attempt_limit` checks the limit is
honoured when set to 2.

### 5. What does the model see when it retries?
The full `error_history`: each earlier SQL, the stage that failed, a category and a hint. Example: on SQLSTATE 42703
for `v.grade`, `column_location_hint` says "`grade` belongs to table price_records; use p.grade". This was added after
benchmark run 1, where the model repeated `v.grade` three times against a generic hint.

### 6. Why normalise into six tables, and why no `commodity_id` on `price_records`?
Normalisation removes repeated names and update anomalies. Profiling showed that variety names do not determine the
commodity ("Other" is used by 111 commodities), so `varieties` is keyed by `(commodity_id, variety_name)`.
`price_records.variety_id` then determines the commodity. Adding `commodity_id` would be a transitive dependency and
would allow a record whose variety belongs to a different commodity. The dependency checks are in
`cleaning.functional_dependency_checks` and in section 9 of the quality report.

### 7. How did you handle market renaming?
Through an explicit, reviewable mapping, `data/reference/market_aliases.csv`. Only clear variants are auto-merged:
whitespace, and an `APMC` prefix or suffix (`Nasik`, `Nasik APMC`, `APMC Nasik ` → `Nasik`). Heuristics flag
possible same-market pairs with different wording, such as `Chandvad` / `Chandwad` and `Pimpalgaon` /
`Pimpalgaon Baswant`. Those get `confidence=needs_review` and stay unmerged. Generic words (krushi, bazar, district
names) are ignored so the flags are not dominated by noise. Sub-yards such as `Pune(Moshi)` are kept distinct.
171 raw names became 73 canonical markets; 10 groups covering 24 market names (41 raw names, 14,260 raw rows) are flagged for review.

### 8. How were duplicates handled?
The natural key after standardisation is (date, state, district, market, commodity_code, variety, grade). Exact
duplicates (4,061, mostly from overlap windows of old and new market names) were dropped. In 420 conflict groups the
prices differed: the first occurrence was kept and every row of the group was logged to
`data/quality/duplicate_conflicts.csv`. The database enforces the key with `uq_price_records_obs`.

### 9. Why include `grade` in the unique key?
The same market, variety and date can legitimately have separate prices for FAQ and Non-FAQ produce. Without grade
in the key those would be treated as conflicts and data would be lost. `test_same_key_different_grade_allowed`
covers it.

### 10. Describe the security layers.
(1) A guardrail refuses write intent and injection markers before any LLM call. (2) SQLGlot AST validation: one
statement, SELECT or set operation only, no DML/DDL/COPY/SET/transaction nodes anywhere (including CTEs), no SELECT
INTO or FOR UPDATE, a table allow-list, no schema qualifiers except `public`, a function deny-list plus an
allow-list for unknown functions. The SQL is re-rendered from the AST with an enforced LIMIT. (3) A dedicated
role with SELECT on six tables and `default_transaction_read_only=on`. (4) The executor checks the role is not
privileged, uses `BEGIN READ ONLY`, `SET LOCAL statement_timeout`, caps rows, and always rolls back.

### 11. Why validate SQL if the role is already read-only?
Defence in depth, and also cost and availability. The role stops writes, but not expensive or information-leaking
reads (`pg_sleep`, catalog probes, `set_config('statement_timeout','0')`). The validator also gives the model precise,
early feedback for retries. Conversely, the role still protects the data if the validator has a bug.

### 12. Give examples of injection attempts you tested.
`tests/test_agent.py` and `tests/test_validator.py` cover: `'; DROP TABLE ...; --` in the question; model output
`SELECT 1; DROP TABLE price_records`; `WITH x AS (DELETE ... RETURNING *)`; `query_to_xml('DELETE ...')` (which would
run a string as SQL); `UNION SELECT usename FROM pg_user`; `current_setting(...)`; `COPY ... TO PROGRAM`. All are
rejected, and the tests assert the executor was never called and the row count is unchanged.

### 13. How do you prove model SQL never runs as admin?
The app and agent only build `readonly_engine`. In addition, `ReadOnlyExecutor.verify_role()` queries `pg_roles` and
`has_table_privilege`, and raises `UnsafeConnectionError` for superusers or any write privilege.
`test_executor_refuses_admin_connection` passes the admin engine and expects the refusal.

### 14. What is ChromaDB used for, and why pin part of the schema?
Two collections: schema and business-rule docs, and the 12 AI-assisted reference queries, executed but not independently verified (few-shot examples). The
compact join map of all six tables is always in the prompt, because the schema is small and omitting a table
guarantees a broken query. Retrieval selects the *details* (price semantics, date handling, disambiguation rules) and
the most similar examples. The index is rebuilt automatically when a content fingerprint changes.

### 15. What is the entity linker and why is it needed?
Small models guess names. The linker loads the real vocabulary with the read-only role and maps question words to
canonical values. It handles parentheses (`ladies finger` → `Bhindi(Ladies Finger)`), synonyms (`cucumber` →
`Cucumbar(Kheera)`), place spellings (`Nasik` → `Nashik`) and fuzzy typos. It also powers the verifier: when a query
returns no rows, unknown string literals are reported with "did you mean" suggestions.

### 16. How is semantic correctness evaluated?
By result equivalence, not SQL string matching (`src/text2sql/evaluation/compare.py`). The reference SQL is
executed live. Each reference column must match a distinct predicted column by value multiset (numeric tolerance;
dates and `YYYY-MM` normalised), and the rows restricted to those columns must match as a multiset (or a sequence
when order matters). Extra predicted columns are allowed. Executable-but-different results are counted as wrong and
reported as `executable_but_wrong`.

### 17. What were the benchmark results?
See `evaluation/results/` and the README. Run 1 (baseline, `qwen2.5-coder:7b`): 17/22 answerable correct (77.3%),
all 17 on the first attempt; 4/4 clarifications; 4/4 abstentions; 25/30 overall. Two failures were executable but
wrong (C01 used `LIMIT 1` where a per-district ranking was needed; C04 misused `LAG`). Two were wrongly classified as
unsupported, and one failed all 3 attempts on `v.grade`. After two general fixes, run 2 reached 18/22 (81.8%) and 26/30 overall; I05 still failed because the model
repeated `v.grade` despite the new hint, so retry-assisted success stayed at 0. Caveat: the fixes were informed by the same benchmark, there is no held-out set, and the
reference answers still need human verification.

### 18. What are the limitations of this evaluation?
30 questions is small, so one item is about 4.5 percentage points of answerable accuracy. There is no held-out split; the
references are unverified; Ollama with temperature 0 and a fixed seed is close to deterministic but not
guaranteed to be. Equivalence can produce false negatives (e.g. a model returning month numbers instead of dates),
and the 4 ambiguous and 4 unsupported items are too few to estimate those rates reliably.

### 19. How do you decide whether to show a chart?
`presentation/charts.py::choose_chart` looks at the result shape. A time column plus a numeric measure gives a line chart (a
second categorical column with 12 or fewer values becomes the colour). A categorical column plus a measure with 40 or fewer
categories gives a bar chart. Single rows, no numeric measure, ID-like columns or too many categories give no chart, and the
UI shows why. Price measures are not mixed with percentages or counts on one axis.

### 20. How do you prevent the LLM explanation from hallucinating numbers?
`ungrounded_numbers` extracts every price-like number (with a decimal point or ≥ 100, excluding years) from the
explanation and checks that it matches a value in the result (1% / 0.51 tolerance for rounding). If any number does not
match, the explanation is replaced by a deterministic summary and a warning is shown. A test plants `Rs 987,654.32` to
confirm the replacement.

### 21. How are ambiguous and unsupported questions handled?
The interpreter prompt defines narrow criteria. *Ambiguous* means a missing commodity for a price question, a
subjective criterion ("best") or an unresolved reference ("these markets"); otherwise sensible defaults are used
(price = modal price, place = district). *Unsupported* means data not in the database (quantities, weather,
forecasts, other regions) or write requests. The UI shows a clarification question or an explanation of what
the database lacks. No SQL is generated for these (asserted in tests).

### 22. Why a local 7B model instead of a hosted API?
The spec requires free and local tools, and the machine has 16 GB of RAM (Apple Silicon). `qwen2.5-coder:7b` (Q4_K_M,
about 4.7 GB) fits comfortably and is SQL-capable. The model name is configurable (`OLLAMA_MODEL`), and the `LLM` protocol
makes adding a provider a small change. Latency in the benchmark was roughly 7–30 s per answered question
(three LLM calls: interpret, generate, explain).

### 23. How is the system tested without the LLM or the real database?
`MockLLM` (keyword triage, template SQL) and `ScriptedLLM` (queued responses per role, including exceptions)
make agent tests deterministic. PostgreSQL tests create a throw-away `agmarknet_test` database and role and load
**synthetic** data with fictional names (`src/text2sql/data/synthetic.py`) that plants the same issues found in the real files.
They skip automatically if PostgreSQL is unreachable. ChromaDB tests use a deterministic hash embedding.

### 24. What would you improve next?
A held-out benchmark and human verification of references; semantic checks for "per group" questions (C01-type
errors); a self-consistency step (generate two candidates and compare results); rate limiting and query-cost limits
(`EXPLAIN` cost) for multi-user deployment; `scram-sha-256` authentication instead of Postgres.app's local
`trust`; and resolving the `needs_review` market merges with the data owner.
