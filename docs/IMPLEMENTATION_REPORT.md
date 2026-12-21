# Implementation Report

What was built, what was verified (and how), measured results, and what remains open. Everything below was
run on the development machine on 2026-11-24: macOS on Apple Silicon, 16 GB RAM, Python 3.12.16,
PostgreSQL 19.0 (Postgres.app), Ollama with `qwen2.5-coder:7b` (Q4_K_M).

## 1. Implemented

| Area | Implementation | Status |
|---|---|---|
| Data ingestion | `scripts/prepare_data.py`: reads the 4 real CSVs as text, profiles them, builds reviewable market and commodity mappings, cleans, validates, de-duplicates, writes the data-quality report | done, run on real data |
| Data quality report | `data/quality/DATA_QUALITY_REPORT.md` + `profile.json`, `rejected_rows.csv`, `duplicate_conflicts.csv` | done |
| Market standardisation | `data/reference/market_aliases.csv` (raw_name, canonical_name, district, rule, confidence, review_note, rows, dates) | done; 10 groups covering 24 market names (41 raw names, 14,260 raw rows) `needs_review` |
| Schema | `sql/schema.sql`: 6 tables, PK/FK/UNIQUE/CHECK, indexes; `docs/ER_DIAGRAM.md` | done |
| Read-only role | `sql/roles.sql` and `db/setup.py::create_readonly_role` | done, verified |
| DB scripts | `scripts/init_db.py`, `scripts/load_data.py` (COPY) | done |
| Reference SQL | `sql/reference_queries.sql`: 12 AI-assisted reference queries, executed but not independently verified, covering all 10 required concepts | done; **NEEDS HUMAN VERIFICATION** |
| SQL validation | `security/validator.py` (SQLGlot AST allow/deny lists, LIMIT enforcement, re-rendering) | done |
| Execution | `db/executor.py` (role check, READ ONLY transaction, statement timeout, row cap, rollback) | done |
| Retrieval | ChromaDB `schema_docs` + `sql_examples`, entity linker | done |
| Agent | LangGraph, 8 nodes, state, max 3 attempts, clean termination | done |
| LLMs | `OllamaLLM` (configurable model), `MockLLM`, `ScriptedLLM` | done |
| UI | `app.py` (Streamlit + Plotly) | done |
| Evaluation | `evaluation/benchmark.json` (30 items), `evaluation/compare.py`, `evaluation/runner.py`, `scripts/run_evaluation.py` | done; references **NEEDS HUMAN VERIFICATION** |
| Tests | 226 pytest tests (169 at the time of the recorded runs) | all pass |
| Docs | README, ARCHITECTURE, PROJECT_EXPLANATION, INTERVIEW_PREPARATION, this report | done |

## 2. Data results (real data)

| Metric | Value |
|---|---|
| Raw rows (4 files) | 148,493 (nashik 33,685; pune 84,889; bengaluru 9,220; kolar 20,699) |
| Rejected rows | 17 (8 non-positive price, 9 Min ≤ Modal ≤ Max violations) |
| Exact duplicates dropped | 4,061 |
| Conflict groups (first kept, all logged) | 420 groups, 435 rows dropped |
| Clean rows loaded | **143,980** |
| Raw market names → canonical markets | 171 → 73 (10 groups covering 24 market names (41 raw names, 14,260 raw rows) flagged `needs_review`, not merged) |
| Commodity codes / raw names | 148 codes / 168 spellings → 148 canonical names |
| Varieties (commodity, variety) | 293 |
| Grades observed | 8 (Local, FAQ, Non-FAQ, Small, Medium, Large, Ref grade-1, Ref grade-2) |
| Invalid dates | 0 |

Functional dependencies on cleaned data: commodity_code ↔ commodity_name 0 violations; district → state 0;
variety_name → commodity **11 violations** (e.g. `Other` under 111 commodities), which motivates
`varieties(commodity_id, variety_name)`.

The section-15 findings for nashik.csv were reproduced: the rename chain `Nasik` → `Nasik APMC` → `APMC Nasik `; 6 codes
with two or more spellings in nashik.csv; Variety `Other` 78.5%; 694 rows (347 pairs) sharing the raw
(date, market, commodity, variety, grade) key; the Grade column. The same patterns were found in Pune and Kolar.
Two findings were new: Karnataka files use five additional grade values, and Kolar has zero-price rows.

## 3. Verification performed

### Security (manual, as `agmarknet_reader` via psql)
- `INSERT` → `cannot execute INSERT in a read-only transaction`
- `BEGIN READ WRITE; INSERT ...` → `permission denied for table states`
- `CREATE TABLE` / `CREATE TEMP TABLE` → refused (read-only transaction)
- `pg_read_file('/etc/passwd')` → `permission denied for function pg_read_file`
- `SELECT FROM pg_shadow` → `permission denied`
- Cross join of price_records with itself → cancelled after 5,008 ms (SQLSTATE 57014)
- `ReadOnlyExecutor` with the admin engine → `UnsafeConnectionError` listing SUPERUSER, CREATEROLE and the write privileges
- All 12 reference queries pass the validator; their re-rendered SQL returns the same row counts as psql

### Automated tests: `pytest` → **226 passed** (169 when the benchmark runs were recorded)

