# 7. Score the original model

previous: [6. Reserve the GPU node and warm up](06-reserve-the-gpu-node-and-warm-up.md) · next: [8. Fine-tune](08-fine-tune.md)

This chapter measures the "before" numbers: the original 4-bit weights, served by vLLM on the GPU node, scored on
the 3,080 test messages. It scores them twice, with Ergo's thinking on and with it off.
[Chapter 9](09-merge-serve-and-compare.md) repeats the same steps on the fine-tuned weights, so the numbers differ
only in the weights.

## Time and cost

- About 25 minutes of GPU time: 4 minutes for vLLM to load, 9 minutes and 2 minutes for the two scoring runs, the
  rest for commands.
- No cost beyond the reservation.

## Before you start

- [Chapter 6](06-reserve-the-gpu-node-and-warm-up.md) is done: the warm-up passed and was removed.
- The virtual environment from chapter 2 is active and `data/prepared/test.jsonl` exists.

## Step 1: Serve the original weights

```bash
scripts/finetune.sh serve-original --account $A
```

The command waits until vLLM is ready. It took 4 minutes here, because the weights are already on the node.

**Expected output**, last line:

> `Serving. Reach it from your machine: kubectl -n ergo-demo port-forward svc/ergo-ft-serve-llm 8080:80`

## Step 2: Open a tunnel to the model

The model has no address outside the cluster. Forward a local port to it, in the background:

```bash
export KUBECONFIG=$PWD/../ergo-on-eks/.kubeconfig
kubectl -n ergo-demo port-forward svc/ergo-ft-serve-llm 8080:80 --address 127.0.0.1 > /tmp/ergo-port-forward.log 2>&1 &
sleep 5
curl -s http://127.0.0.1:8080/v1/models | python -c "import json,sys; print(json.load(sys.stdin)['data'][0]['id'])"
```

**Expected output:**

> `ergo`

## Step 3: Score 20 messages, then all of them

Look at a few answers before the full run:

```bash
python eval/run_eval.py --data data/prepared/test.jsonl --out runs/original \
  --base-url http://127.0.0.1:8080/v1 --model ergo --concurrency 48 --price-in 0 --price-out 0 --limit 20
head -n 3 runs/original/predictions.jsonl | cut -c1-200
```

Each line should have a label in `"prediction"`. If `"prediction"` is empty, see Troubleshooting. Then run all
3,080; the 20 answers are kept:

```bash
python eval/run_eval.py --data data/prepared/test.jsonl --out runs/original \
  --base-url http://127.0.0.1:8080/v1 --model ergo --concurrency 48 --price-in 0 --price-out 0
```

`--price-in 0 --price-out 0` switches off the Bedrock cost estimate, which doesn't apply to your own server.

**Example output**, last lines (the full run took 9 minutes):

> `  "rows": 3080,`<br>
> `  "correct": 2545,`<br>
> `  "exact_pct": 82.6,`<br>
> `  "rows_requested": 3080,`<br>
> `  "not_a_label": 3,`<br>
> `  "errors": 0,`<br>
> `  "cut_off_by_output_limit": 0,`<br>
> `  "input_tokens": 1770505,`<br>
> `  "output_tokens": 775709,`<br>
> `  "estimated_cost_usd_this_run": 0.0`

## Step 4: Score again with thinking off

Ergo thinks before it answers. `--no-thinking` asks the server to skip that step, so the model starts its answer
at once. Use another `--out` folder:

```bash
python eval/run_eval.py --data data/prepared/test.jsonl --out runs/original-no-thinking \
  --base-url http://127.0.0.1:8080/v1 --model ergo --concurrency 48 --price-in 0 --price-out 0 --no-thinking
```

**Example output**, last lines (the run took under 2 minutes):

> `  "rows": 3080,`<br>
> `  "correct": 2013,`<br>
> `  "exact_pct": 65.4,`<br>
> `  "rows_requested": 3080,`<br>
> `  "not_a_label": 62,`<br>
> `  "errors": 0,`<br>
> `  "cut_off_by_output_limit": 2,`<br>
> `  "input_tokens": 1773585,`<br>
> `  "output_tokens": 59264,`<br>
> `  "estimated_cost_usd_this_run": 0.0`

## Step 5: Stop serving

Training needs all 8 GPUs, so remove vLLM before the next chapter:

```bash
kill %1                                         # the port-forward
scripts/finetune.sh stop serve --account $A
```

## Validation

The chapter is done when `runs/original/summary.json` and `runs/original-no-thinking/summary.json` both show
`"rows": 3080` and `"errors": 0`, and `scripts/finetune.sh status --account $A` shows no `ergo-ft-serve` pod.

## Reading the result

| Original model | Correct labels, of 3,080 | Median output tokens | Median time per answer |
|---|---|---|---|
| Thinking on | 2,545 (82.6%) | 132 | 4.4 s |
| Thinking off | 2,013 (65.4%) | 6 | 1.1 s |

- **82.6% is the number to beat.** It is the original model at its best. Amazon Bedrock gave 82.8% in chapter 3,
  so the 4-bit weights on your own server behave like the managed model on this task.
- **The original model needs its thinking step.** Without it, the score drops by 17 points, and 62 answers are not a
  label at all: some repeat a label twice or add a sentence.
- **Thinking costs time.** With it, the model writes about 250 output tokens per message (775,709 for 3,080) for
  a label of about 5 tokens, and the median answer takes 4 times as long.

## What was created

| File | What it holds |
|---|---|
| `runs/original/predictions.jsonl` | one line per message: the answer, the correct label, tokens, time and the score |
| `runs/original/summary.json` | the score and token totals |
| `runs/original-no-thinking/` | the same two files for the run with thinking off |

## How it works

**The same server settings as the inference sample.** `serve-original` installs this sample's chart as a vLLM
Deployment with the arguments the [inference sample](../../ergo-on-eks/README.md) measured on this instance type:
8 GPUs, the `ergo` reasoning parser, a context of 131,072 tokens. It mounts the weights folder that the warm-up
filled.

**48 requests at a time.** vLLM batches requests that arrive together, so sending 48 at once finishes much sooner
than the script's default of 8.

**Thinking.** Ergo thinks before it answers, and vLLM returns the thinking and the answer in separate fields.
The script scores the answer field only. `--no-thinking` sets `enable_thinking` to false in Ergo's chat template,
which makes the prompt end where the answer begins. It is meant for your own vLLM server.
This is the only switch that changes how much Ergo thinks. The `reasoning_effort` setting of the API is accepted,
but the [model card](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-amazon-ergo-1-0.html) says
that it doesn't change how much the model reasons, so the scripts here don't rely on it.
Chapter 9 shows why this setting matters for the fine-tuned model.

## Troubleshooting

| What you see | Likely cause | Fix |
|---|---|---|
| `serve-original` waits for a long time | the pod is still loading, or can't be placed | `scripts/finetune.sh logs serve --account $A`; `kubectl -n ergo-demo describe pod -l app=ergo-ft-serve-llm` |
| The pod stays `Pending` | a training job or the warm-up still holds the GPUs | `scripts/finetune.sh status --account $A`, then `stop` what is left |
| `curl` can't connect | the port-forward stopped | run the `kubectl port-forward` line again; check `/tmp/ergo-port-forward.log` |
| `errors` is above 0 with `APIConnectionError` | the port-forward dropped during the run | start it again and run the same `run_eval.py` command; answered rows are kept |
| Every `"prediction"` is empty | the model's text landed in the reasoning field and the answer field stayed empty, which happens when the output limit cuts the thinking off | keep `--max-tokens` at its default of 8192 |
