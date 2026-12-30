# 6. Serve Ergo with vLLM

[Home](../README.md) · previous: [5. Reserve GPU capacity](05-reserve-gpu-capacity.md) · next: [7. Test it](07-test-it.md)

Ergo loaded on 8 GPUs and answering requests through an OpenAI-compatible API, at an address that exists only inside your cluster.

## Time and cost

- About 25 minutes after the block starts, with nothing for you to do: 5 to 10 minutes for the node to join, about 17 minutes to copy
  the weights, and 2 minutes 17 seconds for vLLM to load them and become Ready.
- No cost beyond the block you already paid for.

## Step 1: Watch the unattended start

If you armed the start in chapter 5, there is nothing to start. Watch it happen:

```bash
export KUBECONFIG=$PWD/.kubeconfig
scripts/gpu-day.sh --account $A --only wait      # waits for Ready; warns if vLLM is not Ready 60 minutes after the node joined
```

> If vLLM is not Ready 60 minutes after the node joined, the start has failed, usually in a crash loop. The Capacity Block is
> prepaid, so every hour lost is an hour you paid for. Do not wait longer: go to Troubleshooting.

Or follow each stage yourself:

```bash
kubectl get nodes -l workload=accelerator -o wide                           # the GPU node, Ready
kubectl -n ergo-demo get pods -l app=ergo-gpu-llm                           # Init:0/1, then Running 0/1, then Running 1/1
kubectl -n ergo-demo logs -f deploy/ergo-gpu-llm -c fetch-weights           # the weight copy
kubectl -n ergo-demo logs -f deploy/ergo-gpu-llm -c server                  # vLLM loading the model
```

Then check the whole chain in one view:

```bash
scripts/gpu-nodegroup.sh status --account $A
kubectl get node -l workload=accelerator -o jsonpath='{.items[0].status.allocatable.nvidia\.com/gpu}'
```

**Example output** (lines shortened; your reservation, Availability Zone, dates and names will differ):

> `$ scripts/gpu-nodegroup.sh status --account $A`<br>
> `== reservation`<br>
> `<cr-id>   p6-b200.48xlarge   us-east-2b   active   2026-12-12T11:30:00+00:00   2026-12-13T11:30:00+00:00`<br>
> `== node group`<br>
> `ergo-on-eks   gpu   ACTIVE   ...   MIN 0   MAX 1   DESIRED 1   p6-b200.48xlarge   AL2023_x86_64_NVIDIA`<br>
> `== scheduled actions`<br>
> `EKS Node Group Capacity Scaledown Before Reservation End   2026-12-13T10:50:00+00:00   0`<br>
> `== nodes`<br>
> `ip-10-0-1-10.<region>.compute.internal   Ready   <none>   18h   v1.35.11-eks-8ea3626`<br>
> `== nvidia plugin tolerations (must include accelerator)`<br>
> `nvidia.com/gpu accelerator`<br>
> `== vLLM`<br>
> `ergo-gpu-llm-67b5598c74-w56cf   1/1   Running   0   12h`<br>
> <br>
> `$ kubectl get node -l workload=accelerator -o jsonpath='{.items[0].status.allocatable.nvidia\.com/gpu}'`<br>
> `8`

What matters: the reservation is `active`, the node is `Ready`, the plugin line includes `accelerator`, the node offers `8` GPUs, and
the pod reaches `1/1 Running` with `0` restarts. The weight copy ends with a line like
`Completed 398.0 GiB/398.0 GiB (571.1 MiB/s) with 1 file(s) remaining` in the `fetch-weights` log.

## Step 2: Start it yourself (only if you did not arm the start)

Once the block is active:

```bash
scripts/gpu-nodegroup.sh scale 1 --account $A      # start the node, wait until it is Ready
scripts/gpu-nodegroup.sh serve   --account $A      # install vLLM and wait until it is Ready
```

## Validation

Send one request through a port-forward on your machine:

```bash
kubectl -n ergo-demo port-forward --address 127.0.0.1 svc/ergo-gpu-llm 8000:80 &
curl -s http://127.0.0.1:8000/v1/chat/completions -H 'Content-Type: application/json' \
  -d '{"model":"ergo","max_tokens":1024,"messages":[{"role":"user","content":"What is 17 times 23? Answer in one sentence."}]}' | jq .
```

