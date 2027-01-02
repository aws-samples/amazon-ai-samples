# 5. Prepare the cluster and the jobs

previous: [4. Build the training image](04-build-the-training-image.md) · next: [6. Reserve the GPU node and warm up](06-reserve-the-gpu-node-and-warm-up.md)

This chapter gets everything in place for the reserved GPU day, and tests as much of it as possible without a GPU:
the weights in Amazon S3, the EKS cluster, the access the jobs have, and the training job's copy and checkpoint
steps. At the end, the only untested part is the one that needs the 8 GPUs.

The cluster and the weights come from the [Ergo on EKS inference sample](../../ergo-on-eks/README.md). If you have
already run its chapters 2 and 3 in this Region, set `ERGO_WEIGHTS_BUCKET` as at the end of step 2, then go to
step 3.

## Time and cost

- About 1 hour, most of it waiting.
- The weights copy: one `c6in.4xlarge` for under 30 minutes, under $1. Storing 583 GiB in S3 Standard is about $14
  a month.
- The cluster: about $0.36 an hour until you delete it (the inference sample's
  [chapter 3](../../ergo-on-eks/cookbook/03-create-the-eks-cluster.md) has the breakdown).
- No GPU.

## Before you start

- [Chapter 1](01-before-you-start.md): tools installed, `AWS_REGION` and `A` set.
- [Chapter 2](02-choose-the-use-case-and-prepare-the-data.md): `data/prepared/train.jsonl` and `validation.jsonl`
  exist.
- [Chapter 4](04-build-the-training-image.md): the training image is in Amazon ECR in this Region as
  `ergo-finetune:nemo-6f989ad`.

## Step 1: Create the cluster

Run the inference sample's deploy script from its folder. It creates a VPC with private subnets and one NAT gateway,
the EKS cluster, one small CPU node and a CPU stand-in model. It took 15 minutes here:

```bash
cd ../ergo-on-eks
scripts/deploy.sh --account $A --dry-run     # creates nothing; shows what would be created
scripts/deploy.sh --account $A
cd ../ergo-finetune-on-eks
```

**Expected output**, last line:

> `Deployed. Next: scripts/smoke.sh   (teardown when done: scripts/teardown.sh)`

This sample's scripts use the kubeconfig that script wrote, `../ergo-on-eks/.kubeconfig`. To use `kubectl` yourself:

```bash
export KUBECONFIG=$PWD/../ergo-on-eks/.kubeconfig
kubectl get nodes
```

## Step 2: Copy the weights to S3

Follow the inference sample's
[chapter 2](../../ergo-on-eks/cookbook/02-copy-the-weights-to-s3.md): create a private bucket, start a temporary
instance, download `Amazon-FMR/Ergo` from Hugging Face and upload it to `s3://<bucket>/ergo-mxfp4/`.

