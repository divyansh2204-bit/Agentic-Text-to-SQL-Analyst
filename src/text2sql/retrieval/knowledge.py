"""Schema knowledge base: documents indexed in ChromaDB.

* ``PINNED_SCHEMA`` - a compact map of all six tables and join paths. The
  schema is small, and a missing table makes SQL generation fail outright,
  so this summary is always sent to the model.
* ``SCHEMA_DOCS`` - detailed table/column descriptions and business rules.
  These are retrieved by similarity so the prompt only carries the details
  relevant to the question.
* ``coverage_doc`` - built from the live database (date range, geography).
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import Engine, text

PINNED_SCHEMA = """\
PostgreSQL schema (6 tables, schema public):
states(state_id PK, state_name)
districts(district_id PK, state_id FK->states, district_name)
markets(market_id PK, district_id FK->districts, market_name)
commodities(commodity_id PK, commodity_code, commodity_name)
varieties(variety_id PK, commodity_id FK->commodities, variety_name)
price_records(price_record_id PK, arrival_date DATE, market_id FK->markets, variety_id FK->varieties,
              grade TEXT, min_price NUMERIC, max_price NUMERIC, modal_price NUMERIC)

Join paths (price_records has NO commodity_id, state_id or district_id column):
  price_records p JOIN varieties v ON v.variety_id = p.variety_id
                  JOIN commodities c ON c.commodity_id = v.commodity_id
  price_records p JOIN markets m ON m.market_id = p.market_id
                  JOIN districts d ON d.district_id = m.district_id
                  JOIN states s ON s.state_id = d.state_id
