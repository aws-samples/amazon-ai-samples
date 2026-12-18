# A second use case: function calling

back to: [9. Merge, serve and compare](09-merge-serve-and-compare.md) · then: [10. Clean up](10-clean-up.md)

Chapters 2 to 9 fine-tune Ergo to sort banking messages. This page repeats them on a second task, **choosing which
tools to call and with which arguments**, to show what changes when the task changes: the data script and the
scoring rule. The training job, the merge job and vLLM are used as they are.

Do this page after chapter 9 and before chapter 10, while the GPU node is still up.

**If you only want this example,** you do not need the Banking77 run. Do
[chapter 1](01-before-you-start.md) (tools and variables), step 1 of
[chapter 2](02-choose-the-use-case-and-prepare-the-data.md) (Python),
[chapter 4](04-build-the-training-image.md) (the training image),
[chapter 5](05-prepare-the-cluster-and-the-jobs.md) (the cluster) and
[chapter 6](06-reserve-the-gpu-node-and-warm-up.md) (the node and the warm-up), then follow this page. Skip
chapters 3, 7, 8 and 9; this page repeats the commands it needs from them. In step 4, leave out
`MERGE_REPLACE=true`, because there is no earlier merged copy to replace. This cookbook's run did the Banking77
chapters first, so this shorter route was not run end to end.

## Time and cost

- About 3 hours 15 minutes of GPU time: 8 minutes to score the original model twice, 2 hours 30 minutes to train
  two passes, 21 minutes to merge and load the merged weights, and under 2 minutes to score the fine-tuned model.
  Loading the original weights adds about 4 minutes.
- No cost beyond the reservation. The prepared files take about 23 MB of disk.

## Why this task

- **It is what an agent does at every step.** Given a request and a list of tools, the model replies with the
  calls to make. An application runs those calls, so the reply must be exact.
- **A clear right answer.** Each request has one correct list of calls, so a script can score it.
- **Room to improve.** Before fine-tuning, Ergo gives exactly the right calls for 76.6% of the test requests, and
  only when it thinks first. Most of its misses pick the right tools with a wrong argument value.
- **Short examples.** A training row is a few hundred tokens, so a pass over 10,000 rows takes about 75 minutes.

## The dataset

