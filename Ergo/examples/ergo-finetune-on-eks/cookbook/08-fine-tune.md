# 8. Fine-tune

previous: [7. Score the original model](07-score-the-original-model.md) · next: [9. Merge, serve and compare](09-merge-serve-and-compare.md)

This chapter trains a LoRA adapter on the 9,497 training messages, on the full Ergo weights across the node's 8
GPUs. The result is a 280 MB adapter in Amazon S3. The original weights are not changed.

## Time and cost

- 1 hour 14 minutes of GPU time here: about 1 minute 30 seconds to start and load, then 600 steps at 6.1 seconds
  each, with a validation pass and a checkpoint every 100 steps.
- Checkpoints in S3: about 860 MB each, six of them. Under $1 a month.

## Before you start

- [Chapter 7](07-score-the-original-model.md) is done and vLLM is stopped. Training needs all 8 GPUs.
- If the warm-up in chapter 6 needed `TRAIN_EXTRA_ARGS`, it is still set.

## What you are about to run

| Setting | Value | Where it lives |
|---|---|---|
| Method | LoRA, rank 16, alpha 32, on the attention and dense feed-forward layers | [`train/ergo_banking77_lora_mxfp4.yaml`](../train/ergo_banking77_lora_mxfp4.yaml), `peft` |
| Trainable parameters | 69,992,448, which is 0.01% of the model | printed when training starts |
| Rows per step | 16: 2 on each of 8 GPUs | `TRAIN_ROWS_PER_GPU` in [`config.env`](../config.env) |
| Steps | 600, about one pass over the 9,497 rows | `TRAIN_STEPS` |
| Learning rate | 0.0001 with AdamW, after a short ramp-up | `TRAIN_LEARNING_RATE` |
| Checkpoint and validation | every 100 steps | `TRAIN_CHECKPOINT_EVERY` |
| Run name | `banking77` | `TRAIN_RUN`; it names the checkpoint folder |

To change one for a run, set it in the shell first, for example `export TRAIN_STEPS=1200`.

## Step 1: Start the training job

```bash
scripts/finetune.sh train --account $A
```

**Expected output**, last line:

> `Follow it: scripts/finetune.sh logs train ...`

## Step 2: Follow it

```bash
scripts/finetune.sh logs train --account $A
```

**Example output**, shortened. Press Ctrl+C to stop following; the job carries on:

> `... | load_model: 583.25 GB loaded in 23.53s ...`<br>
> `... | Trainable parameters: 69,992,448`<br>
> `... | Trainable parameters percentage: 0.01%`<br>
> `... | step 0 | epoch 0 | loss 2.8513 | grad_norm 29.2998 | lr 1.15e-05 | mem 88.98 GiB | ...`<br>
> `... | step 100 | epoch 0 | loss 0.0916 | grad_norm 1.0136 | lr 1.00e-04 | mem 89.54 GiB | ...`<br>
> `... | [val] name "default" | step 99 | epoch 0 | loss 0.0610 | lr 1.00e-04 | num_label_tokens 4542`<br>
> `... | Saving checkpoint to /work/checkpoints/banking77/epoch_0_step_99`<br>
> `...`<br>
> `Training: 100%|██████████| 600/600 [1:10:40<00:00,  6.27s/step, loss=0.0361, lr=1.00e-04, tps=1539]`<br>
> `... | [val] name "default" | step 599 | epoch 1 | loss 0.0364 | lr 1.00e-04 | num_label_tokens 4542`<br>
> `... | Saving checkpoint to /work/checkpoints/banking77/epoch_1_step_599`

The first few steps take up to a minute each while the GPUs set up; later steps take about 6 seconds.

## Validation

| Check | Command | You should see |
|---|---|---|
| The job finished | `kubectl -n ergo-demo get job ergo-ft-train` | `Complete`, `1/1` |
| The adapters are in S3 | `aws s3 ls s3://$ERGO_WEIGHTS_BUCKET/ergo-finetune/checkpoints/banking77/ --recursive \| grep adapter_model` | six lines of 280,040,536 bytes, from `epoch_0_step_99` to `epoch_1_step_599` |
| The validation loss fell | the command below | a loss that falls and then levels off |

