# 6. Reserve the GPU node and warm up

previous: [5. Prepare the cluster and the jobs](05-prepare-the-cluster-and-the-jobs.md) · next: [7. Score the original model](07-score-the-original-model.md)

This chapter gets the 8-GPU node and runs a short warm-up job on it. The warm-up copies the weights to the node,
pulls the training image and trains a small stand-in model for 40 steps. When it passes, the node, the image, the
GPU-to-GPU links and the checkpoint copy to Amazon S3 all work, and the weights are in place for every later
chapter.

## Time and cost

- Buying the reservation and creating the node group: about 20 minutes, any time before the reservation starts.
- On the node: about 30 minutes. 2 minutes for the node to join, 18 minutes to copy the weights from S3, 3 minutes
  to pull the image and 3 minutes for the 40 steps.
- The reservation is the main cost of this cookbook. It is paid up front and can't be cancelled or refunded. In
  us-east-2 in December 2026, a block of 18 hours cost $2,080 and a 24-hour block cost $2,728 for one
  `p6-b200.48xlarge`. Prices change; the offer shows the price before you buy.

Chapters 6 to 9 used about 5 hours of GPU time here, 3 hours 30 minutes of it for training. Buy the shortest
block on offer that leaves room for a second attempt.

## Before you start

- [Chapter 5](05-prepare-the-cluster-and-the-jobs.md) passes all five checks in its Validation table.
- `AWS_REGION`, `A` and `ERGO_WEIGHTS_BUCKET` are set in your shell.

## Step 1: Buy a Capacity Block

Follow steps 1 to 3 of the inference sample's
[chapter 5](../../ergo-on-eks/cookbook/05-reserve-gpu-capacity.md): pick the instance, find an offer, buy it. Use
`p6-b200.48xlarge`. That chapter's step 3 ends with two values. Set them, and a larger disk than the inference
sample's default:

```bash
export GPU_CAPACITY_RESERVATION_ID=<cr-id>
export GPU_AZ=<availability-zone>
export GPU_ROOT_VOLUME_GB=2000
```

The node needs 2,000 GB because it holds two copies of the weights, the original and the fine-tuned one (626 GB
each), and two large container images.

## Step 2: Copy the vLLM image to your own registry (optional, recommended)

Follow step 4 of the same chapter. It ends with `GPU_VLLM_IMAGE_REPO` set. This sample's script reads the same
variable, so chapters 7 and 9 pull vLLM from your Amazon ECR and not from Docker Hub.

## Step 3: Create the GPU node group at 0 nodes

```bash
cd ../ergo-on-eks
scripts/gpu-nodegroup.sh dry-run --account $A     # creates nothing
scripts/gpu-nodegroup.sh create --account $A      # asks for confirmation
cd ../ergo-finetune-on-eks
```

**Expected output**, last line:

> `GPU node group created at 0 nodes. When the block window opens: scripts/gpu-nodegroup.sh scale 1 ...`

Don't run that sample's `arm` command. It also installs the inference sample's vLLM, which would take the 8 GPUs
that the jobs in this cookbook need.

## Step 4: Start the node when the block starts

A Capacity Block has a fixed start time. At or after that time:

```bash
(cd ../ergo-on-eks && scripts/gpu-nodegroup.sh scale 1 --account $A)
export KUBECONFIG=$PWD/../ergo-on-eks/.kubeconfig
kubectl get nodes -l workload=accelerator \
  -o custom-columns='NAME:.metadata.name,STATUS:.status.conditions[-1].type,GPUS:.status.allocatable.nvidia\.com/gpu'
```

The node joined the cluster 2 minutes after the node group was set to 1 here. You should see one node with `Ready`
and `8` GPUs.

## Step 5: Run the warm-up

```bash
scripts/finetune.sh warmup --account $A
scripts/finetune.sh status --account $A
```

For the first 20 minutes the pod shows `Init:0/4`. That is expected: it is copying the 626 GB of weights from S3 to
the node's disk, which took 17 minutes 51 seconds here. Later jobs find the weights on the disk and skip the copy.

When the pod shows `Running`, follow the training:

```bash
scripts/finetune.sh logs warmup --account $A
```

**Example output**, shortened (press Ctrl+C when you see the last line):