That chapter starts the instance in your default VPC. If your account uses
[VPC Block Public Access](https://docs.aws.amazon.com/vpc/latest/userguide/security-vpc-bpa.html), an instance there
has no internet access. Start it in a private subnet of the cluster's VPC instead, which is why this chapter creates
the cluster first. These two lines find the VPC and a private subnet; pass them to that chapter's
`create-security-group --vpc-id` and `run-instances --subnet-id`:

```bash
VPC=$(aws eks describe-cluster --name ergo-slim --query cluster.resourcesVpcConfig.vpcId --output text)
SUBNET=$(aws ec2 describe-subnets --filters Name=vpc-id,Values=$VPC 'Name=tag:Name,Values=*SubnetPrivate*' \
  --query 'Subnets[0].SubnetId' --output text)
```

Measured here, in a private subnet behind the NAT gateway: 9 minutes 52 seconds to download and 13 minutes to
upload.

Then set the bucket name. Every later command needs it:

```bash
export ERGO_WEIGHTS_BUCKET=<your-bucket-name>
aws s3 ls s3://$ERGO_WEIGHTS_BUCKET/ergo-mxfp4/ --recursive --summarize --human-readable | tail -n 2
```

**Expected output**:

> `Total Objects: 80`<br>
> `   Total Size: 583.1 GiB`

583.1 GiB is the same amount as 626 GB. Delete the copy instance, its role and its security group when the numbers
match; that chapter's last step does it.

## Step 3: Check that the jobs render

`scripts/finetune.sh` installs one Helm chart, [`training/chart`](../training/chart), as one of three workloads:
a training job, a merge job, or vLLM. `dry-run` renders all of them and validates them. It creates nothing:

```bash
scripts/finetune.sh dry-run --account $A
```

**Expected output**, with `kubeconform` installed:

> `== warmup`<br>
> `Summary: 2 resources found parsing stdin - Valid: 2, Invalid: 0, Errors: 0, Skipped: 0`<br>
> `== train`<br>
> `Summary: 2 resources found parsing stdin - Valid: 2, Invalid: 0, Errors: 0, Skipped: 0`<br>
> `== merge`<br>
> `Summary: 2 resources found parsing stdin - Valid: 2, Invalid: 0, Errors: 0, Skipped: 0`<br>
> `== serve-original`<br>
> `Summary: 2 resources found parsing stdin - Valid: 2, Invalid: 0, Errors: 0, Skipped: 0`<br>
> `== serve-merged`<br>
> `Summary: 2 resources found parsing stdin - Valid: 2, Invalid: 0, Errors: 0, Skipped: 0`

## Step 4: Give the jobs their AWS access and upload the data

```bash
scripts/finetune.sh prep --account $A
```

It does three things, in about 2 minutes:

- installs the EKS Pod Identity Agent add-on if the cluster does not have it;
- creates the service account `ergo-finetune` with an IAM role from
  [`infra/eksctl-finetune.yaml`](../infra/eksctl-finetune.yaml);
- uploads `data/prepared/train.jsonl` and `validation.jsonl` to `s3://<bucket>/ergo-finetune/data/`.

**Expected output**, last lines:

> `created pod identity association for service account "ergo-finetune" in namespace "ergo-demo"`<br>
> `all tasks were completed successfully`<br>
> `2026-12-15 10:04:53   20014162 train.jsonl`<br>
> `2026-12-15 10:04:56    1054628 validation.jsonl`

The role can do three things in the bucket and nothing else in your account:

| Prefix | Read | Write | Used for |
|---|---|---|---|
| `ergo-mxfp4/` | yes | no | the original weights |
| `ergo-finetune/` | yes | yes | the data going in, the checkpoints coming out |
| anything else | no | no | |

## Step 5: Test that access from a pod

`prep-check` runs a short pod as that service account and tries each of those:

```bash
scripts/finetune.sh prep-check --account $A
```

**Expected output**:

> `pod/ergo-ft-access-check created`<br>
> `pod/ergo-ft-access-check condition met`<br>
> `{`<br>
> `  "architectures": [`<br>
> `    "ErgoForCausalLM"`<br>
> `  ],`<br>
> `  "bos_tok`<br>
> `2026-12-15 15:04:53   20014162 train.jsonl`<br>
> `2026-12-15 15:04:56    1054628 validation.jsonl`<br>
> `ok`<br>
> `OK: can write to the work prefix`<br>
> `OK: cannot write to the weights prefix`<br>
> `OK: cannot list outside the two prefixes`

The first lines are the start of the model's `config.json`, read from S3 by the pod. A `FAIL:` line means the role
allows more than it should.

## Validation

The chapter is done when all of these are true:

| Check | Command | You should see |
|---|---|---|
| The weights are complete | the `aws s3 ls ... --summarize` command in step 2 | 80 objects, 583.1 GiB |
| The cluster answers | `kubectl get nodes` | one node, `Ready` |
| The image is in ECR | `aws ecr describe-images --repository-name ergo-finetune --query 'imageDetails[].imageTags'` | `nemo-6f989ad` |
| The jobs render | `scripts/finetune.sh dry-run --account $A` | five times `Invalid: 0` |
| The jobs have the right access | `scripts/finetune.sh prep-check --account $A` | three `OK:` lines, no `FAIL:` |

## What was created

| Resource | Name | Notes |
|---|---|---|
| EKS cluster, VPC, NAT gateway, CPU node | `ergo-slim` | by the inference sample; about $0.36 an hour |
| Objects in your bucket | `ergo-mxfp4/` (80 objects), `ergo-finetune/data/` (2 objects) | |
| EKS add-on | `eks-pod-identity-agent` | no charge |
| IAM role | `ergo-slim-ergo-finetune` | used only by pods that run as the service account |
| Service account | `ergo-demo/ergo-finetune` | |

## How it works

### One chart, three workloads

| Command | Workload | What runs on the GPU node |
|---|---|---|
| `finetune.sh warmup` | training job on the small stand-in model | 40 steps; a short check that the node, the image and the checkpoint copy work |
| `finetune.sh train` | training job on the full model | the recipe [`train/ergo_banking77_lora_mxfp4.yaml`](../train/ergo_banking77_lora_mxfp4.yaml), `TRAIN_STEPS` steps |
| `finetune.sh merge` | merge job | `merge_adapter.py` writes a second copy of the weights with the adapter merged in |
| `finetune.sh serve-original`, `serve-merged` | vLLM | the model behind an OpenAI-compatible API inside the cluster |

Training and serving each use all 8 GPUs, so only one runs at a time. `finetune.sh stop <name>` removes one.

### The training job

```text
S3: ergo-mxfp4/        ──► fetch-weights  ──► /var/lib/ergo-weights on the node  (read-only for training)
S3: ergo-finetune/data ──► fetch-data     ──► /var/lib/ergo-finetune/data
                                              /var/lib/ergo-finetune/checkpoints/<run>  ◄── train (8 GPUs)
S3: ergo-finetune/checkpoints/<run>  ◄── sync-checkpoints, every 5 minutes and once more at the end
```

- **The two folders are on the node's disk**, not in the pod. A restarted job finds the weights already there, and
  NeMo AutoModel resumes from the last checkpoint in the folder. The job retries twice on its own.
- **`sync-checkpoints` is a sidecar container.** It starts before training and stops after it, and copies each new
  checkpoint to S3. An adapter that exists only on the node is lost when the reservation ends.
- **The weights folder is the one the inference sample's chart uses**, so the two samples share one copy on a node.

### Tested here without a GPU

The training job ran on the CPU node with one change: a short script in place of the GPU container, which wrote two
checkpoint folders the way NeMo AutoModel does. Both copy steps ran with the job's own access, the weights mount was
read-only, and the sidecar copied both checkpoints to S3, including a file written just before the container
exited.

Not tested until the GPU node exists: pulling the 16.9 GB training image onto a node (the CPU node's disk is too
small for it), and the training, merge and serving containers themselves. The warm-up in
[chapter 6](06-reserve-the-gpu-node-and-warm-up.md) tests the first two in a few minutes.

## Troubleshooting

| What you see | Likely cause | Fix |
|---|---|---|
| `prep` stops with `the "eks-pod-identity-agent" addon must be installed` | an older copy of the script on a new cluster | run `eksctl create addon --cluster ergo-slim --name eks-pod-identity-agent`, then `prep` again |
| `eksctl` rejects Kubernetes 1.35 | an old `eksctl` | install a current release; this cookbook used 0.234.0 |
| `No kubeconfig at ../ergo-on-eks/.kubeconfig` | the cluster was created another way | set `KUBECONFIG` to your cluster's kubeconfig |
| `data/prepared/train.jsonl is missing` | chapter 2 not run in this folder | run chapter 2, step 2 |
| `prep-check` prints `AccessDenied` on the first line | the weights are under another prefix, or `ERGO_WEIGHTS_BUCKET` is another bucket | set `ERGO_WEIGHTS_BUCKET` and `ERGO_WEIGHTS_PREFIX` to where step 2 put them, run `prep` again |
| `prep-check` prints a `FAIL:` line | the role was changed by hand | delete the pod identity association and run `prep` again |
| The copy instance never appears in Systems Manager | VPC Block Public Access, and the instance is in a public subnet | use a private subnet of the cluster's VPC, as in step 2 |
| `Credentials resolve to account ..., but --account is ...` | your shell points at another account | fix `AWS_PROFILE` or `A` |
