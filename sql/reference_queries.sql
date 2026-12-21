-- =====================================================================
-- AI-assisted reference queries, executed but not independently verified.
--
-- STATUS: every query below is "NEEDS HUMAN VERIFICATION". They were written
-- with AI assistance during development and executed successfully against the
-- loaded database, but their results have not yet been confirmed by the
-- project owner.
--
-- Used for: (a) few-shot examples retrieved from ChromaDB,
--           (b) documentation of the schema's join paths.
-- Kept separate from generated SQL (which is never written to this file).
--
-- Conventions used by all queries
--  * "price" means modal_price unless the question says min/max.
--  * Prices are averaged across all varieties and grades unless filtered.
--  * Market/commodity names are the canonical names in the database.
--
-- Format: a metadata block of "-- @key: value" lines, then one statement.
-- =====================================================================

-- @id: RQ01
-- @title: Highest onion prices at one market in a month
-- @question: Show the 10 highest modal prices for Onion at Lasalgaon market in October 2026, with date, variety and grade.
-- @concepts: filtering, sorting, multi-table join, date filtering
-- @status: NEEDS HUMAN VERIFICATION
SELECT p.arrival_date, v.variety_name, p.grade, p.min_price, p.modal_price, p.max_price
FROM price_records p
JOIN varieties v   ON v.variety_id = p.variety_id
JOIN commodities c ON c.commodity_id = v.commodity_id
JOIN markets m     ON m.market_id = p.market_id
WHERE c.commodity_name = 'Onion'
  AND m.market_name = 'Lasalgaon'
  AND p.arrival_date >= DATE '2026-10-01' AND p.arrival_date < DATE '2026-11-01'
ORDER BY p.modal_price DESC, p.arrival_date
LIMIT 10;

-- @id: RQ02
-- @title: Average tomato price per district in 2025
-- @question: What was the average modal price of Tomato in each district during 2025?
-- @concepts: aggregation, grouping, multi-table join, date filtering
-- @status: NEEDS HUMAN VERIFICATION
SELECT d.district_name, ROUND(AVG(p.modal_price), 2) AS avg_modal_price, COUNT(*) AS records
FROM price_records p
JOIN varieties v   ON v.variety_id = p.variety_id
JOIN commodities c ON c.commodity_id = v.commodity_id
JOIN markets m     ON m.market_id = p.market_id
JOIN districts d   ON d.district_id = m.district_id
WHERE c.commodity_name = 'Tomato'
  AND p.arrival_date BETWEEN DATE '2025-01-01' AND DATE '2025-12-31'
GROUP BY d.district_name
ORDER BY avg_modal_price DESC;

-- @id: RQ03
-- @title: Record counts per state and grade
-- @question: How many price records does each state have for each grade?
-- @concepts: aggregation, grouping, multi-table join, sorting
-- @status: NEEDS HUMAN VERIFICATION
SELECT s.state_name, p.grade, COUNT(*) AS records
FROM price_records p
JOIN markets m   ON m.market_id = p.market_id
JOIN districts d ON d.district_id = m.district_id
JOIN states s    ON s.state_id = d.state_id
GROUP BY s.state_name, p.grade
ORDER BY s.state_name, records DESC;

-- @id: RQ04
-- @title: Markets reporting potato in a district and month
-- @question: Which markets in Pune district reported Potato prices in September 2026, and how many reports did each submit?
-- @concepts: filtering, multi-table join, aggregation, date filtering, sorting
-- @status: NEEDS HUMAN VERIFICATION
SELECT m.market_name, COUNT(*) AS reports, ROUND(AVG(p.modal_price), 2) AS avg_modal_price
FROM price_records p
JOIN varieties v   ON v.variety_id = p.variety_id
JOIN commodities c ON c.commodity_id = v.commodity_id
JOIN markets m     ON m.market_id = p.market_id
JOIN districts d   ON d.district_id = m.district_id
WHERE c.commodity_name = 'Potato'
  AND d.district_name = 'Pune'
  AND p.arrival_date >= DATE '2026-09-01' AND p.arrival_date < DATE '2026-10-01'
GROUP BY m.market_name
ORDER BY reports DESC, m.market_name;

-- @id: RQ05
-- @title: Monthly onion price trend in a district
-- @question: Show the monthly average modal price of Onion in Nashik district during 2026.
-- @concepts: date filtering, aggregation, grouping, multi-table join, time series
-- @status: NEEDS HUMAN VERIFICATION
SELECT DATE_TRUNC('month', p.arrival_date)::date AS month,
       ROUND(AVG(p.modal_price), 2) AS avg_modal_price,
       COUNT(*) AS records
