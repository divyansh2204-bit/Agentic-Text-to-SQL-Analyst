# Project Explanation (for beginners)

This guide explains the project from the ground up, for someone who knows some Python but has not built a
text-to-SQL system before. Read it top to bottom once; afterwards use it as a map of the code.

---

## 1. What problem does this solve?

India's Agmarknet portal publishes daily wholesale prices for agricultural commodities: onions, tomatoes,
pulses, even livestock. Each price is reported for a market on a date. The data is useful, but answering a question
like *"How did onion prices in Nashik change month by month in 2026?"* normally means writing SQL.

This project lets you ask that question in plain English. An **agent** works out what you mean, writes the
SQL, checks it is safe, runs it on a PostgreSQL database with a read-only account, fixes its own mistakes
(up to three attempts), and shows you a table, a chart and a short explanation.

## 2. Key vocabulary

| Term | Meaning here |
|---|---|
| **Modal price** | The most common price at which a commodity traded that day in that market. It is the default "price". |
| **Min / Max price** | The day's lowest and highest prices. |
| **Rs/quintal** | Rupees per 100 kg, the unit for crops (livestock is priced per animal). |
| **APMC** | Agricultural Produce Market Committee, a regulated wholesale market ("market yard"). |
| **Grade** | Quality class reported with a price (FAQ = fair average quality, Non-FAQ, Local, Small, ...). |
| **Variety** | A sub-type of a commodity (e.g. onion variety *Red*). Often just "Other". |
| **Text-to-SQL** | Turning a natural-language question into a database query. |
| **LLM** | Large language model; here a local model (`qwen2.5-coder:7b`) run by **Ollama** on your laptop. |
| **Agent** | A program that uses an LLM inside a loop of steps (plan, act, check, retry), not just a single call. |
| **LangGraph** | A library for writing such step-by-step workflows as a graph of nodes and edges. |
| **ChromaDB** | A *vector database*: it stores text as numeric vectors so you can find "similar" text quickly. |
| **Embedding** | The numeric vector that represents a piece of text. |
| **SQLGlot** | A Python library that parses SQL into a tree (an *AST*), which lets us inspect exactly what a query does. |
| **Read-only role** | A PostgreSQL user that is only allowed to read (SELECT), never change data. |

## 3. The data and why it needed cleaning

The four CSV files in `data/raw/` (Nashik, Pune, Bengaluru, Kolar; 148,493 rows) came from data.gov.in. Before designing
anything we **profiled** them (`scripts/prepare_data.py` → `data/quality/DATA_QUALITY_REPORT.md`) and found:

1. **Markets were renamed.** "Nasik" became "Nasik APMC" in November 2025 and "APMC Nasik " (with a trailing
   space) in August 2026. Without fixing this, one market's history splits into three.
2. **Commodity names are spelled differently** for the same code: "Black Gram (Urd Beans)(Whole)" and
   "Black Gram(Urd Beans)(Whole)".
3. **Duplicates.** Some rows describe the same observation twice. After merging renamed markets there are more,
   because in the overlap weeks both names reported the same day.
4. **Bad prices.** A few rows have zero prices or a modal price outside the min–max range.
5. **"Other" variety** dominates in Maharashtra.

How we handled them:

* **Whitespace** is trimmed everywhere.
* **Markets** are mapped through a CSV file you can open and review: `data/reference/market_aliases.csv`.
  Only obvious variants are merged automatically (extra spaces, "APMC" at the start or end). Names that
  *might* be the same market but are worded differently (e.g. "Chandvad" vs "Chandwad", "Pimpalgaon" vs
  "Pimpalgaon Baswant") are marked `needs_review` and left separate. A human should decide, not the code.
* **Commodities** get one canonical name per code (the most common spelling).
* **Invalid rows** are moved to `data/quality/rejected_rows.csv` with a reason.
* **Duplicates**: identical copies are dropped. If two rows disagree on price, the first is kept and both are
  written to `data/quality/duplicate_conflicts.csv`, so nothing disappears silently.

## 4. The database design

We use six tables, a classic **normalised** design: each fact is stored once.

```
states ─< districts ─< markets ─< price_records >─ varieties >─ commodities
```

(`A ─< B` means "one A has many B".)

A beginner's question: *why not keep everything in one big table like the CSV?* Because repeated text
(state, district and market names on every row) wastes space and can become inconsistent. Normalising
puts each name in one place, and the rows refer to it by an ID number.

A subtle point is the relationship between commodities and varieties. The variety name "Other" belongs to more than 100
commodities, so a variety name alone does not tell you the commodity. We therefore store varieties *per commodity*
(`varieties.commodity_id`), and a price record only stores `variety_id`. Through the variety you always reach
exactly one commodity. This was checked on the data ("functional dependency" checks in the quality report).

**Constraints** protect the data: prices must be positive, min ≤ modal ≤ max, grade must be one of
eight known values, and one price exists per (date, market, variety, grade).

## 5. How a question flows through the agent

Open `src/text2sql/agent/graph.py`. The workflow is a graph of eight steps ("nodes"):

