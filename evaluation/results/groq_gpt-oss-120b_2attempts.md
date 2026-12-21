# Benchmark results - groq:openai/gpt-oss-120b

- Run at: 2026-12-21T22:28:24+00:00 (duration 1103 s)
- Benchmark: `evaluation/benchmark.json` (30 items; reference answers NEEDS HUMAN VERIFICATION)
- Database: `Neon copy of agmarknet (read-only role)`; max attempts 2; embeddings `default`

> Live-demo settings: Groq free plan, 2 SQL attempts, Neon. Latency includes network and pacing waits for the free-plan rate limits (see usage.pacing_wait_s). Reference answers are AI-assisted, executed but not independently verified.

## Metrics

| Metric | Value |
|---|---|
| execution_success_rate | 90.9% |
| semantic_accuracy | 90.9% |
| first_attempt_success | 90.9% |
| retry_assisted_success | 0.0% |
| final_failure_rate | 0.0% |
| false_abstention_rate | 9.1% |
| clarification_accuracy | 100.0% |
| abstention_accuracy | 100.0% |
| overall_behavior_accuracy | 93.3% |
| executable_but_wrong (count) | 0 |
| mean_attempts_answerable | 0.909 |
| mean_latency_ms | 3188.9 |

## By category

| Category | Correct / N | Accuracy |
|---|---|---|
| simple | 8 / 8 | 100.0% |
| intermediate | 7 / 8 | 87.5% |
| complex | 5 / 6 | 83.3% |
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
| I01 | unsupported | 0 | NO | no executed result (status unsupported) |
| I02 | answered | 1 | yes | equivalent (column mapping {'commodity_name': 'commodity_name'}) |
| I03 | answered | 1 | yes | equivalent (column mapping {'market_name': 'market_name', 'avg_modal_price': 'avg_modal_price'}) |
| I04 | answered | 1 | yes | equivalent (column mapping {'district_name': 'district_name', 'commodities': 'commodity_count'}) |
| I05 | answered | 1 | yes | equivalent (column mapping {'grade': 'grade', 'avg_modal_price': 'avg_modal_price'}) |
| I06 | answered | 1 | yes | equivalent (column mapping {'market_name': 'market_name'}) |
| I07 | answered | 1 | yes | equivalent (column mapping {'month': 'month', 'avg_modal_price': 'avg_modal_price'}) |
| I08 | answered | 1 | yes | equivalent (column mapping {'month': 'month', 'records': 'records'}) |
| C01 | answered | 1 | yes | equivalent (column mapping {'district_name': 'district_name', 'market_name': 'top_market'}) |
| C02 | answered | 1 | yes | equivalent (column mapping {'month': 'month', 'pct_change': 'mom_pct_change'}) |
| C03 | answered | 1 | yes | equivalent (column mapping {'commodity_name': 'commodity_name'}) |
| C04 | answered | 1 | yes | equivalent (column mapping {'market_name': 'market_name'}) |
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

## Usage

| | Value |
|---|---|
| LLM calls | 69 |
| Prompt tokens | 68,936 |
| Completion tokens | 8,626 |
| Total tokens | 77,562 |
| Pacing wait (s) | 15.3 |
