-- =====================================================================
-- Agmarknet Text-to-SQL Analyst - normalised schema (PostgreSQL >= 13)
-- Six tables:  states -> districts -> markets
--              commodities -> varieties
--              price_records (market_id, variety_id)
--
-- Design notes
--  * A variety name is only meaningful within its commodity ("Other" is used
--    by 100+ commodities), so varieties are keyed by (commodity_id, variety_name).
--  * price_records references variety_id; the commodity is reached through
--    varieties.commodity_id (variety_id -> commodity_id). Storing commodity_id
--    on price_records as well would be a transitive dependency.
--  * grade stays on price_records (CHECK constraint) and is part of the
--    natural key, so the six-table design is kept.
--  * Prices are Rs/quintal for crops (Rs/head for livestock), as published.
-- =====================================================================

DROP TABLE IF EXISTS price_records CASCADE;
DROP TABLE IF EXISTS varieties CASCADE;
DROP TABLE IF EXISTS commodities CASCADE;
DROP TABLE IF EXISTS markets CASCADE;
DROP TABLE IF EXISTS districts CASCADE;
DROP TABLE IF EXISTS states CASCADE;

CREATE TABLE states (
    state_id    SMALLSERIAL PRIMARY KEY,
    state_name  TEXT NOT NULL UNIQUE CHECK (btrim(state_name) <> '')
);

CREATE TABLE districts (
    district_id   SMALLSERIAL PRIMARY KEY,
    state_id      SMALLINT NOT NULL REFERENCES states (state_id) ON DELETE RESTRICT,
    district_name TEXT NOT NULL CHECK (btrim(district_name) <> ''),
    CONSTRAINT uq_districts_state_name UNIQUE (state_id, district_name)
);
CREATE INDEX ix_districts_state_id ON districts (state_id);

CREATE TABLE markets (
    market_id   SERIAL PRIMARY KEY,
    district_id SMALLINT NOT NULL REFERENCES districts (district_id) ON DELETE RESTRICT,
    market_name TEXT NOT NULL CHECK (btrim(market_name) <> ''),
    CONSTRAINT uq_markets_district_name UNIQUE (district_id, market_name)
);
CREATE INDEX ix_markets_district_id ON markets (district_id);

CREATE TABLE commodities (
    commodity_id   SERIAL PRIMARY KEY,
    commodity_code INTEGER NOT NULL UNIQUE,          -- Agmarknet Commodity_Code
    commodity_name TEXT NOT NULL UNIQUE CHECK (btrim(commodity_name) <> '')
);

CREATE TABLE varieties (
    variety_id   SERIAL PRIMARY KEY,
    commodity_id INTEGER NOT NULL REFERENCES commodities (commodity_id) ON DELETE RESTRICT,
    variety_name TEXT NOT NULL CHECK (btrim(variety_name) <> ''),
    CONSTRAINT uq_varieties_commodity_name UNIQUE (commodity_id, variety_name)
);
CREATE INDEX ix_varieties_commodity_id ON varieties (commodity_id);

CREATE TABLE price_records (
    price_record_id BIGSERIAL PRIMARY KEY,
    arrival_date    DATE NOT NULL,
    market_id       INTEGER NOT NULL REFERENCES markets (market_id) ON DELETE RESTRICT,
    variety_id      INTEGER NOT NULL REFERENCES varieties (variety_id) ON DELETE RESTRICT,
    grade           TEXT NOT NULL CONSTRAINT ck_price_records_grade CHECK (grade IN (
                        'FAQ', 'Non-FAQ', 'Local', 'Small', 'Medium', 'Large',
                        'Ref grade-1', 'Ref grade-2')),
    min_price       NUMERIC(12, 2) NOT NULL CHECK (min_price > 0),
    max_price       NUMERIC(12, 2) NOT NULL CHECK (max_price > 0),
    modal_price     NUMERIC(12, 2) NOT NULL CHECK (modal_price > 0),
    CONSTRAINT ck_price_records_order CHECK (min_price <= modal_price AND modal_price <= max_price),
    CONSTRAINT uq_price_records_obs UNIQUE (arrival_date, market_id, variety_id, grade)
);
-- uq_price_records_obs already indexes (arrival_date, ...) for date-range scans.
CREATE INDEX ix_price_records_variety_date ON price_records (variety_id, arrival_date);
CREATE INDEX ix_price_records_market_date  ON price_records (market_id, arrival_date);

COMMENT ON TABLE states        IS 'Indian states covered by the dataset.';
COMMENT ON TABLE districts     IS 'Districts; each belongs to one state.';
COMMENT ON TABLE markets       IS 'Agricultural markets (APMC yards / private markets) after canonicalising renamed names.';
COMMENT ON TABLE commodities   IS 'Commodities identified by Agmarknet Commodity_Code with one canonical name.';
COMMENT ON TABLE varieties     IS 'Varieties of a commodity; variety_name is unique only within a commodity.';
COMMENT ON TABLE price_records IS 'Daily wholesale price observation for one market, variety and grade.';
COMMENT ON COLUMN price_records.modal_price IS 'Most common traded price (Rs/quintal for crops). Default "price" measure.';
