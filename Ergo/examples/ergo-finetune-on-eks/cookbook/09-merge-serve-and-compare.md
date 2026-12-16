# 9. Merge, serve and compare

previous: [8. Fine-tune](08-fine-tune.md) · next: [10. Clean up](10-clean-up.md)

This chapter turns the adapter into a model that vLLM can serve, scores it on the same 3,080 test messages as the
original, and compares the two runs message by message.

## Time and cost

- About 30 minutes of GPU time: 10 minutes 30 seconds for the merge, 10 minutes for vLLM to load the merged
  weights, 4 minutes for the scoring run.
- No cost beyond the reservation.

## Before you start

- [Chapter 8](08-fine-tune.md) is done: the training job finished and was removed.
- `runs/original/` from [chapter 7](07-score-the-original-model.md) exists.

## Step 1: Merge the adapter into a copy of the weights

```bash
scripts/finetune.sh merge --account $A
scripts/finetune.sh logs merge --account $A
```

The job writes a second copy of the weights on the node's disk, with the adapter added in. It uses no GPU.

**Example output**, shortened:

> `adapter: /work/checkpoints/banking77/epoch_1_step_599/model`<br>
> `merged    4 tensors in model-00002-of-00065.safetensors`<br>
> `...`<br>
> `merged    4 tensors in model-00065-of-00065.safetensors`<br>
> `  "merged_tensors": 256,`<br>
> `  "scale": 2.0,`<br>
> `  "files_unchanged": 1,`<br>
> `  "update_lost_to_rounding_mean": 0.07948150288978846,`<br>
> `  "update_lost_to_rounding_max": 0.13771005753501256`

`merged_tensors` must be 256. When the job shows `Complete`, remove it:

```bash
kubectl -n ergo-demo get job ergo-ft-merge
scripts/finetune.sh stop merge --account $A
```

By default the job merges the last checkpoint. To merge another one, set `MERGE_CHECKPOINT` to `LOWEST_VAL` or to
a folder name such as `epoch_0_step_499`. The node has room for one merged copy, so set `MERGE_REPLACE=true` when
you merge a second time.

## Step 2: Serve the merged weights

```bash
scripts/finetune.sh serve-merged --account $A
kubectl -n ergo-demo port-forward svc/ergo-ft-serve-llm 8080:80 --address 127.0.0.1 > /tmp/ergo-port-forward.log 2>&1 &
sleep 5
```

`serve-merged` took 10 minutes here. That is longer than the 4 minutes for the original weights, because the new
files are read from disk for the first time, at about 9 seconds for each of the 65 files.

## Step 3: Score the fine-tuned model

The same command as in chapter 7, with another `--out` folder:

```bash
python eval/run_eval.py --data data/prepared/test.jsonl --out runs/fine-tuned \
  --base-url http://127.0.0.1:8080/v1 --model ergo --concurrency 48 --price-in 0 --price-out 0
```

**Example output**, last lines (the run took under 4 minutes):

> `  "rows": 3080,`<br>
> `  "correct": 2684,`<br>
> `  "exact_pct": 87.1,`<br>
> `  "rows_requested": 3080,`<br>
> `  "not_a_label": 10,`<br>
> `  "errors": 0,`<br>
> `  "cut_off_by_output_limit": 2,`<br>
> `  "input_tokens": 1770505,`<br>
> `  "output_tokens": 93026,`<br>
> `  "estimated_cost_usd_this_run": 0.0`

## Step 4: Compare the two runs

```bash
python eval/compare.py --before runs/original --after runs/fine-tuned
```

**Example output:**

> `before    2545 of 3080 correct (82.6%) | median output tokens 132 | median seconds 4.365 | answers that are not a label 3`<br>
> `after     2684 of 3080 correct (87.1%) | median output tokens 15 | median seconds 0.98 | answers that are not a label 10`<br>
> `fixed 329, broken 190, z = 6.1 (larger than chance: |z| of 2 or more is a real difference)`<br>
> `most common mistakes, before (correct label -> answer):`<br>
> `   23  get_physical_card  ->  change_pin`<br>
> `   23  order_physical_card  ->  get_physical_card`<br>
> `   14  direct_debit_payment_not_recognised  ->  card_payment_not_recognised`<br>
> `   13  beneficiary_not_allowed  ->  failed_transfer`<br>
> `   11  declined_transfer  ->  declined_card_payment`<br>
> `most common mistakes, after (correct label -> answer):`<br>
> `   11  card_arrival  ->  card_delivery_estimate`<br>
> `   11  card_payment_wrong_exchange_rate  ->  wrong_exchange_rate_for_cash_withdrawal`<br>
> `    9  card_payment_not_recognised  ->  direct_debit_payment_not_recognised`<br>
> `    9  balance_not_updated_after_bank_transfer  ->  pending_transfer`<br>
> `    8  verify_my_identity  ->  why_verify_identity`