1. **interpret_question.** First, quick rules catch dangerous requests ("delete ...") without involving
   the model. Then the LLM classifies the question:
   * *answerable*: we can write SQL for it;
   * *ambiguous*: something essential is missing ("Which market is the best?": best by what, for which crop?),
     so we ask the user a clarifying question;
   * *unsupported*: the database cannot answer it (weather, quantities, forecasts, other states), so we
     say so instead of inventing an answer.

   This step also runs the **entity linker**, which spots database names in your question. If you type
   "cucumber" it finds the official name `Cucumbar(Kheera)`; if you type "Nasik" it finds district `Nashik`.
2. **retrieve_context.** Searches ChromaDB for (a) the schema documents and business rules most related to the
   question and (b) the most similar example queries (AI-assisted, executed but not independently verified). This is **retrieval-augmented
   generation (RAG)**: we give the model relevant notes instead of hoping it remembers everything.
3. **generate_sql.** Sends the model the schema map, the retrieved notes, the recognised names, the
   examples, and any errors from earlier attempts. The model replies with one SQL query.
4. **validate_sql.** SQLGlot parses the SQL into a tree and checks every part of it: only one statement, only
   SELECT, only our six tables, no dangerous functions. It also adds a row LIMIT. The SQL that runs is
   rebuilt from the checked tree.
5. **execute_sql.** Runs the query as the read-only database user, inside a read-only transaction with
   a time limit.
6. **verify_results.** Did the query use the names from the question? Did it return any rows? Are the results
   all empty (NULL)?
7. **analyze_error.** If anything failed, this step explains what went wrong in terms the model can act on.
   For example: "column `v.grade` does not exist; `grade` belongs to `price_records` (use `p.grade`)".
   Then it goes back to step 3. After **three** attempts it stops.
8. **generate_response.** Picks a chart only when it makes sense (time → line chart, categories → bar chart,
   one number → no chart) and writes a short explanation. If the model's explanation quotes numbers that are not in the
   result, it is replaced by a plain factual summary.

Why is this "agentic" and not just one LLM call? The program makes decisions (answer, clarify, or refuse),
uses tools (retrieval, database), checks its own output, and corrects itself in a loop with a clear stop
condition.

## 6. Security in plain words

The model writes SQL, and model output cannot be fully trusted. So we never rely on one safety check:

1. Requests to change data are refused before the model sees them.
2. Every query is parsed and inspected; anything other than a single read-only SELECT on our six tables
   is rejected.
3. The query runs as a database user that **cannot** write. The database itself refuses INSERT,
   UPDATE, DELETE or CREATE, even if checks 1 and 2 were bypassed.
4. Each query gets a timeout (5 seconds) and a row limit (500).
5. The code refuses to run model SQL if it finds itself connected as an administrator.

The administrator account is used only by the setup scripts that create and load the database.

## 7. How we know it works

* **Tests** (`tests/`, 226 tests) cover cleaning, constraints, the validator, injection attempts,
  retry termination, execution, retrieval, charts, the UI and the evaluation code. Tests use a separate
  throw-away database filled with **synthetic** data (clearly fake names like "Rivertown"), so they never
  touch the real data.
* **The benchmark** (`evaluation/benchmark.json`) has 30 questions: 22 answerable at three difficulty levels,
  4 ambiguous and 4 unsupported. For answerable ones we compare the agent's **result table** with the table
  produced by an AI-assisted reference query (executed, not independently verified). We don't compare SQL text, because two different queries can be equally correct.
  A query that runs but gives different numbers counts as **wrong**.
* The reference queries and reference answers are marked **NEEDS HUMAN VERIFICATION**: they were
  written and executed carefully, but nobody has independently confirmed them yet.

## 8. Running it yourself

See the README for exact commands. In short:

```bash
python3.12 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
python scripts/prepare_data.py      # clean data, write quality report
python scripts/init_db.py           # create DB, schema, read-only role
python scripts/load_data.py         # load cleaned rows
python scripts/build_index.py       # build ChromaDB index
streamlit run app.py                # open the app
pytest                              # run tests
python scripts/run_evaluation.py    # run the benchmark (needs Ollama)
```

## 9. Where to look when you want to change something

| I want to... | Edit |
|---|---|
| Fix a market merge decision | `data/reference/market_aliases.csv`, then re-run `prepare_data.py` and `load_data.py` |
| Teach the agent a business rule | `src/text2sql/retrieval/knowledge.py` (`SCHEMA_DOCS`), then `build_index.py` |
| Add a few-shot example | `sql/reference_queries.sql` (keep the metadata block format) |
| Use another local model | `OLLAMA_MODEL=...` in `.env` (after `ollama pull ...`) |
| Change retry count / timeout / row limit | `MAX_SQL_ATTEMPTS`, `STATEMENT_TIMEOUT_MS`, `MAX_RESULT_ROWS` in `.env` |
| Allow another SQL function | `ALLOWED_ANONYMOUS_FUNCTIONS` in `src/text2sql/security/validator.py` |
| Add benchmark questions | `evaluation/build_benchmark.py`, then run it to regenerate `benchmark.json` |
