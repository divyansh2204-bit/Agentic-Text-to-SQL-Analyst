# Agentic Text-to-SQL Analyst: Agmarknet Commodity Prices

Ask questions about Indian wholesale agricultural prices in plain English. A LangGraph agent interprets the
question, retrieves schema knowledge and example SQL from ChromaDB, writes PostgreSQL with a **local** LLM
(Ollama, `qwen2.5-coder:7b`), validates it with SQLGlot, runs it with a **read-only** database role, repairs
its own errors (at most 3 attempts) and answers with a table, a suitable Plotly chart and a short explanation.
Ambiguous questions get a clarifying question; unsupported ones get a clear "this database can't answer that".

Data: real **Agmarknet Variety-wise Daily Market Prices** (data.gov.in) for Nashik and Pune (Maharashtra) and
Bengaluru and Kolar (Karnataka), 01/01/2025 – 31/10/2026: 148,493 raw rows → 143,980 clean rows.

Screenshots (captured from the running app with real Ollama and PostgreSQL on 2026-11-24):

| Answered question with line chart and SQL | Ambiguous question → clarification |
|---|---|
| ![answer](docs/screenshots/answer_line_chart.png) | ![clarification](docs/screenshots/clarification.png) |

Note on the left screenshot: the LLM explanation says Nashik was "consistently higher across all months", but the
chart shows Pune slightly higher in some spring months. The numbers it quotes are checked against the result; qualitative claims are not.

