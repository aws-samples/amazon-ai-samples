# 9. Merge, serve and compare

previous: [8. Fine-tune](08-fine-tune.md) · next: [10. Clean up](10-clean-up.md) · optional: [A second use case: function calling](second-use-case-function-calling.md)

This chapter turns the adapter into a model that vLLM can serve, scores it on the same 3,080 test messages as the
original, and compares the two runs message by message.

## Time and cost

- About 25 minutes of GPU time: 11 minutes for the merge, 9 minutes for vLLM to load the merged weights, 2 minutes
  for the scoring run.
- The optional step 5 adds 20 minutes.
- No cost beyond the reservation.

## Before you start

- [Chapter 8](08-fine-tune.md) is done: the training job finished and was removed.
- `runs/original/` from [chapter 7](07-score-the-original-model.md) exists.
- In a new terminal, set `A`, `AWS_REGION` and `ERGO_WEIGHTS_BUCKET` again, and run
  `export KUBECONFIG=$PWD/../ergo-on-eks/.kubeconfig` so that `kubectl` talks to this cluster.

## Step 1: Merge the adapter into a copy of the weights

```bash
scripts/finetune.sh merge --account $A
scripts/finetune.sh logs merge --account $A
```

If `logs` says the container is still starting, wait a few seconds and run it again. The job writes a second copy of the weights on the node's disk, with the adapter added in. It uses no GPU.

**Example output**, shortened:

> `adapter: /work/checkpoints/banking77/epoch_3_step_1799/model`<br>
> `merged    4 tensors in model-00002-of-00065.safetensors`<br>
> `...`<br>
> `merged    4 tensors in model-00065-of-00065.safetensors`<br>
> `  "merged_tensors": 256,`<br>
> `  "scale": 2.0,`<br>
> `  "files_unchanged": 1,`<br>
> `  "update_lost_to_rounding_mean": 0.04368279233821072,`<br>
> `  "update_lost_to_rounding_max": 0.09993870388224486`

`merged_tensors` must be 256. When the job shows `Complete`, remove it:

```bash
kubectl -n ergo-demo get job ergo-ft-merge
scripts/finetune.sh stop merge --account $A
```

By default the job merges the last checkpoint. To merge another one, set `MERGE_CHECKPOINT` to a folder name such
as `epoch_2_step_1199`, or to `LOWEST_VAL`. The node has room for one merged copy and the job does not overwrite
one, so set `MERGE_REPLACE=true` when you merge a second time.

## Step 2: Serve the merged weights

```bash
scripts/finetune.sh serve-merged --account $A
kubectl -n ergo-demo port-forward svc/ergo-ft-serve-llm 8080:80 --address 127.0.0.1 > /tmp/ergo-port-forward.log 2>&1 &
sleep 5
```

`serve-merged` took 9 minutes here. That is longer than the 4 minutes for the original weights, because the new
files are read from disk for the first time, at about 9 seconds for each of the 65 files.

## Step 3: Score the fine-tuned model

The training answers hold a label and no thinking, so score the fine-tuned model the way it was trained, with
`--no-thinking`:

```bash
python eval/run_eval.py --data data/prepared/test.jsonl --out runs/fine-tuned \
  --base-url http://127.0.0.1:8080/v1 --model ergo --concurrency 48 --price-in 0 --price-out 0 --no-thinking
```

**Example output**, last lines (the run took under 2 minutes):

> `  "rows": 3080,`<br>
> `  "correct": 2863,`<br>
> `  "exact_pct": 93.0,`<br>
> `  "rows_requested": 3080,`<br>
> `  "not_a_label": 3,`<br>
> `  "errors": 0,`<br>
> `  "cut_off_by_output_limit": 0,`<br>
> `  "input_tokens": 1773585,`<br>
> `  "output_tokens": 21035,`<br>
> `  "estimated_cost_usd_this_run": 0.0`

## Step 4: Compare the two models

Compare the fine-tuned model with the original at its best, which is the run with thinking on from chapter 7:

```bash
python eval/compare.py --before runs/original --after runs/fine-tuned
```

**Example output:**