FROM price_records p
JOIN varieties v   ON v.variety_id = p.variety_id
JOIN commodities c ON c.commodity_id = v.commodity_id
JOIN markets m     ON m.market_id = p.market_id
JOIN districts d   ON d.district_id = m.district_id
WHERE c.commodity_name = 'Onion'
  AND d.district_name = 'Nashik'
  AND p.arrival_date >= DATE '2026-01-01' AND p.arrival_date < DATE '2027-01-01'
GROUP BY 1
ORDER BY 1;

-- @id: RQ06
-- @title: Commodities priced above the district average
-- @question: Which commodities had an average modal price above the overall average modal price of all commodities in Pune district in 2025?
-- @concepts: subquery, aggregation, grouping, HAVING, multi-table join, date filtering
-- @status: NEEDS HUMAN VERIFICATION
SELECT c.commodity_name, ROUND(AVG(p.modal_price), 2) AS avg_modal_price
FROM price_records p
JOIN varieties v   ON v.variety_id = p.variety_id
JOIN commodities c ON c.commodity_id = v.commodity_id
JOIN markets m     ON m.market_id = p.market_id
JOIN districts d   ON d.district_id = m.district_id
WHERE d.district_name = 'Pune'
  AND p.arrival_date BETWEEN DATE '2025-01-01' AND DATE '2025-12-31'
GROUP BY c.commodity_name
HAVING AVG(p.modal_price) > (
    SELECT AVG(p2.modal_price)
    FROM price_records p2
    JOIN markets m2   ON m2.market_id = p2.market_id
    JOIN districts d2 ON d2.district_id = m2.district_id
    WHERE d2.district_name = 'Pune'
      AND p2.arrival_date BETWEEN DATE '2025-01-01' AND DATE '2025-12-31'
)
ORDER BY avg_modal_price DESC;

-- @id: RQ07
-- @title: Top 3 most-reported commodities per district
-- @question: What are the three most frequently reported commodities in each district?
-- @concepts: common table expression, window function (ROW_NUMBER), aggregation, grouping, multi-table join
-- @status: NEEDS HUMAN VERIFICATION
WITH counts AS (
    SELECT d.district_name, c.commodity_name, COUNT(*) AS records
    FROM price_records p
    JOIN varieties v   ON v.variety_id = p.variety_id
    JOIN commodities c ON c.commodity_id = v.commodity_id
    JOIN markets m     ON m.market_id = p.market_id
    JOIN districts d   ON d.district_id = m.district_id
    GROUP BY d.district_name, c.commodity_name
), ranked AS (
    SELECT counts.*, ROW_NUMBER() OVER (PARTITION BY district_name ORDER BY records DESC, commodity_name) AS rnk
    FROM counts
)
SELECT district_name, rnk, commodity_name, records
FROM ranked
WHERE rnk <= 3
ORDER BY district_name, rnk;

-- @id: RQ08
-- @title: Month-over-month onion price change at a market
-- @question: How did the monthly average modal price of Onion at Lasalgaon market change month over month in 2025?
-- @concepts: common table expression, window function (LAG), date filtering, aggregation, comparative analysis
-- @status: NEEDS HUMAN VERIFICATION
WITH monthly AS (
    SELECT DATE_TRUNC('month', p.arrival_date)::date AS month, AVG(p.modal_price) AS avg_modal_price
    FROM price_records p
    JOIN varieties v   ON v.variety_id = p.variety_id
    JOIN commodities c ON c.commodity_id = v.commodity_id
    JOIN markets m     ON m.market_id = p.market_id
    WHERE c.commodity_name = 'Onion' AND m.market_name = 'Lasalgaon'
      AND p.arrival_date >= DATE '2025-01-01' AND p.arrival_date < DATE '2026-01-01'
    GROUP BY 1
)
SELECT month,
       ROUND(avg_modal_price, 2) AS avg_modal_price,
       ROUND(avg_modal_price - LAG(avg_modal_price) OVER (ORDER BY month), 2) AS change_from_prev_month,
       ROUND(100 * (avg_modal_price / LAG(avg_modal_price) OVER (ORDER BY month) - 1), 2) AS pct_change
FROM monthly
ORDER BY month;

