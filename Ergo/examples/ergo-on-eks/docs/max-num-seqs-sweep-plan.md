# How to sweep `--max-num-seqs` yourself

`--max-num-seqs` is how many requests vLLM works on at the same time. More requests wait in a queue. The chart sets it to **32**. It is
not tuned for your load. This page shows how to find a value for your use. Results from one sweep are in
[`sample-reports/max-num-seqs-sweep-report.html`](../sample-reports/max-num-seqs-sweep-report.html); your results will differ with your node,
image and prompts.

## 1. Values to try

Try 16, 32, 64 and 128. Add 256 only if 128 is still more than 5% faster in total than 64.

## 2. Hold everything else fixed

Use the same node, the same image, the same flags and the same client for every value. Only `vllm.maxNumSeqs` changes.

## 3. Change the value

The pod restarts, so requests fail until it is Ready. Time each restart.

```bash
helm upgrade --install ergo-gpu serving/chart -f serving/chart/values-ergo-vllm.yaml -n ergo-demo \
  --set weights.s3.uri=s3://<your-weights-bucket>/ergo-mxfp4/ \
  --set weights.s3.serviceAccountName=ergo-vllm \
  --set vllm.maxNumSeqs=64 --wait --timeout 30m
# confirm the value took effect (the vLLM log does not print it):
kubectl -n ergo-demo get deploy ergo-gpu-llm -o jsonpath='{.spec.template.spec.containers[0].args}' | tr ',' '\n' | grep max-num-seqs
```

## 4. Measure each value

Run the concurrency sweep with enough requests per level. Use at least 4 requests per stream, so 128 streams send 512 requests.

```bash
RELEASE=ergo-gpu scripts/run-scenarios.sh --model ergo --stand-in 0 --yes --run S6 --node-hourly-usd <your node $/h> \
  --server-ctx 131072 --concurrency 1,2,4,8,16,32,64,128 --sweep-max-tokens 2048 --min-requests 16 \
  --requests-per-stream 4 --target-label "mns=N"
```

Optionally run the tool-call test with `bench/toolcall_fanout.py` and, for the two best values, the coding-agent test from
[chapter 7](../cookbook/07-test-it.md). The coding-agent test is slow and costly. One run gives a rough number; a difference of 1 or 2 bugs is noise.

Write down, per value:

| What | Where |
|---|---|
| Total output tokens per second, per number of streams | concurrency sweep report |
| First-token time, median and p95 | concurrency sweep report |
| Failed requests | concurrency sweep report |
| Cost per 1M output tokens | concurrency sweep report, with `--node-hourly-usd` |
| Bugs fixed first try (optional) | coding-agent report |
| Restart time | stopwatch from `helm upgrade` to Ready |

## 5. Pick a value

1. Find the best total output tokens per second over all values at the number of streams you expect.
2. Keep the values within 5% of that best.
3. Drop any whose first-token p95 is more than 20% worse than at 32.
4. Pick the lowest value left. A lower value leaves more KV cache for long conversations and bounds the slowest request.
5. Use the coding-agent test only to veto: do not pick a value that fixes 3 or more fewer bugs first try than another.

If the best value changes with load, apply the rule at each load and choose by how many streams you expect.
