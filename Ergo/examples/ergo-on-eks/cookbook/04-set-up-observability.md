# 4. Set up observability

[Home](../README.md) · previous: [3. Create the EKS cluster](03-create-the-eks-cluster.md) · next: [5. Reserve GPU capacity](05-reserve-gpu-capacity.md)

One Grafana dashboard that answers the questions that decide whether self-hosting pays off: how many tokens per second, how long a
request waits, whether the GPUs are busy, and what a million tokens costs. Behind it: Prometheus, the NVIDIA GPU metrics exporter,
Kubecost, and a trace collector with Jaeger.

## Time and cost

- About 15 minutes.
- One m7i.xlarge, about $0.20 an hour, on its own node group so it never competes with the GPU pod.

## Step 1: Install

Run the installer:

```bash
scripts/observability.sh up --account $A
```

The script does four things for you. You do not run these yourself:

- creates one tainted node for these pods (`infra/eksctl-observability.yaml`);
- applies Jaeger, the OpenTelemetry collector and the NVIDIA DCGM exporter (`observability/*.yaml`);
- installs Kubecost with its Prometheus (`observability/kubecost-values.yaml`);
- installs Grafana with the "Ergo on EKS" dashboard (`observability/grafana-values.yaml`).

It is safe to run again.

## Step 2: Tell it your GPU price