> `before    2545 of 3080 correct (82.6%) | median output tokens 132 | median seconds 4.365 | answers that are not a label 3`<br>
> `after     2863 of 3080 correct (93.0%) | median output tokens 6 | median seconds 1.22 | answers that are not a label 3`<br>
> `fixed 403, broken 85, z = 14.4 (larger than chance: |z| of 2 or more is a real difference)`<br>
> `most common mistakes, before (correct label -> answer):`<br>
> `   23  get_physical_card  ->  change_pin`<br>
> `   23  order_physical_card  ->  get_physical_card`<br>
> `   14  direct_debit_payment_not_recognised  ->  card_payment_not_recognised`<br>
> `   13  beneficiary_not_allowed  ->  failed_transfer`<br>
> `   11  declined_transfer  ->  declined_card_payment`<br>
> `most common mistakes, after (correct label -> answer):`<br>
> `    7  verify_my_identity  ->  unable_to_verify_identity`<br>
> `    6  transfer_timing  ->  balance_not_updated_after_bank_transfer`<br>
> `    6  failed_transfer  ->  declined_transfer`<br>
> `    5  balance_not_updated_after_bank_transfer  ->  pending_transfer`<br>
> `    5  top_up_by_bank_transfer_charge  ->  transfer_fee_charged`

To compare the two models with thinking off on both sides, use `--before runs/original-no-thinking`.

## Step 5 (optional): See what thinking does to the fine-tuned model

Score the fine-tuned model once more, with thinking left on:

```bash
python eval/run_eval.py --data data/prepared/test.jsonl --out runs/fine-tuned-thinking \
  --base-url http://127.0.0.1:8080/v1 --model ergo --concurrency 48 --price-in 0 --price-out 0
```

**Example output**, last lines (the run took 20 minutes):

> `  "rows": 3080,`<br>
> `  "correct": 2574,`<br>
> `  "exact_pct": 83.6,`<br>
> `  "rows_requested": 3080,`<br>
> `  "not_a_label": 208,`<br>
> `  "errors": 0,`<br>
> `  "cut_off_by_output_limit": 193,`<br>
> `  "input_tokens": 1770505,`<br>
> `  "output_tokens": 1755008,`<br>
> `  "estimated_cost_usd_this_run": 0.0`

For 193 messages the model kept thinking until it reached the output limit of 8,192 tokens and never gave a label. See
"Reading the result".

## Validation

The chapter is done when `runs/fine-tuned/summary.json` shows `"rows": 3080` and `"errors": 0`, and `compare.py`
prints a `fixed ... broken ...` line.

## Reading the result

Correct labels on the 3,080 test messages. Every cell is one scoring run on the same node, with the same vLLM
settings and the same prompt:

| | Original | Fine-tuned, 600 steps (1 pass) | 1,200 steps (2 passes) | 1,800 steps (3 passes) |
|---|---|---|---|---|
| **Thinking on** | **82.6%** | 87.1% | 87.1% | 83.6% |
| **Thinking off** | 65.4% | 89.2% | 91.6% | **93.0%** |
| Answers cut off at the output limit, thinking on | 0 | 2 | 119 | 193 |

The two numbers in bold are each model at its best:

| | Original, thinking on | Fine-tuned 1,800 steps, thinking off |
|---|---|---|
| Correct labels | 2,545 (82.6%) | 2,863 (93.0%) |
| Median output tokens per answer | 132 | 6 |
| Median time per answer, 48 requests at a time | 4.4 s | 1.2 s |
| Time to score all 3,080 messages | 9 min | under 2 min |

- **The fine-tuned model is right more often: about 10 points, or 318 more messages in this run.** It fixed 403
  answers that the original got wrong and broke 85 that the original got right. If the two models were equally good, fixed and
  broken would be about equal. A gap this large (z = 14.4) is not chance.
- **It no longer needs to think first.** The original model depends on its thinking step: without it, the score falls from
  82.6% to 65.4%. The fine-tuned model gives the label directly, in 6 tokens, and is more accurate than the
  original is with thinking on. That is about 95% fewer output tokens per answer (a median of 6 against 132) and
  about 73% less time (1.2 s against 4.4 s). The same node therefore classifies several times more messages in an hour.
- **More passes helped, with thinking off.** 89.2% after one pass, 91.6% after two, 93.0% after three. The last
  step is small: about 1 point, close to the run-to-run noise below.
- **Serve the fine-tuned model with thinking off.** The training answers contain no thinking, and the longer the
  training, the worse the model handles a request that asks for it: after three passes, 193 of 3,080 answers ran to
  the output limit without a label. If your application needs the thinking, put thinking text into the training
  answers; this cookbook didn't try that on this task.
- **The mistakes that remain are between labels that overlap,** such as `verify_my_identity` and
  `unable_to_verify_identity`. No single mistake is common: the top one occurs 7 times in 3,080. The original's top
  confusions, between `get_physical_card`, `order_physical_card` and `change_pin`, are gone from the list.
- **It breaks some answers too.** 85 messages that the original got right are now wrong. Look at those rows in
  `runs/fine-tuned/predictions.jsonl` before you rely on the model.