| File | Tests | Covers |
|---|---|---|
| `test_cleaning.py` | 22 | whitespace, APMC rules, needs_review flagging, sub-yards, commodity canonicalisation, DD/MM/YYYY, rejections, de-dup/conflict logging, profile, FDs |
| `test_validator.py` | 105 | allowed forms, rejected payload types (incl. huge-value functions, unbounded `generate_series`, server identity, OID casts, CTE scope shadowing), LIMIT enforcement, re-rendering, regression over all saved and reference SQL |
| `test_database.py` | 30 | CHECK/UNIQUE/FK constraints, read-only role, executor (row cap, 5 MB result-size cap, timeout, errors, admin refusal, write blocked if the validator is bypassed) |
| `test_retrieval.py` | 13 | reference-query parsing and concept coverage, Chroma retrieval, rebuild-on-change, entity linking |
| `test_agent.py` | 29 | happy path, retries (execution/validation/missing filter/empty), **termination at 3**, configurable limit, LLM outage, explanation grounding, ambiguous, unsupported, guardrails, injection payloads |
| `test_charts_and_compare.py` | 23 | chart selection, formatting, grounding, SQL extraction, result equivalence, column hint |
| `test_app_and_eval.py` | 4 | benchmark structure, metrics (executable-but-wrong counted as wrong), Streamlit UI via AppTest |

The Streamlit app was also exercised against **real Ollama and the real database** with `streamlit.testing.AppTest`.
The question "Show the monthly average price of tomato in Kolar district during 2026" was answered on attempt 1
(10 rows) with a line chart and SQL displayed, in 15.2 s.

## 4. Benchmark results (measured)

| Metric | Run 1 (baseline) | Run 2 (after 2 general fixes) |
|---|---|---|
| Execution success rate (22 answerable) | 86.4% (19/22) | 90.9% (20/22) |
| **Semantic accuracy** (result-equivalent) | **77.3% (17/22)** | **81.8% (18/22)** |
| First-attempt success | 77.3% | 81.8% |
| Retry-assisted success | 0.0% | 0.0% |
| Final failure rate | 4.5% (1/22) | 4.5% (1/22) |
| False abstention (answerable → clarify/unsupported) | 9.1% (2/22) | 4.5% (1/22) |
| Executable but wrong | 2 | 2 |
| Clarification accuracy (4 ambiguous) | 100% (4/4) | 100% (4/4) |
| Abstention accuracy (4 unsupported) | 100% (4/4) | 100% (4/4) |
| Overall behaviour accuracy (30) | 83.3% (25/30) | 86.7% (26/30) |
| Mean latency per question | 11.3 s | 12.8 s |

By category (run 2): simple 8/8, intermediate 7/8, complex 3/6, ambiguous 4/4, unsupported 4/4.

Remaining failures in run 2:
- **I05** (avg potato price per grade): the model wrote `v.grade` (grade is on `price_records`) in all 3 attempts,
  even though the run-2 retry hint states explicitly that `grade` belongs to `price_records` and should be written `p.grade`. The retry loop
  terminated correctly but did not recover. Retry-assisted success was 0 in both runs, so with this 7B model the
  feedback loop has not yet produced a measured accuracy gain.
- **C01** (top market per district): `ORDER BY ... LIMIT 1` instead of a per-district ranking. Executable but wrong.
- **C04** (largest Sep→Oct increase): `LAG` applied across markets instead of across months. Executable but wrong.
- **C05** (grade share per state): wrongly classified as unsupported.

Changes between runs: (1) the interpreter prompt now says record-level questions (counts, dates, grades,
shares) are answerable and that `arrival_date` is the report date (this fixed S04, not C05); (2) `undefined_column` errors
now get a hint naming the table that owns the column. Both changes are general, but they were motivated by run-1
failures on this same benchmark, and there is no held-out set, so run 2 is optimistic. Reference answers are
NEEDS HUMAN VERIFICATION. Ollama ran with temperature 0 and seed 7.

Raw outputs: `evaluation/results/20261124_030900_ollama_qwen2.5-coder_7b.json` (run 1),
`evaluation/results/20261124_031606_ollama_qwen2.5-coder_7b.json` (run 2), with Markdown summaries
`run1_ollama_baseline.md` and `run2_ollama_after_fixes.md`. A mock run (`latest_mock.md`, 30/30) is a **pipeline
smoke test only**: the mock is given the reference SQL, so it measures plumbing, not model quality.


## 5. Remaining limitations / open items

1. **Human verification pending.** All 12 reference queries and all 30 benchmark reference answers are marked
   NEEDS HUMAN VERIFICATION.
2. **`needs_review` market merges** (10 groups covering 24 market names (41 raw names, 14,260 raw rows), e.g. `Chandvad`/`Chandwad`/`AGRICULTURE PRODUCE MARKET
   COMITEE CHANDWAD`, `Pimpalgaon`/`Pimpalgaon Baswant`, `Mulabagilu`/`Mulbagal`, both `Binny Mill` names) need an owner
   decision. Until then their histories stay split.
3. **Benchmark size and overfitting.** 30 items, no held-out set; the run-2 changes were motivated by run-1 failures.
4. **Undetectable semantic errors.** For example, a global `LIMIT 1` where a per-group ranking was asked for. Such an
   answer is safe and executable but wrong.
5. **Latency.** 3 LLM calls per answered question. The mean latency per benchmark run is in section 4.
6. **Local auth.** `trust` in Postgres.app's pg_hba.conf (outside this project, not changed).
7. **Units** are not in the source CSV; the docs assume Rs/quintal (crops) and Rs/head (livestock), following Agmarknet convention.
8. **Explanation accuracy.** Only numbers in LLM explanations are verified. In the README screenshot the model says
   Nashik was "consistently higher across all months", which the chart contradicts for some spring months.
9. **Not implemented:** multi-turn clarification (the user re-asks with more detail), per-user rate limiting,
   query-cost estimation with `EXPLAIN`.
