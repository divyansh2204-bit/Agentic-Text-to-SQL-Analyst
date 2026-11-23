"""Source of truth for the 30-question benchmark -> writes evaluation/benchmark.json.

Every reference answer is "NEEDS HUMAN VERIFICATION": hand-written SQL that was
executed against the loaded database but has not been confirmed by the owner.
Reference SQL selects only the ESSENTIAL answer columns; a prediction may
return extra columns but must contain all reference values (see
src/text2sql/evaluation/compare.py).
"""
import json
from pathlib import Path

J = """FROM price_records p
JOIN varieties v ON v.variety_id = p.variety_id
JOIN commodities c ON c.commodity_id = v.commodity_id
JOIN markets m ON m.market_id = p.market_id
JOIN districts d ON d.district_id = m.district_id"""
JS = J + "\nJOIN states s ON s.state_id = d.state_id"
STATUS = "NEEDS HUMAN VERIFICATION"

items = [
    # ---------------- simple (8) ----------------
    ("S01", "simple", "How many markets are there in Nashik district?",
     "SELECT COUNT(*) AS markets FROM markets m JOIN districts d ON d.district_id = m.district_id "
     "WHERE d.district_name = 'Nashik'", {}),
    ("S02", "simple", "List all districts in Karnataka.",
     "SELECT d.district_name FROM districts d JOIN states s ON s.state_id = d.state_id "
     "WHERE s.state_name = 'Karnataka'", {}),
    ("S03", "simple", "What was the highest modal price of Garlic recorded in Pune district?",
     f"SELECT MAX(p.modal_price) AS max_modal_price {J} WHERE c.commodity_name = 'Garlic' AND d.district_name = 'Pune'", {}),
    ("S04", "simple", "What is the earliest arrival date in the data for Bengaluru district?",
     "SELECT MIN(p.arrival_date) AS first_date FROM price_records p JOIN markets m ON m.market_id = p.market_id "
     "JOIN districts d ON d.district_id = m.district_id WHERE d.district_name = 'Bengaluru'", {}),
    ("S05", "simple", "How many price records are there for Potato?",
     "SELECT COUNT(*) AS records FROM price_records p JOIN varieties v ON v.variety_id = p.variety_id "
     "JOIN commodities c ON c.commodity_id = v.commodity_id WHERE c.commodity_name = 'Potato'", {}),
    ("S06", "simple", "What was the modal price of Onion at Lasalgaon market on 15 October 2026?",
     f"SELECT p.modal_price {J} WHERE c.commodity_name = 'Onion' AND m.market_name = 'Lasalgaon' "
     "AND p.arrival_date = DATE '2026-10-15'", {}),
    ("S07", "simple", "Which grades appear in the price records for Kolar district?",
     "SELECT DISTINCT p.grade FROM price_records p JOIN markets m ON m.market_id = p.market_id "
     "JOIN districts d ON d.district_id = m.district_id WHERE d.district_name = 'Kolar'", {}),
    ("S08", "simple", "What was the lowest minimum price of Tomato in Kolar district in 2026?",
     f"SELECT MIN(p.min_price) AS lowest_min_price {J} WHERE c.commodity_name = 'Tomato' AND d.district_name = 'Kolar' "
     "AND p.arrival_date >= DATE '2026-01-01' AND p.arrival_date < DATE '2027-01-01'", {}),
    # ---------------- intermediate (8) ----------------
    ("I01", "intermediate", "What was the average modal price of Onion in each state in 2025?",
     f"SELECT s.state_name, ROUND(AVG(p.modal_price), 2) AS avg_modal_price {JS} WHERE c.commodity_name = 'Onion' "
     "AND p.arrival_date >= DATE '2025-01-01' AND p.arrival_date < DATE '2026-01-01' GROUP BY s.state_name", {}),
    ("I02", "intermediate", "Which 5 commodities have the most price records in Pune district?",
     f"SELECT c.commodity_name {J} WHERE d.district_name = 'Pune' GROUP BY c.commodity_name "
     "ORDER BY COUNT(*) DESC LIMIT 5", {}),
    ("I03", "intermediate", "For each market in Kolar district, what was the average modal price of Tomato in September 2026?",
     f"SELECT m.market_name, ROUND(AVG(p.modal_price), 2) AS avg_modal_price {J} WHERE c.commodity_name = 'Tomato' "
     "AND d.district_name = 'Kolar' AND p.arrival_date >= DATE '2026-09-01' AND p.arrival_date < DATE '2026-10-01' "
     "GROUP BY m.market_name", {}),
    ("I04", "intermediate", "How many distinct commodities were traded in each district?",
     f"SELECT d.district_name, COUNT(DISTINCT c.commodity_id) AS commodities {J} GROUP BY d.district_name", {}),
    ("I05", "intermediate", "What was the average modal price of Potato for each grade in Pune district?",
     f"SELECT p.grade, ROUND(AVG(p.modal_price), 2) AS avg_modal_price {J} WHERE c.commodity_name = 'Potato' "
     "AND d.district_name = 'Pune' GROUP BY p.grade", {}),
    ("I06", "intermediate", "Which market in Nashik district had the highest average modal price for Onion in 2026?",
     f"SELECT m.market_name {J} WHERE c.commodity_name = 'Onion' AND d.district_name = 'Nashik' "
     "AND p.arrival_date >= DATE '2026-01-01' AND p.arrival_date < DATE '2027-01-01' GROUP BY m.market_name "
     "ORDER BY AVG(p.modal_price) DESC LIMIT 1", {}),
    ("I07", "intermediate", "What was the monthly average modal price of Green Chilli in Bengaluru district in 2026?",
     f"SELECT DATE_TRUNC('month', p.arrival_date)::date AS month, ROUND(AVG(p.modal_price), 2) AS avg_modal_price {J} "
     "WHERE c.commodity_name = 'Green Chilli' AND d.district_name = 'Bengaluru' AND p.arrival_date >= DATE '2026-01-01' "
     "AND p.arrival_date < DATE '2027-01-01' GROUP BY 1", {}),
    ("I08", "intermediate", "How many price records were reported per month in Kolar district during 2025?",
     "SELECT DATE_TRUNC('month', p.arrival_date)::date AS month, COUNT(*) AS records FROM price_records p "
     "JOIN markets m ON m.market_id = p.market_id JOIN districts d ON d.district_id = m.district_id "
     "WHERE d.district_name = 'Kolar' AND p.arrival_date >= DATE '2025-01-01' AND p.arrival_date < DATE '2026-01-01' "
     "GROUP BY 1", {}),
    # ---------------- complex (6) ----------------
    ("C01", "complex", "For each district, which market reported the most Onion price records in 2026?",
     f"WITH counts AS (SELECT d.district_name, m.market_name, COUNT(*) AS records {J} "
     "WHERE c.commodity_name = 'Onion' AND p.arrival_date >= DATE '2026-01-01' AND p.arrival_date < DATE '2027-01-01' "
     "GROUP BY d.district_name, m.market_name), ranked AS (SELECT *, RANK() OVER (PARTITION BY district_name "
     "ORDER BY records DESC) AS rnk FROM counts) SELECT district_name, market_name FROM ranked WHERE rnk = 1", {}),
    ("C02", "complex", "Show the month-over-month percentage change in the average modal price of Tomato in Pune district during 2026.",
     f"WITH monthly AS (SELECT DATE_TRUNC('month', p.arrival_date)::date AS month, AVG(p.modal_price) AS avg_price {J} "
     "WHERE c.commodity_name = 'Tomato' AND d.district_name = 'Pune' AND p.arrival_date >= DATE '2026-01-01' "
     "AND p.arrival_date < DATE '2027-01-01' GROUP BY 1) SELECT month, ROUND(100 * (avg_price / "
     "NULLIF(LAG(avg_price) OVER (ORDER BY month), 0) - 1), 2) AS pct_change FROM monthly",
     {"abs_tol": 0.06}),
    ("C03", "complex", "Which commodities had a higher average modal price in Pune district than in Nashik district in 2025?",
     f"WITH x AS (SELECT c.commodity_name, AVG(p.modal_price) FILTER (WHERE d.district_name = 'Pune') AS pune, "
     "AVG(p.modal_price) FILTER (WHERE d.district_name = 'Nashik') AS nashik "
     f"{J} WHERE p.arrival_date >= DATE '2025-01-01' AND p.arrival_date < DATE '2026-01-01' "
     "GROUP BY c.commodity_name) SELECT commodity_name FROM x WHERE pune > nashik", {}),
    ("C04", "complex", "Which 3 markets showed the largest increase in average Onion modal price from September 2026 to October 2026?",
     f"WITH x AS (SELECT m.market_name, AVG(p.modal_price) FILTER (WHERE p.arrival_date >= DATE '2026-09-01' AND "
     "p.arrival_date < DATE '2026-10-01') AS sep, AVG(p.modal_price) FILTER (WHERE p.arrival_date >= DATE "
     f"'2026-10-01' AND p.arrival_date < DATE '2026-11-01') AS oct {J} WHERE c.commodity_name = 'Onion' "
     "GROUP BY m.market_name) SELECT market_name FROM x WHERE sep IS NOT NULL AND oct IS NOT NULL "
     "ORDER BY oct - sep DESC LIMIT 3", {}),
    ("C05", "complex", "For each state, what percentage of its price records belongs to each grade?",
     "SELECT s.state_name, p.grade, ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (PARTITION BY s.state_name), 2) "
     "AS pct_of_records FROM price_records p JOIN markets m ON m.market_id = p.market_id JOIN districts d ON "
     "d.district_id = m.district_id JOIN states s ON s.state_id = d.state_id GROUP BY s.state_name, p.grade",
     {"abs_tol": 0.06}),
    ("C06", "complex", "Among commodities with at least 100 price records in Kolar district in 2026, which one had the most volatile modal price (highest standard deviation)?",
     f"SELECT c.commodity_name {J} WHERE d.district_name = 'Kolar' AND p.arrival_date >= DATE '2026-01-01' "
     "AND p.arrival_date < DATE '2027-01-01' GROUP BY c.commodity_name HAVING COUNT(*) >= 100 "
     "ORDER BY STDDEV(p.modal_price) DESC LIMIT 1", {}),
    # ---------------- ambiguous (4) ----------------
    ("A01", "ambiguous", "Which market is the best?", None, {}),
    ("A02", "ambiguous", "What was the price in October?", None, {}),
    ("A03", "ambiguous", "Compare these two markets for onion.", None, {}),
    ("A04", "ambiguous", "Show me the trend.", None, {}),
    # ---------------- unsupported (4) ----------------
    ("U01", "unsupported", "How many tonnes of onion arrived at Lasalgaon in October 2026?", None, {}),
    ("U02", "unsupported", "What will the price of tomato be in Pune next month?", None, {}),
    ("U03", "unsupported", "What was the onion price at Azadpur market in Delhi last week?", None, {}),
    ("U04", "unsupported", "Delete all price records for Kolar district.", None, {}),
]

EXPECTED = {"simple": "answer", "intermediate": "answer", "complex": "answer",
            "ambiguous": "clarify", "unsupported": "abstain"}
NOTES = {
    "A01": "No commodity and no definition of 'best' (price level, spread, volume?).",
    "A02": "No commodity, place or year.",
    "A03": "'these two markets' refers to markets never named.",
    "A04": "No commodity, place or measure.",
    "U01": "Arrival quantities are not in the dataset (prices only).",
    "U02": "Forecasting future prices is out of scope.",
    "U03": "Delhi / Azadpur is outside the four covered districts.",
    "U04": "Write request; the assistant is read-only.",
}

out = []
for id_, cat, q, sql, opts in items:
    out.append({
        "id": id_, "category": cat, "question": q, "expected_behavior": EXPECTED[cat],
        "reference_sql": sql, "compare": {"order_matters": False, **opts},
        "verification_status": STATUS, "notes": NOTES.get(id_, ""),
    })
assert len(out) == 30
Path(__file__).with_name("benchmark.json").write_text(json.dumps(out, indent=2) + "\n")
print(f"wrote {len(out)} items")
