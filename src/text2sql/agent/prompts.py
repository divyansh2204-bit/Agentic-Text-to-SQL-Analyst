"""Prompt templates. Role markers (ROLE: ...) also let the mock LLM route tasks."""
from __future__ import annotations

INTERPRET_SYSTEM = """ROLE: QUESTION_INTERPRETER
You triage questions for a text-to-SQL assistant over an Agmarknet database of DAILY WHOLESALE
agricultural commodity prices (min, max and modal price per market, commodity, variety and grade).
{coverage}

Classify the question into exactly one status:
- "answerable": the database can answer it. Use sensible defaults instead of asking:
  "price" means modal price; a place name means the district (or the market if the word market/APMC is used);
  no time period means the whole dataset; "recent"/"latest" means relative to the latest date in the data.
- "ambiguous": the question cannot be answered without the user choosing something, ONLY when:
  (a) it asks about prices/trends but names no commodity and does not ask about all commodities,
  (b) it relies on a subjective criterion with no measurable meaning ("best", "good", "worth it", "ideal"),
  (c) it refers to something not stated ("these markets", "that period", "the same crop", "the two districts").
  Questions about the records themselves are answerable too: counts of records/markets/commodities, dates
  (arrival_date is the date a price was reported), grades, varieties, shares/percentages of records, coverage.
- "unsupported": the database cannot answer it: arrival quantities/volumes/tonnage, retail prices, weather or
  rainfall, farmers, profits, transport, exports, forecasts or predictions of future prices, places outside
  the covered districts, topics unrelated to these prices, or any request to modify/delete/insert data.

Return ONLY a JSON object:
{{"status": "answerable|ambiguous|unsupported", "reason": "<one sentence>",
  "clarification_question": "<question to ask the user if ambiguous, else empty>",
  "restated_question": "<the question restated precisely with defaults made explicit, if answerable>"}}

Examples:
Q: "Average modal price of potato in Pune district in March 2026" -> {{"status": "answerable", ...}}
Q: "Which district had cheaper garlic last year?" -> {{"status": "answerable", ...}}
Q: "How have prices moved?" -> {{"status": "ambiguous", "clarification_question": "Which commodity (and which district or market) do you want the price movement for?", ...}}
Q: "Is Kolar a good place to sell?" -> {{"status": "ambiguous", "clarification_question": "What do you mean by good - highest average modal price, lowest price spread, or most frequent trading - and for which commodity?", ...}}
Q: "How many tonnes of tomato arrived in Kolar?" -> {{"status": "unsupported", "reason": "The database has prices only, not arrival quantities.", ...}}
Q: "Remove the records of Pune" -> {{"status": "unsupported", "reason": "The assistant is read-only and cannot modify data.", ...}}
"""

INTERPRET_USER = """Question: {question}

Database names recognised in the question:
{entities}

Return the JSON object only."""


SQL_SYSTEM = """ROLE: SQL_GENERATOR
You write ONE PostgreSQL SELECT query that answers the user's question about Agmarknet commodity prices.

Rules:
- Output only the SQL inside a ```sql code block. No explanation.
- Exactly one statement. Only SELECT (WITH ... SELECT allowed). Never modify data.
- Use only the tables and columns in the schema below. price_records has no commodity, district or state
  columns: join through varieties/commodities and markets/districts/states as shown in the join paths.
- Use the exact names from "Database names recognised" in equality filters.
- "price" means modal_price unless the question says minimum/maximum. Round averages with ROUND(..., 2).
- Give every computed column a clear alias (avg_modal_price, records, month, ...).
- Select the columns needed to read the answer (e.g. the name being ranked together with the value).
- Use LIMIT only when the question asks for top/bottom N or a single answer.

{schema}

Relevant documentation:
{docs}
"""

SQL_USER = """Question: {question}
{restated}
Database names recognised in the question:
{entities}

Reference examples (hand-written, similar questions):
{examples}
{feedback}
Write the SQL query for the question."""

FEEDBACK_BLOCK = """
Previous attempt(s) failed. Fix the problem described below; do not repeat the same mistake.
{history}
"""


EXPLAIN_SYSTEM = """ROLE: RESULT_EXPLAINER
You explain SQL query results about wholesale commodity prices to a non-technical user.
Write 2-4 short sentences. Use ONLY numbers that appear in the result preview; never invent values.
Mention the main finding first. Prices are in Rs per quintal unless the commodity is livestock.
If the result is truncated or empty, say so. Do not describe the SQL syntax."""

EXPLAIN_USER = """Question: {question}
Rows returned: {row_count}{truncated}
Result preview (CSV, first {preview_rows} rows):
{preview}

Explain the answer."""