## Validation

The chapter is done when `runs/fine-tuned/summary.json` shows `"rows": 3080` and `"errors": 0`, and `compare.py`
prints a `fixed ... broken ...` line.

## Reading the result

| | Original | Fine-tuned (600 steps) |
|---|---|---|
| Correct labels, of 3,080 | 2,545 (82.6%) | 2,684 (87.1%) |
| Median output tokens per answer | 132 | 15 |
| Median time per answer, 48 requests at a time | 4.4 s | 1.0 s |
| Answers that are not one of the 77 labels | 3 | 10 |

- **The fine-tuned model is right more often: 4.5 points, or 139 more messages.** It fixed 329 answers that the
  original got wrong and broke 190 that the original got right. If the two models were equally good, fixed and
  broken would be about equal. A gap this large (z = 6.1) is not chance.
- **Its answers are about 9 times shorter and 4 times faster.** The original reasons at length before each label.
  The fine-tuned model learned from examples that go straight to the label, and mostly does the same. The same GPU
  node therefore classifies several times more messages in an hour.
- **The mistakes it fixed are the ones examples can teach.** The original's top two confusions, between
  `get_physical_card`, `order_physical_card` and `change_pin`, are gone from the fine-tuned model's list.
- **The mistakes that remain are between labels that overlap,** such as `card_arrival` and
  `card_delivery_estimate`. No single mistake is common: the top one occurs 11 times in 3,080.
- **It breaks some answers too.** 190 messages that the original got right are now wrong, and 10 answers are not a
  label at all, against 3 before. Look at those rows in `runs/fine-tuned/predictions.jsonl` before you rely on the
  model.

These numbers come from one training run and one scoring run for each model. They show what this recipe did on
this dataset. They are not a benchmark.

## What was created

| Item | Where | Notes |
|---|---|---|
| The merged weights, 626 GB | `/var/lib/ergo-finetune/merged` on the GPU node | lost when the node goes; rebuilt from the adapter in 10 minutes |
| `merge_report.json` | the same folder, and the merge job's log | |
| `runs/fine-tuned/` | your machine | the fine-tuned model's answers and score |

## How it works

**The merge.** For each of the 256 adapted tensors, [`train/merge_adapter.py`](../train/merge_adapter.py) adds
`2.0 × B × A` to the original weight and writes the sum in the original format. Every other tensor, including all
4-bit expert weights, is copied byte for byte. The result has the same files and names as the release, so vLLM
serves it with the same settings.

**What `update_lost_to_rounding` means.** The weights are stored as BF16, which keeps about 3 significant digits,
so adding a small update and storing the sum rounds some of it away. Here 7.9% of the update was lost on average
and 13.8% in the worst tensor. The scores above are measured on the merged model, so that loss is already in them.
A value near 1 would mean that the update didn't survive the merge.

**Why compare message by message.** Two scores from 3,080 messages each carry about 1 point of chance. Counting
the messages that changed between the runs is a sharper test, because the messages that both models get right, or
both get wrong, drop out. `z` is the gap between fixed and broken divided by the square root of their sum.

**The merged copy is not in S3.** The adapter is, and it is 280 MB. To serve the fine-tuned model on another day,
run `merge` again on the new node.

## Troubleshooting

| What you see | Likely cause | Fix |
|---|---|---|
| The merge job fails with `No space left on device` | an earlier merged copy is still on the node | `export MERGE_REPLACE=true`, then run `merge` again |
| The merge stops with `adapter module ... is not one this script can merge` | the adapter was trained on the routed experts | train with this sample's recipe |
| `serve-merged` pod stays `Pending` | the merge job or a training job is still installed | `scripts/finetune.sh status --account $A`, then `stop` it |
| The fine-tuned score equals the original's | vLLM is serving the original weights | check that you ran `serve-merged`, not `serve-original`; `kubectl -n ergo-demo get deploy ergo-ft-serve-llm -o yaml \| grep -A2 hostPath` shows the folder |
| `update_lost_to_rounding_max` is near 1 | the update is too small for BF16 | train with a higher learning rate or for more steps |
| `compare.py` says the runs have no rows in common | the two runs used different data files | score both with `data/prepared/test.jsonl` |