"""


@dataclass(frozen=True)
class KnowledgeDoc:
    id: str
    kind: str      # table | rule | coverage
    title: str
    text: str


SCHEMA_DOCS: list[KnowledgeDoc] = [
    KnowledgeDoc("table_states", "table", "Table states",
                 "Table states: one row per Indian state. Columns: state_id (PK), state_name (e.g. 'Maharashtra', "
                 "'Karnataka'). Join: districts.state_id = states.state_id. Use for state-level filters and grouping."),
    KnowledgeDoc("table_districts", "table", "Table districts",
                 "Table districts: one row per district. Columns: district_id (PK), state_id (FK states), "
                 "district_name (e.g. 'Nashik', 'Pune', 'Bengaluru', 'Kolar'). Join: markets.district_id = "
                 "districts.district_id. Use for district-level questions ('in Nashik district')."),
    KnowledgeDoc("table_markets", "table", "Table markets",
                 "Table markets: agricultural markets (APMC yards and private markets). Columns: market_id (PK), "
                 "district_id (FK districts), market_name (e.g. 'Lasalgaon', 'Pune', 'Pune(Moshi)', 'Kolar'). "
                 "Join: price_records.market_id = markets.market_id. A market name in parentheses such as "
                 "'Pune(Moshi)' is a separate sub-yard of the main market 'Pune'."),
    KnowledgeDoc("table_commodities", "table", "Table commodities",
                 "Table commodities: one row per commodity. Columns: commodity_id (PK), commodity_code (Agmarknet "
                 "code), commodity_name (e.g. 'Onion', 'Tomato', 'Potato', 'Cucumbar(Kheera)', "
                 "'Bhindi(Ladies Finger)'). Join: varieties.commodity_id = commodities.commodity_id. To filter "
                 "price_records by commodity you must go through varieties."),
    KnowledgeDoc("table_varieties", "table", "Table varieties",
                 "Table varieties: varieties of a commodity. Columns: variety_id (PK), commodity_id (FK commodities), "
                 "variety_name (e.g. 'Other', 'Local', 'Red', 'Unhali'). variety_name is only unique within a "
                 "commodity. Join: price_records.variety_id = varieties.variety_id."),
    KnowledgeDoc("table_price_records", "table", "Table price_records",
                 "Table price_records: one daily wholesale price observation. Columns: price_record_id (PK), "
                 "arrival_date (DATE), market_id (FK markets), variety_id (FK varieties), grade, min_price, "
                 "max_price, modal_price (NUMERIC, rupees). Unique per (arrival_date, market_id, variety_id, grade). "
                 "Number of records / reports = COUNT(*)."),
    KnowledgeDoc("rule_price_measure", "rule", "Which price column to use",
                 "Price semantics: modal_price is the most common traded price and is the default meaning of "
                 "'price', 'average price' or 'typical price'. min_price and max_price are the day's lowest and "
                 "highest prices; use them only when the question says minimum/lowest or maximum/highest price. "
                 "Price spread = max_price - min_price. Prices are Rs per quintal (100 kg) for crops and Rs per "
                 "head for livestock (Cow, Ox, She Buffalo, Goat, Sheep)."),
    KnowledgeDoc("rule_aggregation", "rule", "Aggregation conventions",
                 "Aggregation: average price = AVG(modal_price) across all matching records (all varieties and "
                 "grades unless the question filters them). Round money with ROUND(AVG(p.modal_price), 2). "
                 "Use COUNT(*) for number of records/reports. Highest/lowest single price: MAX/MIN or ORDER BY ... "
                 "LIMIT n. Always GROUP BY every non-aggregated selected column."),
    KnowledgeDoc("rule_dates", "rule", "Date handling",
                 "Dates: arrival_date is a DATE. Month filter: arrival_date >= DATE '2026-10-01' AND arrival_date "
                 "< DATE '2026-11-01'. Year filter: arrival_date >= DATE '2025-01-01' AND arrival_date < "
                 "DATE '2026-01-01'. Monthly trend: DATE_TRUNC('month', arrival_date)::date AS month, GROUP BY 1 "
                 "ORDER BY 1. Weekday: EXTRACT(DOW FROM arrival_date). Relative periods such as 'last month' or "
                 "'recent' mean relative to the latest date in the data (SELECT MAX(arrival_date) FROM "
                 "price_records), not today's date."),
    KnowledgeDoc("rule_names", "rule", "Matching names exactly",
                 "Names: use the exact canonical names from the database in equality filters, e.g. "
                 "c.commodity_name = 'Onion', d.district_name = 'Nashik', m.market_name = 'Lasalgaon'. Some names "
                 "keep source spellings: 'Cucumbar(Kheera)', 'Bhindi(Ladies Finger)', 'Ridgeguard(Tori)'. When the "
                 "resolved-entity list gives a name, copy it exactly. If unsure use ILIKE '%onion%' on the name."),
    KnowledgeDoc("rule_place_disambiguation", "rule", "District vs market with the same name",
                 "Disambiguation: 'Pune', 'Kolar' and 'Bengaluru' are each both a district name and a market name. "
                 "'in Pune' or 'Pune district' means the district (filter districts.district_name, "
                 "covering all its markets). 'Pune market' or 'Pune APMC' means markets.market_name = 'Pune'. "
                 "Nashik district's main market is named 'Nasik'."),
    KnowledgeDoc("rule_market_history", "rule", "Market renames and sub-yards",
                 "Market history: Agmarknet renamed markets in Nov 2025 and Aug 2026 (e.g. 'Nasik' -> 'Nasik APMC' -> "
                 "'APMC Nasik'). These were merged into one canonical market name, so a market's full history is "
                 "under one market_name. Sub-yards keep their own names, e.g. 'Lasalgaon(Niphad)', "
                 "'Pune(Manjri)'."),
    KnowledgeDoc("rule_grade_variety", "rule", "Grades and varieties",
                 "Grade values: 'FAQ' (fair average quality), 'Non-FAQ', 'Local', 'Small', 'Medium', 'Large', "
                 "'Ref grade-1', 'Ref grade-2'. Variety is 'Other' for most Maharashtra records, so do not filter "
                 "by variety unless the question names one. Filter variety with v.variety_name."),
    KnowledgeDoc("rule_windows", "rule", "Window functions and comparisons",
                 "Comparisons: change over time with LAG(x) OVER (ORDER BY month) inside a CTE of monthly averages; "
                 "percent change = 100 * (new / NULLIF(old, 0) - 1). Rankings: ROW_NUMBER() / RANK() OVER "
                 "(PARTITION BY ... ORDER BY ... DESC). Side-by-side comparison: AVG(p.modal_price) FILTER (WHERE "
                 "d.district_name = 'Nashik') AS nashik_avg. Moving average: AVG(x) OVER (ORDER BY day ROWS "
                 "BETWEEN 6 PRECEDING AND CURRENT ROW)."),
    KnowledgeDoc("rule_volatility", "rule", "Volatility and variability",
                 "Volatility / variability of prices: STDDEV(p.modal_price) or the coefficient of variation "
                 "STDDEV(p.modal_price) / NULLIF(AVG(p.modal_price), 0). Price range over a period: "
                 "MAX(p.modal_price) - MIN(p.modal_price)."),
    KnowledgeDoc("rule_scope", "rule", "What the database does not contain",
                 "Not available: arrival quantities/volumes (tonnes), retail prices, weather, rainfall, farmer "
                 "details, transport costs, exports, forecasts, or any district outside Nashik, Pune, Bengaluru "
                 "and Kolar. Questions needing these cannot be answered from this database."),
]


def coverage_doc(engine: Engine) -> KnowledgeDoc:
    """Build a data-coverage document from the live database (read-only)."""
    with engine.connect() as conn:
        dmin, dmax, n = conn.execute(text(
            "SELECT MIN(arrival_date), MAX(arrival_date), COUNT(*) FROM price_records")).one()
        geo = conn.execute(text(
            "SELECT s.state_name, d.district_name, COUNT(DISTINCT m.market_id), MIN(p.arrival_date), "
            "MAX(p.arrival_date) FROM markets m JOIN districts d USING (district_id) JOIN states s USING (state_id) "
            "LEFT JOIN price_records p USING (market_id) GROUP BY 1, 2 ORDER BY 1, 2")).all()
        n_comm = conn.execute(text("SELECT COUNT(*) FROM commodities")).scalar()
    parts = [f"{d} district ({s}): {k} markets, data {a} to {b}" for s, d, k, a, b in geo]
    body = (f"Data coverage: {n:,} price records from {dmin} to {dmax} (latest date {dmax}). "
            f"{n_comm} commodities. Only these districts exist: " + "; ".join(parts) + ".")
    return KnowledgeDoc("coverage", "coverage", "Data coverage", body)