The reply contains an answer such as "17 times 23 is 391." within a few seconds, with Ergo's thinking in a separate field.

The same check through the script:

```bash
scripts/gpu-day.sh --account $A --only wait,smoke
```

**Example output**:

> `$ scripts/gpu-day.sh --account $A --only wait,smoke`<br>
> `[gpu-day 01:14Z] vLLM is Ready`<br>
> `[gpu-day 01:14Z] smoke: one chat completion`<br>
> `answer: 17 times 23 is 391.`<br>
> `thinking: 250 characters, returned separately`<br>
> `tokens: 63 in, 108 out; 2.5 s`

A healthy start-up log has these lines, in this order:

| Log line | Meaning |
|---|---|
| workers named `Worker_TP0_EP0` to `Worker_TP7_EP7` | one worker per GPU, with tensor parallel and expert parallel both on |
| `Graph capturing finished in 30 secs` | the first full pass through the model succeeded. This is the step that fails when a flag is wrong. |
| `GPU KV cache size: 5,573,046 tokens` | room for about 42 conversations at the full 131,072-token context |
| `Application startup complete.` | the API is open; Kubernetes marks the pod Ready |

The same lines as they appear in the log (one worker shown; all eight print the same):

> `(Worker_TP0_EP0 pid=1600) INFO 12-12 17:03:07 [default_loader.py:578] Loading weights took 15.12 seconds`<br>
> `(Worker_TP0_EP0 pid=1600) INFO 12-12 17:03:08 [model_runner.py:464] Model loading took 73.61 GiB memory and 16.841906 seconds`<br>
> `(Worker_TP0_EP0 pid=1600) INFO 12-12 17:03:32 [gpu_worker.py:838] Available KV cache memory: 80.74 GiB`<br>
> `(Worker_TP0_EP0 pid=1600) INFO 12-12 17:04:12 [model_runner.py:1244] Graph capturing finished in 30 secs, took 3.77 GiB`

If the log stops before "Graph capturing finished" and the pod restarts, go to "Troubleshooting" below.

## What vLLM does