-- @id: RQ09
-- @title: 7-day moving average of tomato price at a market
-- @question: Show the daily average modal price of Tomato at Pune market in October 2026 with a 7-day moving average.
-- @concepts: common table expression, window function (moving average), date filtering, aggregation
-- @status: NEEDS HUMAN VERIFICATION
WITH daily AS (
    SELECT p.arrival_date, AVG(p.modal_price) AS avg_modal_price
    FROM price_records p
    JOIN varieties v   ON v.variety_id = p.variety_id
    JOIN commodities c ON c.commodity_id = v.commodity_id
    JOIN markets m     ON m.market_id = p.market_id
    WHERE c.commodity_name = 'Tomato' AND m.market_name = 'Pune'
      AND p.arrival_date >= DATE '2026-10-01' AND p.arrival_date < DATE '2026-11-01'
    GROUP BY p.arrival_date
)
SELECT arrival_date,
       ROUND(avg_modal_price, 2) AS avg_modal_price,
       ROUND(AVG(avg_modal_price) OVER (ORDER BY arrival_date ROWS BETWEEN 6 PRECEDING AND CURRENT ROW), 2)
           AS moving_avg_7_reports
FROM daily
ORDER BY arrival_date;

-- @id: RQ10
-- @title: Nashik vs Pune onion prices by month
-- @question: Compare the monthly average modal price of Onion in Nashik and Pune districts in 2026.
-- @concepts: comparative analysis, conditional aggregation (FILTER), date filtering, grouping, multi-table join
-- @status: NEEDS HUMAN VERIFICATION
SELECT DATE_TRUNC('month', p.arrival_date)::date AS month,
       ROUND(AVG(p.modal_price) FILTER (WHERE d.district_name = 'Nashik'), 2) AS nashik_avg_modal_price,
       ROUND(AVG(p.modal_price) FILTER (WHERE d.district_name = 'Pune'), 2)   AS pune_avg_modal_price
FROM price_records p
JOIN varieties v   ON v.variety_id = p.variety_id
JOIN commodities c ON c.commodity_id = v.commodity_id
JOIN markets m     ON m.market_id = p.market_id
JOIN districts d   ON d.district_id = m.district_id
WHERE c.commodity_name = 'Onion'
  AND d.district_name IN ('Nashik', 'Pune')
  AND p.arrival_date >= DATE '2026-01-01' AND p.arrival_date < DATE '2027-01-01'
GROUP BY 1
ORDER BY 1;

-- @id: RQ11
-- @title: Markets with the widest tomato price spread
-- @question: Which 5 markets have the largest average price spread (max price minus min price) for Tomato?
-- @concepts: aggregation, grouping, sorting, derived metric, multi-table join, comparative analysis
-- @status: NEEDS HUMAN VERIFICATION
SELECT m.market_name, d.district_name,
       ROUND(AVG(p.max_price - p.min_price), 2) AS avg_price_spread,
       COUNT(*) AS records
FROM price_records p
JOIN varieties v   ON v.variety_id = p.variety_id
JOIN commodities c ON c.commodity_id = v.commodity_id
JOIN markets m     ON m.market_id = p.market_id
JOIN districts d   ON d.district_id = m.district_id
WHERE c.commodity_name = 'Tomato'
GROUP BY m.market_name, d.district_name
ORDER BY avg_price_spread DESC
LIMIT 5;

-- @id: RQ12
-- @title: Year-over-year onion price change per district
-- @question: How did the average modal price of Onion in October 2026 compare with October 2025 in each district?
-- @concepts: common table expression, comparative analysis, conditional aggregation, date filtering, multi-table join
-- @status: NEEDS HUMAN VERIFICATION
WITH oct AS (
    SELECT d.district_name,
           AVG(p.modal_price) FILTER (WHERE p.arrival_date BETWEEN DATE '2025-10-01' AND DATE '2025-10-31') AS oct_2025,
           AVG(p.modal_price) FILTER (WHERE p.arrival_date BETWEEN DATE '2026-10-01' AND DATE '2026-10-31') AS oct_2026
    FROM price_records p
    JOIN varieties v   ON v.variety_id = p.variety_id
    JOIN commodities c ON c.commodity_id = v.commodity_id
    JOIN markets m     ON m.market_id = p.market_id
    JOIN districts d   ON d.district_id = m.district_id
    WHERE c.commodity_name = 'Onion'
    GROUP BY d.district_name
)
SELECT district_name,
       ROUND(oct_2025, 2) AS avg_modal_oct_2025,
       ROUND(oct_2026, 2) AS avg_modal_oct_2026,
       ROUND(100 * (oct_2026 / NULLIF(oct_2025, 0) - 1), 2) AS pct_change
FROM oct
WHERE oct_2025 IS NOT NULL OR oct_2026 IS NOT NULL
ORDER BY district_name;
