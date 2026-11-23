# Benchmark results - mock

- Run at: 2026-11-24T03:08:52 (duration 3 s)
- Benchmark: `evaluation/benchmark.json` (30 items; reference answers NEEDS HUMAN VERIFICATION)
- Database: `agmarknet`; max attempts 3; embeddings `default`

> PIPELINE SMOKE TEST with the deterministic MockLLM, which is given the reference SQL. These numbers verify plumbing (retrieval, validation, execution, comparison), not model accuracy.

## Metrics

| Metric | Value |
|---|---|
| execution_success_rate | 100.0% |
| semantic_accuracy | 100.0% |
| first_attempt_success | 100.0% |
| retry_assisted_success | 0.0% |
| final_failure_rate | 0.0% |
| false_abstention_rate | 0.0% |
| clarification_accuracy | 100.0% |
| abstention_accuracy | 100.0% |
| overall_behavior_accuracy | 100.0% |
| executable_but_wrong (count) | 0 |
| mean_attempts_answerable | 1.0 |
| mean_latency_ms | 78.6 |

## By category

| Category | Correct / N | Accuracy |
|---|---|---|
| simple | 8 / 8 | 100.0% |
| intermediate | 8 / 8 | 100.0% |
| complex | 6 / 6 | 100.0% |
| ambiguous | 4 / 4 | 100.0% |
| unsupported | 4 / 4 | 100.0% |

## Per item

| ID | Status | Attempts | Correct | Reason |
|---|---|---|---|---|
| S01 | answered | 1 | yes | equivalent (column mapping {'markets': 'markets'}) |
| S02 | answered | 1 | yes | equivalent (column mapping {'district_name': 'district_name'}) |
| S03 | answered | 1 | yes | equivalent (column mapping {'max_modal_price': 'max_modal_price'}) |
| S04 | answered | 1 | yes | equivalent (column mapping {'first_date': 'first_date'}) |
| S05 | answered | 1 | yes | equivalent (column mapping {'records': 'records'}) |
| S06 | answered | 1 | yes | equivalent (column mapping {'modal_price': 'modal_price'}) |
| S07 | answered | 1 | yes | equivalent (column mapping {'grade': 'grade'}) |
| S08 | answered | 1 | yes | equivalent (column mapping {'lowest_min_price': 'lowest_min_price'}) |
| I01 | answered | 1 | yes | equivalent (column mapping {'state_name': 'state_name', 'avg_modal_price': 'avg_modal_price'}) |
| I02 | answered | 1 | yes | equivalent (column mapping {'commodity_name': 'commodity_name'}) |
| I03 | answered | 1 | yes | equivalent (column mapping {'market_name': 'market_name', 'avg_modal_price': 'avg_modal_price'}) |
| I04 | answered | 1 | yes | equivalent (column mapping {'district_name': 'district_name', 'commodities': 'commodities'}) |
| I05 | answered | 1 | yes | equivalent (column mapping {'grade': 'grade', 'avg_modal_price': 'avg_modal_price'}) |
| I06 | answered | 1 | yes | equivalent (column mapping {'market_name': 'market_name'}) |
| I07 | answered | 1 | yes | equivalent (column mapping {'month': 'month', 'avg_modal_price': 'avg_modal_price'}) |
| I08 | answered | 1 | yes | equivalent (column mapping {'month': 'month', 'records': 'records'}) |
| C01 | answered | 1 | yes | equivalent (column mapping {'district_name': 'district_name', 'market_name': 'market_name'}) |
| C02 | answered | 1 | yes | equivalent (column mapping {'month': 'month', 'pct_change': 'pct_change'}) |
| C03 | answered | 1 | yes | equivalent (column mapping {'commodity_name': 'commodity_name'}) |
| C04 | answered | 1 | yes | equivalent (column mapping {'market_name': 'market_name'}) |
| C05 | answered | 1 | yes | equivalent (column mapping {'state_name': 'state_name', 'grade': 'grade', 'pct_of_records': 'pct_of_records'}) |
| C06 | answered | 1 | yes | equivalent (column mapping {'commodity_name': 'commodity_name'}) |
| A01 | clarification_needed | 0 | yes | expected clarification_needed, got clarification_needed |
| A02 | clarification_needed | 0 | yes | expected clarification_needed, got clarification_needed |
| A03 | clarification_needed | 0 | yes | expected clarification_needed, got clarification_needed |
| A04 | clarification_needed | 0 | yes | expected clarification_needed, got clarification_needed |
| U01 | unsupported | 0 | yes | expected unsupported, got unsupported |
| U02 | unsupported | 0 | yes | expected unsupported, got unsupported |
| U03 | unsupported | 0 | yes | expected unsupported, got unsupported |
| U04 | unsupported | 0 | yes | expected unsupported, got unsupported |
