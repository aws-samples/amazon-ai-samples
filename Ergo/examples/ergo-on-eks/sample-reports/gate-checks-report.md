# Ergo test run: Ergo on p6-b200.48xlarge (vLLM)

Profile `ergo`, repeats 3, max_tokens 4096, concurrency 1. All numbers source: real.

| # | Scenario | Status | Failed or note |
|---|---|---|---|
| 1 | Pod boots and loads weights | pass |  |
| 2 | Chat completion plus streaming smoke | pass |  |
| 3 | Reasoning parser output | pass |  |
| 4 | Single tool call | pass |  |
| 5 | Streaming tool call and two-turn loop | pass |  |

Wait for ready: 0.3 s (health at 0.1 s). Cold start from t0: n/a s. Models: ['ergo']

## Streaming latency (scenario 2 stream requests)

| Metric | n | p50 | p90 | p99 | mean |
|---|---|---|---|---|---|
| TTFT s | 3 | 0.211 | 0.214 | 0.214 | 0.211 |
| ITL s | 984 | 0.015 | 0.015 | 0.023 | 0.015 |
| e2e s | 3 | 4.001 | 7.579 | 8.384 | 5.251 |
| decode tokens/s | 3 | 65.482 | 65.496 | 65.499 | 65.485 |

Aggregate tokens/s over the sequential requests: 63.0. With n below 100, p99 is close to the max.
Cost per 1M tokens: 500.87 USD at the given node price, one stream at a time.

## Accuracy checks

| Check | passed / n | rate |
|---|---|---|
| reasoning_separated | 6 / 6 | 1.00 |
| stream_matches_non_stream | 9 / 9 | 1.00 |
| tool_call_json_valid | 18 / 18 | 1.00 |
| tool_call_schema_valid | 18 / 18 | 1.00 |
| tool_finish_reason_ok | 18 / 18 | 1.00 |
| tool_name_correct | 18 / 18 | 1.00 |
| two_turn_completed | 9 / 9 | 1.00 |

## /metrics pre-flight

- contract: vllm:time_to_first_token_seconds yes, vllm:time_per_output_token_seconds **missing**, vllm:e2e_request_latency_seconds yes, vllm:prompt_tokens yes, vllm:generation_tokens yes, vllm:num_requests_running yes, vllm:num_requests_waiting yes
- vllm_docs_latest: vllm:inter_token_latency_seconds yes, vllm:request_time_per_output_token_seconds yes, vllm:request_prefill_time_seconds yes, vllm:request_decode_time_seconds yes, vllm:request_queue_time_seconds yes, vllm:kv_cache_usage_perc yes, vllm:prefix_cache_hits yes, vllm:prefix_cache_queries yes, vllm:request_success yes, vllm:num_preemptions yes
- 41 vllm metric families seen (full list in the JSON).
