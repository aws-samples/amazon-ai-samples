# 8. Fine-tune

previous: [7. Score the original model](07-score-the-original-model.md) · next: [9. Merge, serve and compare](09-merge-serve-and-compare.md)

This chapter trains a LoRA adapter on the 9,497 training messages, on the full Ergo weights across the node's 8
GPUs. It is supervised fine-tuning: each training example is a message with its correct label, and the model is
trained to write that label. The result is a 280 MB adapter in Amazon S3. The original weights are not changed.

## Time and cost

- About 3 hours 30 minutes of GPU time for 1,800 steps, which is three passes over the data. A step takes 6.1
  seconds; loading the model, the validation passes and the checkpoints add the rest.
- This cookbook's run was done in two parts: 600 steps in 1 hour 14 minutes, then 1,200 more in 2 hours 14
  minutes. The outputs below come from both parts.
- Checkpoints in S3: about 860 MB each. Under $1 a month.

## Before you start

- [Chapter 7](07-score-the-original-model.md) is done and vLLM is stopped. Training needs all 8 GPUs.
- If the warm-up in chapter 6 needed `TRAIN_EXTRA_ARGS`, it is still set.
- In a new terminal, set `A`, `AWS_REGION` and `ERGO_WEIGHTS_BUCKET` again, and run
  `export KUBECONFIG=$PWD/../ergo-on-eks/.kubeconfig` so that `kubectl` talks to this cluster.

## What you are about to run

| Setting | Value | Where it lives |
|---|---|---|
| Method | LoRA, rank 16, alpha 32, on the attention and dense feed-forward layers | [`train/ergo_banking77_lora_mxfp4.yaml`](../train/ergo_banking77_lora_mxfp4.yaml), `peft` |
| Trainable parameters | 69,992,448, which is 0.01% of the model | printed when training starts |
| Rows per step | 16: 2 on each of 8 GPUs | `TRAIN_ROWS_PER_GPU` in [`config.env`](../config.env) |
| Steps | 1,800. One pass over the 9,497 rows is about 600 steps | `TRAIN_STEPS` |
| Learning rate | 0.0001 with AdamW, after a short ramp-up | `TRAIN_LEARNING_RATE` |
| Checkpoint and validation | every 300 steps | `TRAIN_CHECKPOINT_EVERY` |
| Run name | `banking77` | `TRAIN_RUN`; it names the checkpoint folder |

The recipe file is named after Banking77, but nothing in it depends on the task: the data files, the number of
steps and the run name are passed in when the job starts. The
[second use case](second-use-case-function-calling.md) uses the same file.

To change one for a run, set it in the shell first, for example `export TRAIN_STEPS=600` for a run of 74 minutes.
[Chapter 9](09-merge-serve-and-compare.md) shows the score after one, two and three passes.

## Step 1: Start the training job

```bash
scripts/finetune.sh train --account $A
```

**Expected output**, last line:

> `Follow it: scripts/finetune.sh logs train ...`

## Step 2: Follow it

The pod spends a minute or two in its init containers first. When `scripts/finetune.sh status --account $A` shows
it `Running`:

```bash
scripts/finetune.sh logs train --account $A
```

**Example output**, shortened. Press Ctrl+C to stop following; the job carries on:

> `... | load_model: 583.25 GB loaded in 23.53s ...`<br>
> `... | Trainable parameters: 69,992,448`<br>
> `... | Trainable parameters percentage: 0.01%`<br>
> `... | step 0 | epoch 0 | loss 2.8513 | grad_norm 29.2998 | lr 1.15e-05 | mem 88.98 GiB | ...`<br>
> `... | step 300 | epoch 0 | loss 0.0322 | grad_norm 0.6713 | lr 1.00e-04 | mem 89.54 GiB | ...`<br>
> `... | [val] name "default" | step 299 | epoch 0 | loss 0.0476 | lr 1.00e-04 | ...`<br>
> `... | Saving checkpoint to /work/checkpoints/banking77/epoch_0_step_299`<br>
> `...`<br>
> `Training: 100%|██████████| 1800/1800 [2:10:54<00:00,  6.12s/step, loss=0.0034, lr=1.00e-04, tps=1539]`<br>
> `... | [val] name "default" | step 1799 | epoch 3 | loss 0.0384 | lr 1.00e-04 | ...`<br>
> `... | Saving checkpoint to /work/checkpoints/banking77/epoch_3_step_1799`

The first few steps take up to a minute each while the GPUs set up; later steps take about 6 seconds. You will
also see a `TRITON_DEFAULT_FP_FUSION is unset` warning, 8 times, at each validation pass. It is harmless.