## Contents
- [Architecture](#architecture)
- [Setup](#setup)
- [Getting the data](#getting-the-data)
- [Usage](#usage)
- [Evaluation](#evaluation)
- [Testing](#testing)
- [Project structure](#project-structure)
- [Limitations](#limitations)
- Docs: [ARCHITECTURE](docs/ARCHITECTURE.md) · [PROJECT_EXPLANATION](docs/PROJECT_EXPLANATION.md) ·
  [INTERVIEW_PREPARATION](docs/INTERVIEW_PREPARATION.md) · [IMPLEMENTATION_REPORT](docs/IMPLEMENTATION_REPORT.md) ·
  [ER diagram](docs/ER_DIAGRAM.md) · [Data quality report](data/quality/DATA_QUALITY_REPORT.md)

## Architecture

```
question ─► interpret_question ──(ambiguous / unsupported)──────────────────────────────┐
                │  guardrails + LLM triage + entity linking                              │
                ▼                                                                        │
          retrieve_context  (ChromaDB: schema docs + hand-written SQL examples)          │
                ▼                                                                        │
          generate_sql ◄──────────── analyze_error ◄──┬── invalid SQL                    │
                ▼                        │            ├── database error                 │
          validate_sql (SQLGlot AST) ────┘            └── suspicious result              │
                ▼                        (max 3 attempts, then stop)                     │
          execute_sql (read-only role, READ ONLY txn, timeout, row cap)                 │
                ▼                                                                        ▼
          verify_results ─────────────────────────────────────────────────► generate_response
                                                                    (table, chart or reason, explanation)
```

| Component | Technology |
|---|---|
| Database | PostgreSQL 19 (Postgres.app), 6 normalised tables, read-only role `agmarknet_reader` |
| Data access | SQLAlchemy 2 + psycopg 3, pandas |
| Agent | LangGraph `StateGraph` with 8 nodes (`src/text2sql/agent/graph.py`) |
| LLM | Ollama `qwen2.5-coder:7b` (configurable); deterministic `MockLLM` / `ScriptedLLM` for tests |
| Retrieval | ChromaDB (ONNX all-MiniLM-L6-v2 embeddings) + entity linker over the DB vocabulary |
| SQL safety | SQLGlot AST validation + DB role + executor checks |
| UI | Streamlit + Plotly |
| Tests | pytest (169 tests) |

Schema (details: [docs/ER_DIAGRAM.md](docs/ER_DIAGRAM.md)):

```
states ─< districts ─< markets ─< price_records >─ varieties >─ commodities
```

`price_records(arrival_date, market_id, variety_id, grade, min_price, max_price, modal_price)`, unique per
(date, market, variety, grade). Variety names are not unique across commodities (`Other` appears under 111 commodities), so
varieties are keyed by `(commodity_id, variety_name)` and the commodity is reached through the variety.

## Setup

Prerequisites (tested on macOS, Apple Silicon, 16 GB RAM):
- Python **3.12**
- PostgreSQL (Postgres.app on `localhost:5432`; admin = your macOS user)
- [Ollama](https://ollama.com) with the model pulled: `ollama pull qwen2.5-coder:7b` (about 4.7 GB)

```bash
cd agentic-text-to-sql-analyst
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install -e .                    # makes `text2sql` importable (scripts also work without it)
cp .env.example .env                # optional: init_db.py creates .env and a read-only password if missing
```

Then build everything (the raw CSVs must be in `data/raw/`, see the next section):

```bash
python scripts/prepare_data.py      # profile + clean + de-duplicate → data/processed, data/quality report
python scripts/init_db.py           # ADMIN: create DB 'agmarknet', schema, read-only role
python scripts/load_data.py         # ADMIN: load 143,980 rows
python scripts/build_index.py       # ChromaDB index (downloads the 80 MB embedding model once)
```

The admin account is used **only** by `init_db.py` and `load_data.py`. Everything the model generates runs as
`READONLY_DB_USER`.

## Getting the data

The raw files are **not** committed (`data/raw/` is git-ignored). Automatic download is not possible because
data.gov.in requires a login. Manual procedure:

1. Open data.gov.in and find the dataset **"Variety-wise Daily Market Prices Data of Commodity"** (Agmarknet).
2. Log in via **MeriPehchaan** (required for downloads).
3. Set the filters. **State and District are mandatory**; choose all commodities and the date range
   (here 01/01/2025 – 31/10/2026).
4. Download as **CSV**. The portal produces one file per district. Repeat for each district.
5. Save the files as `data/raw/nashik.csv`, `pune.csv`, `bengaluru.csv`, `kolar.csv`.
   Expected columns: `Arrival_Date` (DD/MM/YYYY), `Commodity`, `Commodity_Code`, `District`, `Grade`, `Market`,
   `Max_Price`, `Min_Price`, `Modal_Price`, `State`, `Variety`.

Synthetic data is used **only** by the automated tests (`src/text2sql/data/synthetic.py`, fictional names
such as "Rivertown") and is never loaded into the real database.

**Data quality** ([full report](data/quality/DATA_QUALITY_REPORT.md)). Agmarknet renamed markets twice
(`Nasik` → `Nasik APMC` → `APMC Nasik `). Several commodity codes have 2–3 spellings. There are 8 grade values,
not 3. 17 rows have zero prices or Min ≤ Modal ≤ Max violations (quarantined). There are 4,061 exact duplicates and
420 conflicting duplicate groups, all logged. Market merges are in a reviewable file,
[`data/reference/market_aliases.csv`](data/reference/market_aliases.csv): 171 raw names → 73 canonical markets, 12 of
them flagged `needs_review` and deliberately **not** merged.

## Usage

```bash
ollama serve                        # if Ollama is not already running
streamlit run app.py                # http://localhost:8501
```

The app has:
- a natural-language input and clickable example questions;
- status, attempt count (x / 3), row count and time;
- generated SQL and executed SQL;
- result table with CSV download, and a chart (or the reason no chart is shown);
- error/retry details and an agent trace (interpretation, recognised names, retrieved examples, per-node timings);
- session history in the sidebar.

`http://localhost:8501/?q=<question>` runs a question directly.

Programmatic use:

```python
from text2sql.config import get_settings
from text2sql.agent.graph import build_agent

agent = build_agent(get_settings())
state = agent.run("Show the monthly average price of tomato in Kolar district during 2026")
print(state["final"]["status"], state["final"]["sql"])
print(state["result"])
```

Example questions: *"Which 5 markets had the highest average potato price in 2025?"*,
*"Compare average onion prices in Pune and Nashik districts by month in 2026"*,
*"How did the average price of green chilli change month over month at Pune market in 2026?"*

## Evaluation

30 questions (`evaluation/benchmark.json`): 8 simple, 8 intermediate (joins/aggregation), 6 complex (CTEs, windows,
comparisons), 4 ambiguous, 4 unsupported. Correctness = **result-set equivalence** with live-executed reference
SQL (column names/order ignored, numeric tolerance, extra columns allowed). Executable-but-different results count as
wrong.

```bash
python scripts/run_evaluation.py                   # Ollama (about 6-7 min)
python scripts/run_evaluation.py --provider mock   # pipeline smoke test only
```

Measured with `qwen2.5-coder:7b` on 2026-11-24:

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

By category (run 2): simple 8/8, intermediate 7/8, complex 4/6, ambiguous 4/4, unsupported 4/4.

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


## Testing

```bash
pytest                    # 169 tests
```

PostgreSQL tests create and drop a separate database `agmarknet_test` and role `agmarknet_test_reader` filled with
synthetic data. They are skipped if PostgreSQL is unreachable. No test calls Ollama (deterministic mock LLMs are
used). Coverage: data cleaning, database constraints, schema retrieval, SQL validation, SQL injection rejection,
retry termination, database execution (timeouts, row caps, read-only enforcement), result formatting and charts,
unsupported and ambiguous questions, evaluation metrics, and the Streamlit UI (via `streamlit.testing`).

## Project structure

```
app.py                       Streamlit UI
src/text2sql/
  config.py                  settings (.env)
  data/                      cleaning.py, report.py, synthetic.py (tests only)
  db/                        engine.py, setup.py (admin), executor.py (read-only)
  security/validator.py      SQLGlot AST validation
  retrieval/                 knowledge.py, store.py (ChromaDB), entities.py
  llm/                       ollama.py, mock.py, base.py
  agent/                     graph.py (LangGraph), state.py, prompts.py
  presentation/charts.py     chart selection + Plotly
  evaluation/                compare.py (result equivalence), runner.py (metrics)
sql/                         schema.sql, roles.sql, reference_queries.sql (12 hand-written queries)
data/reference/              market_aliases.csv, commodity_aliases.csv (reviewable mappings)
data/quality/                DATA_QUALITY_REPORT.md, profile.json, rejected_rows.csv, duplicate_conflicts.csv
data/raw/                    real CSVs (not committed)
scripts/                     prepare_data, init_db, load_data, build_index, run_evaluation
evaluation/                  benchmark.json (30 questions), build_benchmark.py, results/
tests/                       pytest suite
docs/                        architecture, explanation, interview prep, implementation report, ER diagram
```

## Limitations

- **Reference SQL and benchmark answers are "NEEDS HUMAN VERIFICATION".** They were hand-written and executed,
  but not independently confirmed.
- Small benchmark (30 items, no held-out split). The prompt fixes made after run 1 were informed by that same
  benchmark.
- A 7B local model makes semantic mistakes that the agent cannot detect (e.g. `LIMIT 1` instead of a per-group
  ranking). Executable-but-wrong answers are possible and are counted as wrong in the evaluation.
- LLM explanations are checked for invented **numbers** only; qualitative claims ("consistently higher") can still
  be inaccurate. The table and chart are the source of truth.
- About 15–30 s per answered question on an M-series laptop (three LLM calls).
- 12 market groups are flagged `needs_review` and stay unmerged until a human decides (e.g. `Chandvad` / `Chandwad`).
- Coverage is limited to 4 districts. Prices are Rs/quintal for crops and Rs/head for livestock, and the source has
  no unit column. Arrival quantities are not in the dataset.
- Postgres.app uses `trust` authentication on localhost, so the read-only password is not checked locally; privileges
  are still enforced. Use password authentication for any shared deployment.
- The first ChromaDB build downloads an ONNX embedding model (~80 MB) to `~/.cache/chroma`. `EMBEDDING_BACKEND=hash` works offline.