[vLLM](https://github.com/vllm-project/vllm) is an open-source inference server. It turns model files and GPUs into an
OpenAI-compatible HTTP API.

| Job | How |
|---|---|
| Spreads the model over 8 GPUs | tensor parallel cuts the attention layers into 8 slices; expert parallel gives each GPU 32 whole experts. The GPUs exchange partial results through 64 GiB of shared memory |
| Shares GPU memory between conversations | a paged KV cache stores each conversation's state in small pages |
| Runs many requests together | continuous batching adds and removes requests from the running batch at every step |
| Avoids repeated work | prefix caching keeps the part of a conversation it has already processed and computes only the new part |
| Speaks the OpenAI API | `/v1/chat/completions`, `/v1/responses`, `/v1/models`, plus `/metrics` and `/health`, on port 8080 |
| Understands Ergo's output | the `ergo` tool-call parser returns structured function calls; the `ergo` reasoning parser returns the thinking in its own field |

**Why a pinned nightly image.** Ergo support (the model class and both parsers) is in vLLM's main branch
([#71117](https://github.com/vllm-project/vllm/pull/71117)) and not yet in a tagged release. Nightly images change every day, so the
values file pins one build that is known to contain it.

## The pod, in short

For reference only. The Helm chart creates this; there is nothing to apply.

```yaml
initContainers:
- name: fetch-weights
  image: public.ecr.aws/aws-cli/aws-cli:2.22.35
  command: [aws, s3, sync, s3://<bucket>/ergo-mxfp4/, /models]     # runs first, as service account ergo-vllm
containers:
- name: server
  image: <your registry>/vllm/vllm-openai:nightly-899943466f2d...
  command: [vllm]
  args: [serve, /models, ...flags below...]
  resources: {requests: {cpu: 96, memory: 800Gi}, limits: {nvidia.com/gpu: 8}}
  startupProbe:   {httpGet: {path: /health, port: 8080}, periodSeconds: 10, failureThreshold: 180}   # up to 30 min to load
  livenessProbe:  {httpGet: {path: /health, port: 8080}, periodSeconds: 30, failureThreshold: 6}     # restart if silent for 3 min
  readinessProbe: {httpGet: {path: /health, port: 8080}}           # no traffic until the model is loaded
volumes:
- {name: models, hostPath: {path: /var/lib/ergo-weights}}           # on the node's 1,500 GB disk
- {name: dshm,   emptyDir: {medium: Memory, sizeLimit: 64Gi}}       # shared memory between the 8 GPU workers
```

Two image pulls: the AWS CLI image for the copy, and the pinned vLLM nightly. The Service `ergo-gpu-llm` is a ClusterIP on port 80
that forwards to the pod's port 8080.

## The flags, and why each is there

All of them are in [`serving/chart/values-ergo-vllm.yaml`](../serving/chart/values-ergo-vllm.yaml).

| Flag | What it does | Why |
|---|---|---|
| `--tensor-parallel-size=8` | makes the 8 GPUs work as one | the model does not fit on fewer |
| `--enable-expert-parallel` | gives each GPU 32 of Ergo's 256 experts whole, instead of a slice of every expert | **required.** Without it vLLM crashes at start-up; the pull request that added Ergo to vLLM lists it as required with more than one GPU |
| `--moe-backend=marlin` | picks the routine that runs the 4-bit experts | optional. Every result in this cookbook was measured with it, and it starts fastest. See "A faster option" below |
| `--max-model-len=131072` | the context length served | Ergo supports up to 1,048,576; a larger value leaves less room for parallel conversations |
| `--max-num-seqs=32` (chart value `vllm.maxNumSeqs`) | the most requests vLLM works on at the same time; more wait in a queue | a starting value for about 12 parallel coding agents. Swept at 16 to 256; see the note below |
| `--gpu-memory-utilization=0.92` | how much of each GPU vLLM may use | leaves headroom on each card |
| `--enable-prefix-caching` | reuses the part of a conversation it has already processed | agents resend the whole conversation on every step; about 96% of input tokens came from this cache in the [100-bug coding-agent report](../sample-reports/coding-agent-100-bugs-report.html) |
| `--enable-auto-tool-choice`, `--tool-call-parser=ergo` | turn Ergo's tool-call text into OpenAI-style function calls | needed by any client that uses tools |
| `--reasoning-parser=ergo` | returns Ergo's thinking in its own field, separate from the answer | so clients do not show or parse the thinking as the answer |
| `--disable-custom-all-reduce` and two `VLLM_ALLREDUCE_*` settings | use the plain method for combining results across GPUs | a conservative choice. Every start behind this cookbook used them; they may not be needed |
| `--otlp-traces-endpoint=...` and three `OTEL_*` settings | send one trace per request to the collector from chapter 4 | harmless if chapter 4 was skipped: vLLM starts normally and drops the traces |

> **These settings are a working baseline, not a tuned configuration.** Apart from the comparison in "A faster option" below,
> alternatives were not compared for speed or cost, except `--max-num-seqs` (below). Two limits are left at vLLM's own defaults:
> **16,384 tokens per batch step** (from the start-up log), and room for about 5.5 million tokens of
> conversations in the KV cache at `--gpu-memory-utilization=0.92`.
>
> **`--max-num-seqs`.** The chart sets it to 32; vLLM's own default is higher (the log does not print it). In the sweep, one run each of 16, 32, 64, 128 and 256 was measured on the same node (p6-b200.48xlarge, the
> only node type that ran; p5en.48xlarge was not tried), with 0 failed requests. Total output tokens per second:
>
> | Streams at once | 16 | 32 | 64 | 128 | 256 |
> |---|---|---|---|---|---|
> | 32 | 582 | 883 | 889 | 779 | 890 |
> | 64 | 621 | 992 | 1,377 | 1,460 | 1,341 |
> | 128 | 635 | 1,004 | 1,563 | 2,053 | 2,008 |
>
> At 32 streams, 32, 64 and 256 are within 5% of each other, so 32 is enough for about 12 coding agents. At 64 or 128 streams, 128 gave
> about 1.5 times the tokens per second of 32 at 64 streams (1,460 against 992) and 2 times at 128 streams (2,053 against 1,004), with a lower p95 time to first token (17 s against 19 s at 64 streams; 23 s against 35 s at
> 128). 256 was not better than 128. The coding-agent score (first try 17, 17 and 18 of 24 at 32, 64 and 128) differs by 1 bug, which is within run-to-run
> noise. No single value wins at every load, so choose by how many streams you expect. One run per value. Full tables, cost per million tokens and the pick:
> [`sample-reports/max-num-seqs-sweep-report.html`](../sample-reports/max-num-seqs-sweep-report.html) and a how-to for running the sweep yourself in
> [`docs/max-num-seqs-sweep-plan.md`](../docs/max-num-seqs-sweep-plan.md). To change it: `--set vllm.maxNumSeqs=128`.

> [!IMPORTANT]
> Do not remove `--enable-expert-parallel`. Without it vLLM crashes at every start with
> `CUDA error: an illegal memory access was encountered`. With it, vLLM starts with either expert routine.

### A faster option: leave out `--moe-backend=marlin`

Without that line vLLM picks its own routine for the experts (FlashInfer TRTLLM-Gen on B200). Run note from the same
node, with expert parallel on (one run; no report is included for the right-hand column, so treat it as a lead to test yourself):

| | With `--moe-backend=marlin` (the default here) | Without it |
|---|---|---|
| vLLM start to Ready | 2 min 17 s | 6 min 18 s: it tunes itself for the GPU first |
| Output tokens per second at 1 / 4 / 16 / 32 requests | 60 / 163 / 411 / 723 | 77 / 218 / 534 / 932, about 30% more |
| Coding agent, first 24 bugs, first attempt | 19, 18 and 17 in three runs | 18 in one run |
| Tool-call test at 32 tasks | 7.0 calls per second | 10.2 calls per second |

If throughput matters more to you than a quick start, delete the `--moe-backend=marlin` line and run
`scripts/gpu-nodegroup.sh serve --account $A`. Expect the log to sit on "Running FlashInfer autotune" for about four and a half minutes
with messages such as "No available shared memory broadcast block found in 60 seconds"; that is the tuning, not a hang. If it has not
become Ready after 15 minutes, put the line back.

## How it works

**What an expert is.** In an ordinary model every token passes through one large block of numbers in each layer. Ergo is a
mixture-of-experts model: in each of its 64 layers that block is 256 smaller blocks, and a small router sends each token to 8 of them.
The model is very large, but only a small part of it works on each token.

**How the model sits on 8 GPUs.**

| Part of each layer | How it is divided |
|---|---|
| Attention | cut into 8 slices, one per GPU (tensor parallel) |
| The 256 experts | shared out whole: experts 0 to 31 on GPU 0, 32 to 63 on GPU 1, and so on (expert parallel) |
| What is left on each GPU, about 80 GiB | the KV cache: the working memory of live conversations |

**Start-up, measured.**

| Step | Time |
|---|---|
| Read the flags, start the engine | 28 s |
| Start 8 workers, one per GPU | 20 s |
| Load the weights from the node's disk onto the GPUs | 19 s |
| Trial run to measure memory | 22 s |
| Warm up | 10 s |
| Record CUDA graphs | 30 s |
| Size the KV cache, open the API | 8 s |

A CUDA graph is a recording. Normally Python sends the GPU thousands of small instructions for every token. vLLM records that list
once at start-up and afterwards replays it as a single instruction.

**Why the weights are on the node's disk.** The values file sets `weights.hostPath`, so a new pod on the same node only re-checks the
files instead of copying 626 GB again. That turns a 30-minute retry into a few minutes when you change a flag.

## Troubleshooting

Chapter 9 has the full list. The three most likely:

| What you see | Cause | Fix |
|---|---|---|
| The pod restarts again and again; the log ends with `CUDA error: an illegal memory access was encountered` | a serve flag is missing or changed | `kubectl -n ergo-demo logs <pod> -c server --previous --tail=40`; make sure `--tensor-parallel-size=8` and `--enable-expert-parallel` are both present; `scripts/gpu-nodegroup.sh serve --account $A` |
| After a crash the new pod stays `Pending` | the device plugin marked healthy GPUs unhealthy, so the node offers fewer than 8 | `kubectl -n kube-system delete pod -l name=nvidia-device-plugin-ds` |
| The node never appears | the block has not started, or the node group points at another reservation | `scripts/gpu-nodegroup.sh status --account $A` |