[`Salesforce/xlam-function-calling-60k`](https://huggingface.co/datasets/Salesforce/xlam-function-calling-60k) on
Hugging Face, released under the CC-BY-4.0 license. It has 60,000 rows, generated and then checked by a model
pipeline. Each row has:

| Field | What it holds |
|---|---|
| `query` | a request in English, for example "Is 2,097,152 a power of two? How about 2,097,153?" |
| `tools` | the tools the model may call, as JSON: each has a name, a description and its parameters |
| `answers` | the correct calls, as JSON, for example `[{"name": "is_power_of_two", "arguments": {"num": 2097152}}, {"name": "is_power_of_two", "arguments": {"num": 2097153}}]` |

The files, the run name and the folder in S3 on this page are called `xlam`, after the dataset.

The dataset is gated: sign in to Hugging Face and accept its terms on the dataset's page before you download it.
Review the license and the dataset card before you use it.

## Before you start

- [Chapter 9](09-merge-serve-and-compare.md) is done, or chapter 6 if you took the shorter route above. The GPU node
  has at least 3 hours 30 minutes left.
- The virtual environment from chapter 2 is active.
- In a new terminal, set `A`, `AWS_REGION` and `ERGO_WEIGHTS_BUCKET` again, and run
  `export KUBECONFIG=$PWD/../ergo-on-eks/.kubeconfig` so that `kubectl` talks to this cluster.

## Step 1: Prepare the data

Download the dataset's one data file, then turn it into chat-format files:

```bash
hf auth login
hf download Salesforce/xlam-function-calling-60k xlam_function_calling_60k.json --repo-type dataset --local-dir data/prepared
python data/prepare_function_calling.py --source data/prepared/xlam_function_calling_60k.json --out data/prepared
```

**Expected output:**

> `dropped 111 training rows whose request is also in the test file`<br>
> `xlam_train.jsonl         10000 rows  sha256 867762295d763f7c`<br>
> `xlam_validation.jsonl      300 rows  sha256 da15c4cd17e08e24`<br>
> `xlam_test.jsonl           1000 rows  sha256 f71ca5fa1f132edf`

The script shuffles the 60,000 rows with a fixed seed, keeps 1,000 for the test, 300 for validation and 10,000 for
training, and leaves the rest unused. In each row the system prompt holds the task and the tools, the user turn
holds the request, and the assistant turn holds the correct calls.

## Step 2: Score the original model

Serve the original weights and open the tunnel, as in [chapter 7](07-score-the-original-model.md). If the
fine-tuned Banking77 model is still being served, stop it first:

```bash
scripts/finetune.sh stop serve --account $A
scripts/finetune.sh serve-original --account $A
kubectl -n ergo-demo port-forward svc/ergo-ft-serve-llm 8080:80 --address 127.0.0.1 > /tmp/ergo-port-forward.log 2>&1 &
```

Score the 1,000 test requests with thinking on, then with thinking off:

```bash
python eval/run_eval.py --data data/prepared/xlam_test.jsonl --out runs/xlam-original \
  --task function-calling --base-url http://127.0.0.1:8080/v1 --model ergo --concurrency 48 \
  --price-in 0 --price-out 0 --timeout 3300 --max-attempts 1
python eval/run_eval.py --data data/prepared/xlam_test.jsonl --out runs/xlam-original-no-thinking \
  --task function-calling --base-url http://127.0.0.1:8080/v1 --model ergo --concurrency 48 \
  --price-in 0 --price-out 0 --no-thinking --max-tokens 2048
```

`--task function-calling` makes `run_eval.py` score an answer as a list of tool calls instead of as a label. The
first run took 6 minutes and the second under 2.

**Example output** of the first run, last lines:

> `  "task": "function-calling",`<br>
> `  "rows": 1000,`<br>
> `  "strict_correct": 766,`<br>
> `  "strict_pct": 76.6,`<br>
> `  "lenient_correct": 799,`<br>
> `  "lenient_pct": 79.9,`<br>
> `  "rows_requested": 1000,`<br>
> `  "errors": 0,`<br>
> `  "cut_off_by_output_limit": 2,`<br>
> `  "input_tokens": 432718,`<br>
> `  "output_tokens": 318545,`<br>
> `  "estimated_cost_usd_this_run": 0.0`

To see what kind of mistakes a run made, use the scorer for this task:

```bash
python eval/score_function_calling.py --before runs/xlam-original
python eval/score_function_calling.py --before runs/xlam-original-no-thinking
```

**Example output** of the first command:

> `run     strict 766 of 1000 (76.6%) | lenient 799 (79.9%) | median output tokens 204 | median seconds 7.665`<br>
> `   766  correct`<br>
> `   172  right tools, wrong arguments`<br>
> `    33  same call, different value format`<br>
> `    19  not a JSON list of calls`<br>
> `    10  wrong tools or number of calls`

With thinking off the original scored 28.9% strict: 617 of its 1,000 answers were not a JSON list of calls.

**How an answer is scored.** The answer and the correct answer are compared as sets of calls, so the order of the
calls does not matter. *Strict* needs every call to have the same name and exactly the same arguments. *Lenient*
also accepts a value that is written differently, such as `"5"` for `5`. No call is run.

## Step 3: Fine-tune

Stop vLLM, upload the new files, and start the training job with this task's settings:

```bash
scripts/finetune.sh stop serve --account $A
export TRAIN_RUN=xlam TRAIN_DATA_FILE=xlam_train.jsonl TRAIN_VALIDATION_FILE=xlam_validation.jsonl
export TRAIN_STEPS=1250 TRAIN_CHECKPOINT_EVERY=313
scripts/finetune.sh prep --account $A
scripts/finetune.sh train --account $A
```

One pass over 10,000 rows is 625 steps, so 1,250 steps is two passes. Everything else is as in
[chapter 8](08-fine-tune.md): the same recipe, LoRA settings and learning rate. Follow the job with
`scripts/finetune.sh logs train --account $A`.

This run was done in two parts, 625 steps and then 625 more, each taking 75 minutes. The validation loss it
printed:

> `[val] name "default" | step 312 | epoch 0 | loss 0.0118`<br>
> `[val] name "default" | step 625 | epoch 1 | loss 0.0105`<br>
> `[val] name "default" | step 938 | epoch 1 | loss 0.0110`

When the job shows `Complete`, remove it:

```bash
kubectl -n ergo-demo get job ergo-ft-train
scripts/finetune.sh stop train --account $A
```

## Step 4: Merge and serve

Keep `TRAIN_RUN=xlam` set, so that the merge job reads this run's adapter. The node holds one merged copy, so
`MERGE_REPLACE=true` replaces the Banking77 one:

```bash
MERGE_REPLACE=true scripts/finetune.sh merge --account $A
scripts/finetune.sh logs merge --account $A
```

**Example output**, shortened:

> `adapter: /work/checkpoints/xlam/epoch_1_step_1249/model`<br>
> `  "merged_tensors": 256,`<br>
> `  "update_lost_to_rounding_mean": 0.049819825054389553,`

When the job shows `Complete`, remove it and serve the merged weights:

```bash
scripts/finetune.sh stop merge --account $A
scripts/finetune.sh serve-merged --account $A
kubectl -n ergo-demo port-forward svc/ergo-ft-serve-llm 8080:80 --address 127.0.0.1 > /tmp/ergo-port-forward.log 2>&1 &
```

The merge and the load took 21 minutes together.

## Step 5: Score the fine-tuned model and compare

```bash
python eval/run_eval.py --data data/prepared/xlam_test.jsonl --out runs/xlam-fine-tuned \
  --task function-calling --base-url http://127.0.0.1:8080/v1 --model ergo --concurrency 48 \
  --price-in 0 --price-out 0 --no-thinking --max-tokens 2048
python eval/score_function_calling.py --before runs/xlam-original --after runs/xlam-fine-tuned
```

**Example output** of the comparison:

> `before  strict 766 of 1000 (76.6%) | lenient 799 (79.9%) | median output tokens 204 | median seconds 7.665`<br>
> `after   strict 831 of 1000 (83.1%) | lenient 841 (84.1%) | median output tokens 48 | median seconds 3.01`<br>
> `strict: fixed 103, broken 38, z = 5.5`<br>
> `lenient: fixed 76, broken 34, z = 4.0`<br>
> `(larger than chance: |z| of 2 or more is a real difference)`<br>
> `answers, before:`<br>
> `   766  correct`<br>
> `   172  right tools, wrong arguments`<br>
> `    33  same call, different value format`<br>
> `    19  not a JSON list of calls`<br>
> `    10  wrong tools or number of calls`<br>
> `answers, after:`<br>
> `   831  correct`<br>
> `   154  right tools, wrong arguments`<br>
> `    10  same call, different value format`<br>
> `     5  wrong tools or number of calls`

## Validation

- Each scoring run ends with `"errors": 0`.
- `python -m pytest eval/test_score_function_calling.py` passes.
- The merge log shows `"merged_tensors": 256`.

## Reading the result

Exactly correct calls on the 1,000 test requests. Every cell is one scoring run on the same node, with the same
vLLM settings and the same prompt:

| | Original | Fine-tuned, 625 steps (1 pass) | 1,250 steps (2 passes) |
|---|---|---|---|
| **Thinking on**, strict | **76.6%** | 78.3% | not measured |
| **Thinking off**, strict | 28.9% | 80.8% | **83.1%** |
| Thinking on, lenient | 79.9% | 79.7% | not measured |
| Thinking off, lenient | 31.0% | 82.3% | 84.1% |

The two numbers in bold are each model at its best:

| | Original, thinking on | Fine-tuned 1,250 steps, thinking off |
|---|---|---|
| Exactly correct calls | 766 (76.6%) | 831 (83.1%) |
| Median output tokens per answer | 204 | 48 |
| Median time per answer, 48 requests at a time | 7.7 s | 3.0 s |

- **The fine-tuned model is right more often: about 6.5 points, or 65 more requests in this run.** It fixed 103
  answers and broke 38 (z = 5.5). The gain is smaller than on Banking77, where it was about 10 points.
- **Part of the gain is format.** On the lenient score, which forgives how a value is written, the gain is about
  4 points (79.9% to 84.1%; fixed 76, broken 34, z = 4.0). The rest is the model learning to write values the way
  this dataset writes them.
- **It no longer needs to think first.** Without thinking the original gives a list of calls for fewer than half of
  the requests. The fine-tuned model answers directly, with about 76% fewer output tokens per answer (a median of
  48 against 204) and about 60% less time (3.0 s against 7.7 s).
- **The second pass helped a little.** 80.8% after one pass and 83.1% after two. The validation loss stayed flat,
  between 0.0105 and 0.0118, so a third pass was not tried.
- **Most remaining misses are a wrong argument value,** with the right tools: 154 of 169. Look at those rows in
  `runs/xlam-fine-tuned/predictions.jsonl` before you rely on the model. The dataset's card says that a small share
  of its own answers are wrong, so some of these are the dataset's errors.

**How much a score moves between runs.** Three scoring runs of the 1,250-step model with thinking off gave 83.1%,
83.9% and 83.9% strict. The tables show the first. Treat differences under 1 point as noise.

**What this does not show.** The test requests are new, but all except one use tools that also occur in the
training rows. This measures new requests for known tools, not tools the model has never seen. The requests and
the answers are generated, not written by people. The training used 10,000 of the 60,000 rows.

These numbers come from one training run. They show what this recipe did on this dataset. They are not a
benchmark.

## What was created

| Item | Where | Notes |
|---|---|---|
| `xlam_train.jsonl`, `xlam_validation.jsonl`, `xlam_test.jsonl` | `data/prepared/`, and the first two in S3 under `ergo-finetune/data/` | not committed to git |
| The adapter, one folder per checkpoint | S3, under `ergo-finetune/checkpoints/xlam/` | [chapter 10](10-clean-up.md) deletes it with the rest of the prefix |
| The merged weights | `/var/lib/ergo-finetune/merged` on the GPU node | replaces the Banking77 copy; lost when the node goes |
| `runs/xlam-original/`, `runs/xlam-original-no-thinking/`, `runs/xlam-fine-tuned/` | your machine | answers and scores |

## Troubleshooting

| What you see | Likely cause | Fix |
|---|---|---|
| `hf download` ends with `401` or `403` | you are not signed in, or you have not accepted the dataset's terms | run `hf auth login`, then accept the terms on the dataset's page |
| `run_eval.py` prints `correct` and `exact_pct`, with about 23% for the original | `--task function-calling` was left out, so the answers were scored as labels | run the same command again with `--task function-calling`: it scores the saved answers again without asking the model |
| The merge job fails with `/work/merged already has files in it; choose an empty folder` | the Banking77 merged copy is still there | run the merge with `MERGE_REPLACE=true` |
| The merge job merges the Banking77 adapter | `TRAIN_RUN` is not set in this terminal | `export TRAIN_RUN=xlam`, then merge again with `MERGE_REPLACE=true` |
| A scoring run with thinking on stops answering for minutes | a few requests think for a long time, and the default 10-minute timeout starts them again | keep `--timeout 3300 --max-attempts 1` |