## Validation

| Check | Command | You should see |
|---|---|---|
| The job finished | `kubectl -n ergo-demo get job ergo-ft-train` | `Complete`, `1/1` |
| The adapters are in S3 | `aws s3 ls s3://$ERGO_WEIGHTS_BUCKET/ergo-finetune/checkpoints/banking77/ --recursive \| grep adapter_model` | one line of 280,040,536 bytes for each checkpoint, the last one `epoch_3_step_1799` |
| The validation loss fell | the command below | a loss that falls and then levels off |

```bash
aws s3 cp s3://$ERGO_WEIGHTS_BUCKET/ergo-finetune/checkpoints/banking77/validation.jsonl - | python -c "
import json, sys
for line in sys.stdin:
    r = json.loads(line); print(r['step'], round(r['val_loss'], 4))"
```

**Example output** from this cookbook's run, which validated every 100 steps in its first part:

> `99 0.061`<br>
> `199 0.0576`<br>
> `299 0.0476`<br>
> `399 0.0422`<br>
> `499 0.0354`<br>
> `599 0.0364`<br>
> `899 0.0353`<br>
> `1199 0.0337`<br>
> `1499 0.0373`<br>
> `1799 0.0384`

Then remove the finished job, which frees the GPUs:

```bash
scripts/finetune.sh stop train --account $A
```

## Reading the loss

- **The loss on a single step jumps around** (0.0024 on one step, 0.0603 on another), because a step is only 16
  messages. Read the `[val]` lines: they are the average over the 500 validation messages, which the model never
  trains on.
- **Most of the learning is in the first 100 steps.** The loss starts at 2.85 and the validation loss is 0.061 at
  step 99.
- **The validation loss is lowest after two passes** (0.0337 at step 1,199) and rises a little in the third.
- **A low loss is not a score.** Here the model with the lowest validation loss is not the one with the best
  score: chapter 9 measures 91.6% after two passes and 93.0% after three. Decide with the score, not the loss.

## What was created

| Item | Where |
|---|---|
| Checkpoints: the adapter, the optimizer state and the position in the data | `s3://<bucket>/ergo-finetune/checkpoints/banking77/epoch_*_step_*/` and the node's disk |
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

**What the model learns to write.** The training answers hold a label and no thinking. The model therefore
learns to answer directly, which decides how you should serve it; see chapter 9.

**What the loss is measured on.** Only the answer. A step holds about 9,300 tokens, nearly all of them the prompt
with its list of labels; about 140 are label tokens, and only those count toward the loss.

**Memory.** Each GPU used 89.5 GiB with 2 rows per GPU.

**If the pod fails.** The job replaces a failed pod up to twice, and NeMo AutoModel resumes from the last
checkpoint on the node's disk. The sidecar has already copied that checkpoint to S3.

## Training in parts

Running `train` again with a higher `TRAIN_STEPS` and the same `TRAIN_RUN` continues from the last checkpoint
instead of starting over. This cookbook's run did that:

```bash
export TRAIN_STEPS=600  TRAIN_CHECKPOINT_EVERY=100
scripts/finetune.sh train --account $A        # ... wait, score it (chapter 9), then:
export TRAIN_STEPS=1800 TRAIN_CHECKPOINT_EVERY=300
scripts/finetune.sh train --account $A        # resumed at step 600
```

Use this to look at a first result after 74 minutes and then decide whether to go on. To start a separate run and
keep this one, set a new `TRAIN_RUN` name.

## Troubleshooting

| What you see | Likely cause | Fix |
|---|---|---|
| The pod stays `Pending` | vLLM or another job still holds the GPUs | `scripts/finetune.sh status --account $A`, then `stop` what is left |
| `CUDA out of memory` | longer rows than this dataset's | `export TRAIN_ROWS_PER_GPU=1`, then run `train` again |
| The pod restarted once | a process or node fault | nothing: the job resumes from the last checkpoint |
| The validation loss doesn't fall in the first 300 steps | the learning rate is too low for your data | stop, set a new `TRAIN_RUN` and a higher `TRAIN_LEARNING_RATE`, train again |
| `train` starts at a step above 0 | an earlier run with the same `TRAIN_RUN` left checkpoints on the node | intended when you train in parts; otherwise set a new `TRAIN_RUN` |
| The block ends before training does | the run is longer than the time left | the adapters saved so far are in S3 and can be merged and served on another day. A new node doesn't have the checkpoints on its disk, so `train` there starts from step 0; restoring them from S3 first was not tried here |