> `... | Trainable parameters: 258,048`<br>
> `... | step 0 | epoch 0 | loss 13.4026 | grad_norm 2.0489 | lr 3.25e-05 | ...`<br>
> `... | [val] name "default" | step 19 | epoch 0 | loss 12.7499 | lr 1.00e-04 | ...`<br>
> `... | [val] name "default" | step 39 | epoch 0 | loss 11.8934 | lr 1.00e-04 | ...`<br>
> `... | Saving checkpoint to /work/checkpoints/warmup/epoch_0_step_39`

The stand-in model has random weights, so a loss near 12 is normal. What matters is that it falls.

## Validation

The chapter is done when all of these are true:

| Check | Command | You should see |
|---|---|---|
| The job finished | `kubectl -n ergo-demo get job ergo-ft-warmup` | `Complete`, `1/1` |
| The loss fell | the `[val]` lines above | the second loss below the first |
| The checkpoints reached S3 | `aws s3 ls s3://$ERGO_WEIGHTS_BUCKET/ergo-finetune/checkpoints/warmup/ --recursive \| grep adapter_model` | two lines, one for `epoch_0_step_19` and one for `epoch_0_step_39` |

Then remove the warm-up job:

```bash
scripts/finetune.sh stop warmup --account $A
```

## What was created

| Resource | Name | Notes |
|---|---|---|
| Capacity Block | your reservation ID | paid up front |
| GPU node group and one node | `gpu` | by the inference sample's script; 2,000 GB disk |
| The weights on the node | `/var/lib/ergo-weights` | 626 GB; stays until the node goes |
| Objects in your bucket | `ergo-finetune/checkpoints/warmup/` | a few MB; safe to delete |

## How it works

**What the pod does before training.** The training job has three init containers and one sidecar, which is why the
status counts to 4:

| Container | What it does | Time here |
|---|---|---|
| `fetch-weights` | copies `s3://<bucket>/ergo-mxfp4/` to `/var/lib/ergo-weights` on the node; skips files that are already there | 17 min 51 s the first time |
| `fetch-data` | copies the training and validation files from `s3://<bucket>/ergo-finetune/data/` | seconds |
| `make-tiny` | warm-up only: builds the small stand-in model from Ergo's config and tokenizer | seconds |
| `sync-checkpoints` | runs next to training and copies new checkpoints to S3 every 5 minutes, and once more when training ends | |

**Why a warm-up.** A training run on the full model takes hours. The warm-up runs the same image, the same
recipe and the same copy steps on a model that is about 4,000 times smaller, so a broken node, a missing permission or a
GPU communication fault shows in 3 minutes. It also checks the recipe's `hybridep` setting, the way tokens move
between the 8 GPUs, on this GPU type.

**The end of the block.** Every Capacity Block ends at 11:30 UTC. Amazon EKS sets the node group to 0 nodes 40
minutes before that, and everything on the node's disk goes with it. Anything you want to keep must be in S3 by
then; the training job does that for checkpoints.

## Troubleshooting

| What you see | Likely cause | Fix |
|---|---|---|
| The node doesn't join after `scale 1` | the block hasn't started yet | check the start time: `aws ec2 describe-capacity-reservations --capacity-reservation-ids $GPU_CAPACITY_RESERVATION_ID --query 'CapacityReservations[0].[StartDate,State]'` |
| The warm-up pod stays `Pending` | the node isn't ready, or another workload holds the 8 GPUs | `kubectl -n ergo-demo describe pod -l job-name=ergo-ft-warmup`; remove the inference sample's `ergo-gpu` release if it is installed |
| The pod shows `Init:0/4` for 20 minutes | the weights copy | wait; see step 5 |
| `fetch-weights` fails with `AccessDenied` | the job's role doesn't match the bucket or prefix | run chapter 5's `prep-check` again |
| Training stops at step 0 with an error that names `hybridep` or `cudaIpc` | the GPUs can't share memory the way the recipe's dispatcher needs | `export TRAIN_EXTRA_ARGS=--model.backend.dispatcher,torch`, then run `warmup` again. Keep the variable set for chapter 8 |
| `kubectl` answers `Unauthorized` after some hours | your AWS sign-in expired | sign in again. Jobs on the cluster keep running meanwhile |