```bash
aws s3 cp s3://$ERGO_WEIGHTS_BUCKET/ergo-finetune/checkpoints/banking77/validation.jsonl - | python -c "
import json, sys
for line in sys.stdin:
    r = json.loads(line); print(r['step'], round(r['val_loss'], 4))"
```

**Example output:**

> `99 0.061`<br>
> `199 0.0576`<br>
> `299 0.0476`<br>
> `399 0.0422`<br>
> `499 0.0354`<br>
> `599 0.0364`

Then remove the finished job, which frees the GPUs:

```bash
scripts/finetune.sh stop train --account $A
```

## Reading the loss

- **The loss on a single step jumps around** (0.0039 on one step, 0.0531 on the next), because a step is only 16
  messages. Read the `[val]` lines: they are the average over the 500 validation messages, which the model never
  trains on.
- **Most of the learning is in the first 100 steps.** The loss starts at 2.85 and the validation loss is 0.061 at
  step 99. It then falls slowly to about 0.036 and stops falling between steps 499 and 599.
- **A low loss is not a score.** It says the model gives the right label a high probability. Chapter 9 measures
  how often its answer is right.

## What was created

| Item | Where |
|---|---|
| Six checkpoints: the adapter, the optimizer state and the position in the data | `s3://<bucket>/ergo-finetune/checkpoints/banking77/epoch_*_step_*/` and the node's disk |
| `training.jsonl`, `validation.jsonl` | the same folder: the loss at every step and at every validation pass |

## How it works

**The training command.** The job's main container runs one line:
`automodel /files/recipe.yaml --nproc-per-node 8`, followed by the settings from the table above as overrides.
`automodel` is NeMo AutoModel's command. It starts 8 processes, one for each GPU, loads the 4-bit weights, adds the
LoRA matrices and runs the training loop. This sample has no training code of its own: the recipe file says what to
train, and NeMo AutoModel does it.

**How the recipe reaches the pod.** `finetune.sh` passes `train/ergo_banking77_lora_mxfp4.yaml` to Helm, the chart
puts it in a ConfigMap, and the pod mounts that at `/files`. The data arrives as in chapter 6: an init container
copies it from S3 to `/work/data` on the node.

**What is trained.** The original weights stay frozen. For each attention and dense feed-forward layer, LoRA adds
two small matrices and trains only those. The 256 routed experts in each layer are left alone, which is what lets
chapter 9 merge the adapter back into the weights.

**What the loss is measured on.** Only the answer. A step holds about 9,300 tokens, nearly all of them the prompt
with its list of labels; about 140 are label tokens, and only those count toward the loss.

**Memory.** Each GPU used 89.5 GiB with 2 rows per GPU.

**If the pod fails.** The job replaces a failed pod up to twice, and NeMo AutoModel resumes from the last
checkpoint on the node's disk. The sidecar has already copied that checkpoint to S3.

## Training for longer

Running `train` again with a higher `TRAIN_STEPS` and the same `TRAIN_RUN` continues from the last checkpoint
instead of starting over:

```bash
export TRAIN_STEPS=1800       # three passes over the data
scripts/finetune.sh train --account $A
```

Here that resumed at step 600. [Chapter 9](09-merge-serve-and-compare.md) shows what the extra steps did to the
score. To start a separate run and keep this one, set a new `TRAIN_RUN` name.

## Troubleshooting

| What you see | Likely cause | Fix |
|---|---|---|
| The pod stays `Pending` | vLLM or another job still holds the GPUs | `scripts/finetune.sh status --account $A`, then `stop` what is left |
| `CUDA out of memory` | longer rows than this dataset's | `export TRAIN_ROWS_PER_GPU=1`, then run `train` again |
| The pod restarted once | a process or node fault | nothing: the job resumes from the last checkpoint |
| The validation loss doesn't fall in the first 200 steps | the learning rate is too low for your data | stop, set a new `TRAIN_RUN` and a higher `TRAIN_LEARNING_RATE`, train again |
| `train` starts at a step above 0 | an earlier run with the same `TRAIN_RUN` left checkpoints on the node | intended when you train for longer; otherwise set a new `TRAIN_RUN` |