Kubecost and the dashboard do not know what you paid for a Capacity Block. Divide the block's price by its hours
(the [Capacity Blocks pricing page](https://aws.amazon.com/ec2/capacityblocks/pricing/) lists the hourly rate per Region), then set it in two places:

| Where | What to change |
|---|---|
| Grafana dashboard | the box **GPU node $ per hour** at the top left. It ships with an example value, 113.67. Replace it with yours. |
| `observability/kubecost-values.yaml` | the `GPU:` and `spotGPU:` rates. For a p6-b200.48xlarge use `(your hourly price − 15.05) ÷ 8`; for example `(113.67 − 15.05) ÷ 8 = 12.33`. Then run `scripts/observability.sh up` again. |

The 15.05 is what the file already charges for the node's 192 vCPUs and 2,048 GiB of memory; the rest of the price is spread over the
8 GPUs.

## Step 3: Open the dashboards

Open the dashboards:

```bash
scripts/observability.sh open --account $A
```

It forwards three ports to `127.0.0.1` and prints the addresses. Stop it with Ctrl-C.

| Tool | Address | Login |
|---|---|---|
| Grafana | http://127.0.0.1:3000/d/ergo-on-eks | user `admin`; password: `kubectl -n observability get secret grafana -o jsonpath='{.data.admin-password}' \| base64 -d` |
| Kubecost | http://127.0.0.1:9090 | none; allow about 15 minutes after install for first data |
| Jaeger | http://127.0.0.1:16686 | none |

## Validation

Check the status:

```bash
scripts/observability.sh status --account $A
```

**Example output** while Ergo is serving (columns trimmed):

> `NAME                                          READY   STATUS    RESTARTS   AGE`<br>
> `dcgm-exporter-jxbfb                           1/1     Running   0          11h`<br>
> `grafana-9747cbd6f-mxht7                       1/1     Running   0          11h`<br>
> `jaeger-d7dd95d47-cbvb4                        1/1     Running   0          11h`<br>
> `kubecost-cost-analyzer-98849b7cb-jmnwr        4/4     Running   0          10h`<br>
> `kubecost-prometheus-server-5775b685b8-kfgkq   1/1     Running   0          10h`<br>
> `otel-collector-66db5447d-x7xx2                1/1     Running   0          11h`<br>
> `== collector: vLLM and GPU series it exposes to Prometheus`<br>
> `vllm series: 443`<br>
> `DCGM series: 200`

Every pod is `Running`, and both series counts are above 0. The Kubecost pod can restart a few times in its first minutes; that is
normal as long as it settles at `4/4 Running`. Before Ergo is up the two counts are 0, and the `dcgm-exporter` pod only
exists once there is a GPU node; both are expected.

## What the dashboard shows

The Grafana dashboard during a coding-agent run:

![Grafana dashboard: the token and latency rows during the coding-agent run](images/grafana-dashboard.png)

| Row | Panels | The question it answers |
|---|---|---|
| Tokens | output and input tokens per second, totals, share of input served from the prefix cache, requests finished | How much work is the node doing? Is the cache working? |
| Latency | time to first token, whole request, where the time goes (queue, reading the prompt, writing the answer), gap between tokens, requests running and waiting, KV cache in use | Why is a request slow? |
| Cost | GPU node price, spend in the time range, cost per 1M output tokens now and over the range, cost per finished request | What does the work cost at this load? |
| GPUs | utilisation, memory, power draw, hottest GPU | Are the GPUs busy and healthy? |

"Cost per 1M output tokens, at the current speed" reads infinity when Ergo is idle. That is correct: the GPU is paid for and
producing nothing.

## How it works

```text
vLLM /metrics ──┐
GPU exporter ───┼─► OpenTelemetry collector ──► Prometheus ──► Grafana
vLLM traces ────┘            └────────────────► Jaeger
Kubecost ─────────────────────────────────────► cost by namespace, pod and node
```

| Source | What it gives | Notes |
|---|---|---|
| vLLM `/metrics` | time to first token, gap between tokens, queue, prefill and decode time, token counts, cache hits | The collector adds `service`, `release` and `namespace` labels to every vLLM series. |
| NVIDIA DCGM exporter | utilisation, memory, power and temperature per GPU | needs a GPU node |
| Kubecost | node cost split by namespace and pod | its totals cover only the hours since it was installed |
| vLLM traces | one trace per request (span `llm_request`) with time in queue, time to first token, prefill and decode time, and token counts | on by default in the values file. In Jaeger choose the service `ergo-vllm` |

Traces in Jaeger during a coding-agent run: one dot and one row per request to Ergo.

![Jaeger search page showing 20 traces for service ergo-vllm, each an llm_request span](images/jaeger-traces.png)

**Access.** Every Service is internal (ClusterIP) and there is no ingress. Kubecost and Jaeger have no login of their own, so reach
them only through the port-forward above.

**Storage.** The data lives inside the pods. It is lost when a pod restarts and when you run `down`. Before clean-up, save what you
want to keep. Replace `<block-start>` with the start time of your Capacity Block, for example `2026-12-12T11:30:00+00:00`, then run:

```bash
kubectl -n observability port-forward --address 127.0.0.1 svc/kubecost-prometheus-server 19090:80 &
python3 scripts/capture_metrics.py --raw ergo-run-data --start <block-start>
```

**For production.** Swap the two in-cluster backends for Amazon Managed Service for Prometheus and AWS X-Ray, and view them in Amazon
Managed Grafana. The collector stays the same; it needs write access through EKS Pod Identity. That variant is not part of this sample.

## Useful queries

```promql
histogram_quantile(0.95, sum by (le) (rate(vllm:time_to_first_token_seconds_bucket[5m])))        # p95 time to first token
sum(rate(vllm:generation_tokens_total[5m]))                                                      # output tokens per second
sum(rate(vllm:prefix_cache_hits_total[5m])) / sum(rate(vllm:prefix_cache_queries_total[5m]))     # prefix cache hit rate
avg(DCGM_FI_DEV_GPU_UTIL_RATIO)                                                                  # are the GPUs busy
```

## Troubleshooting

| What you see | Likely cause | Fix |
|---|---|---|
| Grafana opens but the panels are empty | Ergo is not running yet, or the time range is before the install | finish chapter 6; set the range to "Last 1 hour" |
| GPU panels are empty while Ergo is serving | the GPU exporter pod is not on the GPU node | `kubectl -n observability get pods -o wide`; run `up` again |
| The `dcgm-exporter` pod does not reach `Running`, or the GPU panels stay empty although the pod is on the GPU node | the exporter runs without the `SYS_ADMIN` capability, which some driver and runtime versions may still expect | `kubectl -n observability logs ds/dcgm-exporter`; then test with NVIDIA's default by following the note at the top of `observability/dcgm-exporter.yaml` and `kubectl apply -f observability/dcgm-exporter.yaml` |
| Kubecost shows a few dollars for the whole day | it only counts the hours since it was installed | use the Grafana cost row, which is price times time |
| A port-forward stops answering | port-forwards drop after a while | run `open` again |
