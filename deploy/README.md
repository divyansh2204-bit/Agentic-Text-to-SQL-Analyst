# Live demo on Streamlit Community Cloud

The live demo runs the same agent as the local version with three swaps: the LLM is
`openai/gpt-oss-120b` on the Groq free API, the database is a read-only copy on the Neon free
plan, and the app runs in cloud mode (`CLOUD_DEMO=1`). Everything stays on free tiers; no card.

## What is live and what is recorded

| | Live in the app | Recorded (committed files, not re-run) |
|---|---|---|
| Model | `openai/gpt-oss-120b` via Groq | `qwen2.5-coder:7b` via local Ollama |
| Database | Neon copy (same 143,980 rows) | local PostgreSQL |
| SQL attempts | up to 2 | up to 3 |
| Benchmark | Groq run file, if recorded | run 1: 17/22 answerable, 25/30 overall; run 2: 18/22, 26/30 |

The "Recorded benchmark" tab reads `evaluation/results/*.json`: the two local runs, and any
`*_groq_*.json` run made with `scripts/run_groq_benchmark.py`. Reference answers are
AI-assisted, executed but not independently verified.

## Limits in cloud mode

One Groq key is shared by every visitor, so the app budgets like a shared service:

| Limit | Value | Groq free plan (per model) |
|---|---|---|
| Tokens per rolling minute | 7,000 | 8,000 |
| Tokens per UTC day | 180,000 | 200,000 |
| Requests per UTC day | 90 | 100 |
| Requests per rolling minute | 8 | 10 |
| Live questions per visitor session | 5 | - |
| Question length | 300 characters | - |

* A question needs 1 call (ambiguous/unsupported) to 4 calls (2 SQL attempts), about 3,500 tokens
  when answered. Roughly 25-30 live questions per day in total.
* Repeated questions are answered from a shared in-memory cache and cost nothing.
* `?q=` links obey the same limits.
* The budget is in memory and restarts with the app. It also reads Groq's rate-limit headers, so
  requests made elsewhere with the same key (for example a benchmark run) are counted. A Groq 429
  is shown as a friendly message with the wait time.
* Visitors never see the database host or raw database error text (only the error category and
  the hint). The API key and database URL are never shown or logged.

## Streamlit settings

* Repository: `divyansh2204-bit/Agentic-Text-to-SQL-Analyst`
* Branch: `streamlit-cloud-demo`
* Main file path: `app.py`
* Python version (Advanced settings): 3.12
* Requirements: `requirements.txt` at the repository root (the local file; its
  `pysqlite3-binary` line only installs on Linux x86_64)

Secrets (Advanced settings → Secrets). Root-level keys become environment variables:

```toml
CLOUD_DEMO = "1"
LLM_PROVIDER = "groq"
GROQ_MODEL = "openai/gpt-oss-120b"
GROQ_API_KEY = "<your Groq API key>"
READONLY_DATABASE_URL = "postgresql://<reader_role>:<reader_password>@<neon-endpoint-host>/<database>?sslmode=require"
```

Use the **direct** (non-pooled) Neon host for `READONLY_DATABASE_URL` and the read-only role,
never the admin role. The admin connection string stays in your local `.env` and is only used
for setup and loading.

## Neon notes

* Free plan: 1 GB storage per project (the database is about 34 MB), 100 CU-hours per month,
  scale to zero after 5 minutes (first query after idle takes a few hundred ms longer).
* Neon has no superuser. The read-only role is created with SQL (not in the Neon console,
  whose roles get `neon_superuser` membership).
* If the connection rejects libpq startup options, the app reconnects without them; the role's
  own `default_transaction_read_only` and `statement_timeout`, plus the executor's
  `BEGIN READ ONLY` and `SET LOCAL statement_timeout`, still apply.

## Startup

On first start the app builds the ChromaDB index in a temp directory from committed sources
(schema docs, `sql/reference_queries.sql`) plus a coverage document read from the database, and
downloads the ONNX MiniLM embedding model (about 80 MB) once. If the system SQLite is older than
3.35 (Debian 11), `pysqlite3-binary` is used instead.

Without `GROQ_API_KEY` or `READONLY_DATABASE_URL` the app still starts, shows the recorded
benchmark, and says that live answers are unavailable.