**How much a score moves between runs.** The scoring script doesn't set a temperature, so a model can answer the
same message differently in two runs. With thinking off, three scoring runs of the 1,800-step model gave 93.0%,
92.4% and 92.8%, and two runs of the 1,200-step model gave 91.6% and 91.9%. The tables above show the first run of
each. Treat differences under 1 point as noise, and read the 1,800-step result as "about 93%".

These numbers come from one training run. They show what this recipe did on this dataset. They are not a
benchmark.

## What was created

| Item | Where | Notes |
|---|---|---|
| The merged weights, 626 GB | `/var/lib/ergo-finetune/merged` on the GPU node | lost when the node goes; rebuilt from the adapter in 11 minutes |
| `merge_report.json` | the same folder, and the merge job's log | |
| `runs/fine-tuned/` | your machine | the fine-tuned model's answers and score |

## How it works

**The merge.** For each of the 256 adapted tensors, [`train/merge_adapter.py`](../train/merge_adapter.py) adds
`2.0 × B × A` to the original weight and writes the sum in the original format. Every other tensor, including all
4-bit expert weights, is copied byte for byte. The result has the same files and names as the release, so vLLM
serves it with the same settings.

**How the fine-tuned model is served.** `serve-merged` installs the same vLLM Deployment and the same Service,
`ergo-ft-serve-llm`, as `serve-original` in [chapter 7](07-score-the-original-model.md), with the same arguments:
8 GPUs, the `ergo` reasoning parser, a context of 131,072 tokens. One thing differs: the folder that is mounted
read-only at `/models`. For the original it is `/var/lib/ergo-weights` on the node. For the fine-tuned model it is
`/var/lib/ergo-finetune/merged`, the folder that the merge job wrote. Your application calls both the same way.

**The merged weights are read from the node's disk, not from Amazon S3.** The merge job writes them to the node,
and vLLM loads them from there, so `serve-merged` has no copy step. Only the 280 MB adapter is in S3. That keeps
the merge and the load short, and it means the 626 GB merged copy goes when the node goes. To serve the fine-tuned
model on another node, run `merge` there again: it rebuilds the copy from the adapter in 11 minutes. To keep the
merged copy itself, upload the folder to your bucket from a pod on the node before you release it, and point the
inference sample at that prefix.

**What `update_lost_to_rounding` means.** The weights are stored as BF16, which keeps about 3 significant digits,
so adding a small update and storing the sum rounds some of it away. Here 4.4% of the update was lost on average
and 10.0% in the worst tensor. After 600 steps, when the update was smaller, it was 7.9% and 13.8%. The scores
above are measured on the merged model, so that loss is already in them. A value near 1 would mean that the update
didn't survive the merge.

**Why compare message by message.** Two scores from 3,080 messages each carry about 1 point of chance. Counting
the messages that changed between the runs is a sharper test, because the messages that both models get right, or
both get wrong, drop out. `z` is the gap between fixed and broken divided by the square root of their sum.

**Using the fine-tuned model from an application.** The server speaks the OpenAI Chat Completions API. Send the
same system prompt as in training, and switch thinking off for each request with
`extra_body={"chat_template_kwargs": {"enable_thinking": False}}` in the OpenAI SDK, as `eval/run_eval.py` does.
The inference sample's [chapter 8](../../ergo-on-eks/cookbook/08-use-ergo-from-your-application.md) shows how
applications in the cluster reach a model server.

**The merged copy is not in S3.** The adapter is, and it is 280 MB. To serve the fine-tuned model on another day,
run `merge` again on the new node.

## Troubleshooting

| What you see | Likely cause | Fix |
|---|---|---|
| The merge job fails with `/work/merged already has files in it; choose an empty folder` | an earlier merged copy is still on the node | `export MERGE_REPLACE=true`, then run `merge` again |
| The merge stops with `adapter module ... is not one this script can merge` | the adapter was trained on the routed experts | train with this sample's recipe |
| `serve-merged` pod stays `Pending` | the merge job or a training job is still installed | `scripts/finetune.sh status --account $A`, then `stop` it |
| The fine-tuned score equals the original's | vLLM is serving the original weights | check that you ran `serve-merged`, not `serve-original`; `kubectl -n ergo-demo get deploy ergo-ft-serve-llm -o yaml \| grep -B1 -A3 'mountPath: /models'` shows `subPath: merged` when the merged weights are served |
| The scoring run is slow and `cut_off_by_output_limit` is high | the fine-tuned model was asked to think | add `--no-thinking` |
| `update_lost_to_rounding_max` is near 1 | the update is too small for BF16 | train with a higher learning rate or for more steps |
| `compare.py` says the runs have no rows in common | the two runs used different data files | score both with `data/prepared/test.jsonl` |
