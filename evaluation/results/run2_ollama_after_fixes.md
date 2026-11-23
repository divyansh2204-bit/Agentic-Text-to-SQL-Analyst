# Benchmark results - ollama:qwen2.5-coder:7b

- Run at: 2026-11-24T03:16:06 (duration 386 s)
- Benchmark: `evaluation/benchmark.json` (30 items; reference answers NEEDS HUMAN VERIFICATION)
- Database: `agmarknet`; max attempts 3; embeddings `default`

## Metrics

| Metric | Value |
|---|---|
| execution_success_rate | 90.9% |
| semantic_accuracy | 81.8% |
| first_attempt_success | 81.8% |
| retry_assisted_success | 0.0% |
| final_failure_rate | 4.5% |
| false_abstention_rate | 4.5% |
| clarification_accuracy | 100.0% |
| abstention_accuracy | 100.0% |
| overall_behavior_accuracy | 86.7% |
| executable_but_wrong (count) | 2 |
| mean_attempts_answerable | 1.045 |
| mean_latency_ms | 12846.1 |

## By category

| Category | Correct / N | Accuracy |
|---|---|---|
| simple | 8 / 8 | 100.0% |
| intermediate | 7 / 8 | 87.5% |
| complex | 3 / 6 | 50.0% |
| ambiguous | 4 / 4 | 100.0% |
| unsupported | 4 / 4 | 100.0% |

## Per item

| ID | Status | Attempts | Correct | Reason |
|---|---|---|---|---|
| S01 | answered | 1 | yes | equivalent (column mapping {'markets': 'market_count'}) |
| S02 | answered | 1 | yes | equivalent (column mapping {'district_name': 'district_name'}) |
| S03 | answered | 1 | yes | equivalent (column mapping {'max_modal_price': 'highest_modal_price'}) |
| S04 | answered | 1 | yes | equivalent (column mapping {'first_date': 'earliest_arrival_date'}) |
| S05 | answered | 1 | yes | equivalent (column mapping {'records': 'records'}) |
| S06 | answered | 1 | yes | equivalent (column mapping {'modal_price': 'modal_price'}) |
| S07 | answered | 1 | yes | equivalent (column mapping {'grade': 'grade'}) |
| S08 | answered | 1 | yes | equivalent (column mapping {'lowest_min_price': 'lowest_min_price'}) |
| I01 | answered | 1 | yes | equivalent (column mapping {'state_name': 'state_name', 'avg_modal_price': 'avg_modal_price'}) |
| I02 | answered | 1 | yes | equivalent (column mapping {'commodity_name': 'commodity_name'}) |
| I03 | answered | 1 | yes | equivalent (column mapping {'market_name': 'market_name', 'avg_modal_price': 'avg_modal_price'}) |
| I04 | answered | 1 | yes | equivalent (column mapping {'district_name': 'district_name', 'commodities': 'distinct_commodities'}) |
| I05 | failed | 3 | NO | no executed result (status failed) |
| I06 | answered | 1 | yes | equivalent (column mapping {'market_name': 'market_name'}) |
| I07 | answered | 1 | yes | equivalent (column mapping {'month': 'month', 'avg_modal_price': 'avg_modal_price'}) |
| I08 | answered | 1 | yes | equivalent (column mapping {'month': 'month', 'records': 'records'}) |
| C01 | answered | 1 | NO | row count differs (pred 1 vs ref 4) |
| C02 | answered | 1 | yes | equivalent (column mapping {'month': 'month', 'pct_change': 'month_over_month_change'}) |
| C03 | answered | 1 | yes | equivalent (column mapping {'commodity_name': 'commodity_name'}) |
| C04 | answered | 1 | NO | no predicted column matches reference column 'market_name' |
| C05 | unsupported | 0 | NO | no executed result (status unsupported) |
| C06 | answered | 1 | yes | equivalent (column mapping {'commodity_name': 'commodity_name'}) |
| A01 | clarification_needed | 0 | yes | expected clarification_needed, got clarification_needed |
| A02 | clarification_needed | 0 | yes | expected clarification_needed, got clarification_needed |
| A03 | clarification_needed | 0 | yes | expected clarification_needed, got clarification_needed |
| A04 | clarification_needed | 0 | yes | expected clarification_needed, got clarification_needed |
| U01 | unsupported | 0 | yes | expected unsupported, got unsupported |
| U02 | unsupported | 0 | yes | expected unsupported, got unsupported |
| U03 | unsupported | 0 | yes | expected unsupported, got unsupported |
| U04 | unsupported | 0 | yes | expected unsupported, got unsupported |
