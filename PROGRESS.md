# PROGRESS

Resume file for the Agentic Text-to-SQL Analyst build. Updated after each phase.

## Phase plan
| # | Phase | Status |
|---|-------|--------|
| 0 | Workspace inspection, git init, venv, PROGRESS.md | done |
| 1 | Data profiling of all 4 raw CSVs → data quality report (profile section) | done |
| 2 | Cleaning pipeline + `data/reference/market_aliases.csv` + data quality report | done |
| 3 | PostgreSQL schema (6 tables), read-only role, init + load scripts, ER diagram | done |
| 4 | AI-assisted SQL reference queries (≥10, NEEDS HUMAN VERIFICATION) | done |
| 5 | Security layer: SQLGlot validator, read-only executor, timeouts, row limits | done |
| 6 | ChromaDB retrieval of schema docs + reference examples | done |
| 7 | LangGraph agent (8 nodes), Ollama + deterministic mock LLM | done |
| 8 | Streamlit app with Plotly charts, history, status | done |
| 9 | Pytest suite | done |
| 10 | 30-question benchmark + evaluation runner, real run against Ollama | done |
| 11 | Documentation (README, ARCHITECTURE, PROJECT_EXPLANATION, INTERVIEW_PREPARATION, IMPLEMENTATION_REPORT) | done |
| 12 | Create private GitHub repo `Agentic-Text-to-SQL-Analyst` and push | done |

## Environment (verified 2026-11-24)
- Python 3.12.16 (`/opt/homebrew/bin/python3.12`), venv at `.venv`
- PostgreSQL 19.0 (Postgres.app) on localhost:5432 — reachable
- Ollama running with `qwen2.5-coder:7b` — reachable
- 16 GB RAM, ~365 GB free disk
- gh CLI present

## Log
- Phase 0-2 done: `scripts/prepare_data.py` profiles, cleans and de-duplicates. 148,493 raw rows -> 143,980 clean rows;
  17 rejected (8 non-positive, 9 Min<=Modal<=Max violations); 4,061 exact duplicates dropped; 420 conflict groups
  (435 rows dropped, all logged). 171 raw market names -> 73 canonical; 10 groups covering 24 market names (41 raw names, 14,260 raw rows) flagged `needs_review`.
  Grades observed: 8 values (not only Local/FAQ/Non-FAQ). Report: `data/quality/DATA_QUALITY_REPORT.md`.
  Next: phase 3 (schema, roles, loader).
- Phase 3 done: `scripts/init_db.py` (db `agmarknet`, schema, role `agmarknet_reader`), `scripts/load_data.py`
  (COPY, 143,980 price_records). psql checks: role cannot INSERT/CREATE even with `BEGIN READ WRITE`; pg_read_file denied.
  Note: Postgres.app pg_hba uses `trust` locally, so passwords are not checked (privileges still enforced).
  Next: phase 4 reference queries.
- Phases 4-5 done: 12 reference queries in `sql/reference_queries.sql` (all NEEDS HUMAN VERIFICATION; all execute as
  read-only role). `security/validator.py` (SQLGlot allow-list) + `db/executor.py` (role verification refuses superuser,
  BEGIN READ ONLY, SET LOCAL statement_timeout, row cap). Timeout verified (cross join cancelled, SQLSTATE 57014).
  Next: phase 6 ChromaDB retrieval.
- Phase 6 done: `retrieval/knowledge.py` (pinned schema map + 16 retrievable docs + live coverage doc),
  `retrieval/store.py` (ChromaDB, default ONNX MiniLM or offline hash embeddings), `retrieval/entities.py`
  (entity linker over DB vocabulary, synonyms + fuzzy), `scripts/build_index.py`. Next: phase 7 agent.
- Phase 7 done: `agent/graph.py` (8 nodes: interpret, retrieve, generate, validate, execute, verify, analyze_error,
  respond; max 3 attempts), `llm/ollama.py`, `llm/mock.py` (MockLLM + ScriptedLLM), `presentation/charts.py`.
  Smoke test against Ollama qwen2.5-coder:7b: 3 answerable questions correct on attempt 1, ambiguous -> clarification,
  forecast -> unsupported. ~15-20 s per answered question. Explanation numbers are checked against the result.
  Next: phase 8 Streamlit app.
- Phases 8-9 done: `app.py` (verified via streamlit AppTest with Ollama: answered, chart, SQL shown).
  168 pytest tests passed at that point (now 226 after the validator fixes) (`tests/`), PostgreSQL tests use throw-away DB `agmarknet_test` + role `agmarknet_test_reader`
  with SYNTHETIC data (`src/text2sql/data/synthetic.py`). Next: phase 10 Ollama benchmark run + docs.
- Phases 10-11 done: benchmark run 1 (baseline) 17/22 answerable correct, 25/30 overall; run 2 (after interpreter
  clarification + column-location hint) 18/22, 26/30. Results in `evaluation/results/`. Docs + screenshots written.
  Next: phase 12 — verify no secrets/data tracked, create private repo `Agentic-Text-to-SQL-Analyst`, push.
- Phase 12 done: tracked-file check (`.env`, `.chroma`, `data/raw`, `.venv`) printed nothing; pushed to new private
  repo https://github.com/divyansh2204-bit/Agentic-Text-to-SQL-Analyst (branch main).
  Open items for the owner: verify reference queries/benchmark answers; decide the `needs_review` market merges (10 groups, 24 market names).
