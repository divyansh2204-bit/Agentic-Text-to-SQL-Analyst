# Entity-Relationship Diagram

Rendered by GitHub from Mermaid. Source of truth: [`sql/schema.sql`](../sql/schema.sql).

```mermaid
erDiagram
    states ||--o{ districts : "has"
    districts ||--o{ markets : "has"
    commodities ||--o{ varieties : "has"
    markets ||--o{ price_records : "reports"
    varieties ||--o{ price_records : "priced in"

    states {
        smallint state_id PK
        text state_name UK
    }
    districts {
        smallint district_id PK
        smallint state_id FK
        text district_name "UK (state_id, district_name)"
    }
    markets {
        int market_id PK
        smallint district_id FK
        text market_name "UK (district_id, market_name)"
    }
    commodities {
        int commodity_id PK
        int commodity_code UK "Agmarknet Commodity_Code"
        text commodity_name UK
    }
    varieties {
        int variety_id PK
        int commodity_id FK
        text variety_name "UK (commodity_id, variety_name)"
    }
    price_records {
        bigint price_record_id PK
        date arrival_date "UK part"
        int market_id FK "UK part"
        int variety_id FK "UK part"
        text grade "CHECK in 8 grades; UK part"
        numeric min_price "CHECK > 0"
        numeric max_price "CHECK > 0"
        numeric modal_price "CHECK min <= modal <= max"
    }
```

## Join paths

```
price_records.market_id  -> markets.market_id  -> markets.district_id -> districts.district_id -> districts.state_id -> states.state_id
price_records.variety_id -> varieties.variety_id -> varieties.commodity_id -> commodities.commodity_id
```

## Functional dependencies (verified on cleaned data, see `data/quality/DATA_QUALITY_REPORT.md` section 9)

| Dependency | Holds? | Consequence |
|---|---|---|
| commodity_code -> commodity_name | yes, after canonicalisation | `commodities.commodity_code` UNIQUE |
| commodity_name -> commodity_code | yes | `commodities.commodity_name` UNIQUE |
| district -> state | yes | `districts.state_id` FK |
| (district, market) -> state | yes | markets keyed within district |
| variety_name -> commodity | **no** (11 names shared, e.g. `Other` across 111 commodities) | varieties keyed by (commodity_id, variety_name) |
| variety_id -> commodity_id | yes, by construction | `price_records` stores `variety_id` only |
| (date, market, variety, grade) -> prices | enforced after de-duplication | `uq_price_records_obs` |
