# Agentic Text-to-SQL Analyst

A natural-language analytics application for exploring Agmarknet commodity prices across four Indian districts. Users ask questions in plain English and receive SQL queries, result tables, charts and short explanations.

## Live demo

**[Open the live app](https://agentic-text-to-sql-analyst.streamlit.app/)**: ask questions in
plain English; the agent writes and runs read-only SQL on a Neon copy of the database using
openai/gpt-oss-120b via Groq's free tier (limited daily budget, up to 2 attempts; this setup
scored 20/22 answerable, 28/30 overall on the benchmark). The recorded local qwen2.5-coder:7b
runs (18/22, 26/30) are shown in the app. Source: branch `streamlit-cloud-demo` (see
`deploy/README.md`).

The application uses LangGraph to coordinate question interpretation, context retrieval, SQL generation, validation and execution. It runs a local Qwen model through Ollama and queries PostgreSQL through a read-only database role.

The dataset contains **143,980 cleaned price records**. In the recorded 30-question benchmark, the application achieved **81.8% result-equivalence accuracy on 22 answerable questions** and **86.7% overall behaviour accuracy**. See [Evaluation](#evaluation) for the methodology and limitations.

## Features

- Converts natural-language questions into PostgreSQL queries using a local large language model (LLM).
- Retrieves schema information and example SQL from ChromaDB, with entity linking to database names.
- Validates generated SQL with SQLGlot and executes it through a read-only database role.
- Attempts to correct failed queries, with a maximum of three attempts.
- Returns result tables, CSV downloads, suitable Plotly charts and short explanations.
- Requests clarification for ambiguous questions and identifies questions outside the dataset's scope.
- Displays generated SQL, execution details, retry history and an agent trace.

## Screenshots

Captured from the running application with Ollama and PostgreSQL on 24 November 2026.

| Answer with chart and SQL | Clarification for an ambiguous question |
|---|---|
| ![Query results with a line chart and generated SQL](docs/screenshots/answer_line_chart.png) | ![Clarification requested for an ambiguous question](docs/screenshots/clarification.png) |

The explanation in the left screenshot incorrectly describes Nashik prices as consistently higher; the chart shows exceptions. Generated summaries can contain inaccurate qualitative claims, even when quoted numbers pass the application's checks.

## Contents

- [Architecture](#architecture)
- [Setup](#setup)
- [Getting the data](#getting-the-data)
- [Usage](#usage)
- [Evaluation](#evaluation)
- [Testing](#testing)
- [Project structure](#project-structure)
- [Limitations](#limitations)
- [Documentation](#documentation)

## Architecture

```mermaid
flowchart TD
    I["Interpret question"] -->|Answerable| R["Retrieve schema and examples"]
    I -->|Ambiguous or unsupported| O["Generate response"]
    R --> G["Generate SQL"]
    G --> V["Validate SQL"]
    V -->|Valid| X["Execute read-only query"]
    V -->|Invalid| E["Analyse error"]
    X -->|Success| C["Check results"]
    X -->|Error| E
    C -->|Checks pass| O
    C -->|Issue detected| E
    E -->|Retry available| G
    E -->|Attempts exhausted| O
```

The workflow allows up to three SQL-generation attempts. Execution uses a read-only transaction, a timeout and a row limit. Result checks can flag issues but do not guarantee semantic correctness.


| Component | Technology |
|---|---|
| Database | PostgreSQL 19 (Postgres.app), 6 normalised tables, read-only role `agmarknet_reader` |
| Data access | SQLAlchemy 2 + psycopg 3, pandas |
| Agent | LangGraph `StateGraph` with 8 nodes (`src/text2sql/agent/graph.py`) |
| LLM | Ollama `qwen2.5-coder:7b` (configurable); deterministic `MockLLM` / `ScriptedLLM` for tests |
| Retrieval | ChromaDB (ONNX all-MiniLM-L6-v2 embeddings) + entity linker over the DB vocabulary |
| SQL safety | SQLGlot AST validation + DB role + executor checks |
| UI | Streamlit + Plotly |
| Tests | pytest (226 tests) |

Schema (details: [docs/ER_DIAGRAM.md](docs/ER_DIAGRAM.md)):

The six tables connect states to districts, districts to markets, and markets to price records. Each price record references a variety, which belongs to a commodity.

`price_records(arrival_date, market_id, variety_id, grade, min_price, max_price, modal_price)`, unique per
(date, market, variety, grade). Variety names are not unique across commodities (`Other` appears under 111 commodities), so
varieties are keyed by `(commodity_id, variety_name)` and the commodity is reached through the variety.

## Setup

Prerequisites (tested on macOS, Apple Silicon, 16 GB RAM):

- Python **3.12**
- PostgreSQL (Postgres.app on `localhost:5432`; admin = your macOS user)
- [Ollama](https://ollama.com) with the model pulled: `ollama pull qwen2.5-coder:7b` (about 4.7 GB)

```bash
git clone https://github.com/divyansh2204-bit/Agentic-Text-to-SQL-Analyst.git
cd Agentic-Text-to-SQL-Analyst
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install -e .                    # makes `text2sql` importable (scripts also work without it)
cp .env.example .env                # optional: init_db.py creates .env and a read-only password if missing
```

Download the raw CSV files into `data/raw/` using [Getting the data](#getting-the-data), then prepare the database and retrieval index:

```bash
python scripts/prepare_data.py      # profile + clean + de-duplicate → data/processed, data/quality report
python scripts/init_db.py           # ADMIN: create DB 'agmarknet', schema, read-only role
python scripts/load_data.py         # ADMIN: load 143,980 rows
python scripts/build_index.py       # ChromaDB index (downloads the 80 MB embedding model once)
```

The admin account is used **only** by `init_db.py` and `load_data.py`. Everything the model generates runs as
`READONLY_DB_USER`.

## Getting the data

The project uses **Agmarknet Variety-wise Daily Market Prices** for Nashik and Pune in Maharashtra and Bengaluru and Kolar in Karnataka, covering 1 January 2025 to 31 October 2026. Cleaning reduced 148,493 raw rows to 143,980 records.

The raw files are **not** committed (`data/raw/` is git-ignored). The documented workflow uses manual downloads from data.gov.in after login:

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
(`Nasik` → `Nasik APMC` → `APMC Nasik `). Several commodity codes have 2–3 spellings. The dataset contains 8 grade values. 17 rows have zero prices or Min ≤ Modal ≤ Max violations (quarantined). There are 4,061 exact duplicates and
420 conflicting duplicate groups, all logged. Market merges are in a reviewable file,
[`data/reference/market_aliases.csv`](data/reference/market_aliases.csv): 171 raw names → 73 canonical markets. Possible
duplicates are flagged `needs_review` and deliberately **not** merged: 10 groups covering 24 market names (41 raw names, 14,260 raw rows).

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

| Metric | Run 1 (baseline) | Run 2 (after prompt and error-hint updates) |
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

Run 2 included an interpreter-prompt update and a column-location hint for database errors. These changes were informed by failures on the same benchmark; there is no held-out test set. Ollama used temperature 0 and seed 7.

The remaining errors involved a wrong column reference, incorrect ranking and window logic, and an answerable question classified as unsupported. **Retry-assisted success was 0% in both runs**, so the retry mechanism has not demonstrated an accuracy improvement on this benchmark.

The 12 example queries in `sql/reference_queries.sql` are AI-assisted reference queries, executed but not independently verified; the 22 benchmark reference queries have the same status. These results describe this small benchmark, rather than general performance on unseen questions.

Detailed results:

- [Baseline evaluation report](evaluation/results/run1_ollama_baseline.md)
- [Evaluation after updates](evaluation/results/run2_ollama_after_fixes.md)
- [Baseline raw results](evaluation/results/20261124_030900_ollama_qwen2.5-coder_7b.json)
- [Raw results after updates](evaluation/results/20261124_031606_ollama_qwen2.5-coder_7b.json)

The mock evaluation is a **pipeline smoke test only**. It receives the reference SQL, so its 30/30 result does not measure model quality.

## Testing

```bash
pytest                    # 226 tests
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
sql/                         schema.sql, roles.sql, reference_queries.sql (12 AI-assisted reference queries)
data/reference/              market_aliases.csv, commodity_aliases.csv (reviewable mappings)
data/quality/                DATA_QUALITY_REPORT.md, profile.json, rejected_rows.csv, duplicate_conflicts.csv
data/raw/                    real CSVs (not committed)
scripts/                     prepare_data, init_db, load_data, build_index, run_evaluation
evaluation/                  benchmark.json (30 questions), build_benchmark.py, results/
tests/                       pytest suite
docs/                        project documentation and screenshots
```

## Limitations

- **Evaluation scope:** The 30-question benchmark has no held-out split, informed the prompt updates, and uses reference queries that have not been independently validated.
- **SQL correctness:** A query can execute successfully and still answer the wrong question. Such results are counted as incorrect in the evaluation.
- **Generated explanations:** Numeric checks do not establish that qualitative statements are correct. Tables and charts show the executed query's results, but those results may still reflect an incorrect query.
- **Latency:** Answered questions typically take about 15–30 seconds on the documented M-series laptop setup. The benchmark mean includes questions that do not require SQL execution.
- **Data coverage:** The dataset covers four districts and has no arrival quantities or explicit unit column. Prices are Rs/quintal for crops and Rs/head for livestock.
- **Market names:** 10 groups covering 24 market names (41 raw names, 14,260 raw rows) remain flagged `needs_review` and unmerged pending review, including ambiguous aliases such as `Chandvad` / `Chandwad`.
- **Local authentication:** The documented Postgres.app setup uses `trust` authentication on localhost. Database privileges remain enforced, but the password is not checked locally; shared deployments should use password authentication.
- **Embedding download:** The first ChromaDB build downloads an ONNX embedding model of approximately 80 MB to `~/.cache/chroma`. `EMBEDDING_BACKEND=hash` is available for offline operation.

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [Project explanation](docs/PROJECT_EXPLANATION.md)
- [Implementation report](docs/IMPLEMENTATION_REPORT.md)
- [Database schema](docs/ER_DIAGRAM.md)
- [Data quality report](data/quality/DATA_QUALITY_REPORT.md)
