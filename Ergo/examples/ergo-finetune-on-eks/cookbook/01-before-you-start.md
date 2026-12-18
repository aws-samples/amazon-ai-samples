# 1. Before you start

next: [2. Choose the use case and prepare the data](02-choose-the-use-case-and-prepare-the-data.md)

This cookbook fine-tunes Amazon Ergo 1.0 on one task with LoRA, on Amazon EKS, and serves the result with vLLM. This
chapter covers the plan, where each part runs, the tools, and the shell variables that later chapters use.

It builds on the [Ergo on EKS inference sample](../../ergo-on-eks/README.md). That sample creates the cluster,
copies the weights to Amazon S3 and manages the GPU node. This sample adds the training, merge and serving jobs.

## The plan

| Chapter | What you do | Where it runs | Needs the GPU node |
|---|---|---|---|
| [2](02-choose-the-use-case-and-prepare-the-data.md) | Choose a task and prepare the data | your machine | no |
| [3](03-measure-the-baseline.md) | Score Ergo on the task before any training | your machine, calling Amazon Bedrock | no |
| [4](04-build-the-training-image.md) | Build the training image | one EC2 instance, about 2 hours | no |
| [5](05-prepare-the-cluster-and-the-jobs.md) | Put the weights in S3, create the cluster, test the jobs' access | your machine and the cluster | no |
| [6](06-reserve-the-gpu-node-and-warm-up.md) | Reserve the GPU node and run a 3-minute warm-up on it | the GPU node | yes |
| [7](07-score-the-original-model.md) | Score the original model: the "before" number | the GPU node | yes |
| [8](08-fine-tune.md) | Fine-tune | the GPU node | yes |
| [9](09-merge-serve-and-compare.md) | Merge the adapter, serve the fine-tuned model, score it and compare | the GPU node | yes |
| [10](10-clean-up.md) | Clean up | your machine | no |

Chapters 2 to 5 exist so that the reserved time is spent on training, not on fixing setup. Chapters 6 to 9 took
about 5 hours of GPU time here.

## Decisions to make first

| Decision | This cookbook uses | Why it matters |
|---|---|---|
| Model build | `Amazon-FMR/Ergo` (MXFP4, 4-bit, 626 GB) | The smallest build. It fits on one node with 8 GPUs. |
| Training method | LoRA on the attention and dense feed-forward layers | Those layers are stored as BF16, so the adapter can be merged into them and vLLM can serve the result. [Chapter 4](04-build-the-training-image.md) explains the choice. |
| Training code | [NVIDIA NeMo AutoModel](https://github.com/NVIDIA-NeMo/Automodel) at one pinned commit | It has a recipe for the 4-bit Ergo weights. |
| GPU instance | `p6-b200.48xlarge` (8 NVIDIA B200) | The instance type the NeMo recipe and the inference sample were measured on. |
| Region | `us-east-2` | The cluster, the weights bucket, the image and the GPU reservation must be in one Region. Pick a Region that has GPU reservations on offer; the inference sample's chapter 5 shows how to look. |

## Step 1: Install the tools

Install these on the machine you work from. A laptop is enough.

| Tool | Used for |
|---|---|
| `python3` (3.10 or later) | data preparation, scoring and the tests |
| `git` | gets this repository |
| `aws` (version 2) | every AWS call |
| `eksctl` | the cluster and the job's IAM role. It must support Kubernetes 1.35; this cookbook used 0.234.0 |
| `kubectl` | talks to the cluster |
| `helm` | installs the jobs |
| `envsubst`, `jq`, `curl` | used by the scripts |
| `kubeconform` | validates the rendered cluster and jobs in the two dry runs in chapter 5 |

## Step 2: Check your AWS permissions

Your IAM identity needs what the inference sample's
[chapter 1](../../ergo-on-eks/cookbook/01-before-you-start.md) lists: EKS, EC2 and VPC, IAM roles, CloudFormation,
one S3 bucket and Amazon ECR. This sample adds one ECR repository for the training image and one IAM role for the
jobs.

Check which account your credentials point at:

```bash
aws sts get-caller-identity --query Account --output text
```

## Step 3: Clone the repository

```bash
git clone https://github.com/aws-samples/amazon-ai-samples.git
cd amazon-ai-samples/Ergo/examples/ergo-finetune-on-eks
```

## Step 4: Set the shell variables

Replace `us-east-2` with your Region and `<your-12-digit-account-id>` with your account ID, then run:

```bash
export AWS_REGION=us-east-2
export A=<your-12-digit-account-id>   # passed to every script as --account $A
# export AWS_PROFILE=<your-profile>   # if you do not use the default credentials
```

Chapter 5 adds `ERGO_WEIGHTS_BUCKET` when you have a bucket. Other settings have defaults in
[`config.env`](../config.env): the cluster name, the namespace, the number of training steps and the learning rate.

## Validation

```bash
for t in python3 git aws eksctl kubectl helm envsubst jq curl kubeconform; do command -v $t >/dev/null && echo "ok  $t" || echo "MISSING  $t"; done
[ "$(aws sts get-caller-identity --query Account --output text)" = "$A" ] && echo "account matches" || echo "WRONG ACCOUNT"
```

**Expected output**:

> `ok  python3`<br>
> `ok  git`<br>
> `ok  aws`<br>
> `ok  eksctl`<br>
> `ok  kubectl`<br>
> `ok  helm`<br>
> `ok  envsubst`<br>
> `ok  jq`<br>
> `ok  curl`<br>
> `ok  kubeconform`<br>
> `account matches`

Fix any `MISSING` line or `WRONG ACCOUNT` before you go on.

## Good to know

- **Read the [Amazon Ergo Open-Weights License](https://huggingface.co/Amazon-FMR/Ergo/blob/main/LICENSE.md)**
  before you copy or change the weights. It includes an Acceptable Use Policy. Also check the licenses of NeMo
  AutoModel, vLLM and the dataset in chapter 2.
- **Nothing here is exposed to the internet.** The nodes are in private subnets, and you reach the model from your
  machine through `kubectl port-forward`.
- **A GPU reservation is paid up front and can't be cancelled.** Do chapters 2 to 5 first. Each one ends with a
  check that tells you whether the next step is safe to start.
- **What to expect.** In this cookbook's run, fine-tuning raised the share of correct labels from 82.6% to about 93%
  on 3,080 test messages, with answers of 6 tokens where the original model writes 132.
  [Chapter 9](09-merge-serve-and-compare.md) has the details.
