# 1. Before you start

[Home](../README.md) · next: [2. Copy the weights to S3](02-copy-the-weights-to-s3.md)

A machine with the right tools, an AWS identity that can create the resources, and one block of shell variables that every later
chapter uses.

## Decisions to make first

| Decision | This cookbook uses | Why it matters |
|---|---|---|
| Region | `us-east-2` | The cluster, the weights bucket and the Capacity Block must all be in the same region. Pick the region where GPU blocks are on offer (chapter 5 shows how to look). |
| GPU instance | `p6-b200.48xlarge` (8 x B200, 1,440 GB GPU memory) | Ergo's weights are 626 GB and must fit in the GPU memory of one node, with room left for conversations. `p5en.48xlarge` (8 x H200, 1,128 GB) has enough GPU memory; the measurements in this cookbook do not cover it. `p5.48xlarge` (8 x H100, 640 GB) does not fit. |
| Model build | `Amazon-FMR/Ergo` (MXFP4, 4-bit, 626 GB) | The 8-bit and 16-bit builds are 1,167 GB and 2,216 GB and do not fit on one node. |

## Step 1: Install the tools

Install on the machine you will work from (a laptop is fine; nothing heavy runs on it):

| Tool | Used for |
|---|---|
| `aws` (version 2) | every AWS call |
| `eksctl` | creates the cluster and node groups |
| `kubectl` | talks to the cluster |
| `helm` | installs vLLM and the dashboards |
| `jq`, `curl`, `envsubst`, `python3` | used by the scripts |
| `uv` | only for the coding-agent test in chapter 7 |
| `kubeconform` | only for `scripts/deploy.sh --dry-run` |
| `crane` | only for copying the vLLM image to your registry in chapter 5 (`docker` works too) |

Each tool's own site has install instructions for Linux, macOS and Windows. On macOS, Homebrew has all of them.

## Step 2: Check your AWS permissions

Your IAM identity needs to create and delete: EKS clusters and node groups, EC2 and VPC resources, IAM roles, CloudFormation stacks
(eksctl uses CloudFormation), Auto Scaling scheduled actions, an S3 bucket, and an ECR repository. To buy the Capacity Block it needs
`ec2:PurchaseCapacityBlock`.

Check which account your credentials point at before anything else:

```bash
aws sts get-caller-identity --query Account --output text
```

## Step 3: Check VPC Block Public Access

Some accounts block direct internet traffic for instances. The cluster in this cookbook already puts nodes in private subnets behind one
NAT gateway, which works with that setting. Have a look so that a surprise later has an explanation. Replace `<your-region>` with your Region, for example `us-east-2`, then run:

```bash
aws ec2 describe-vpc-block-public-access-options --region <your-region>
```

## Step 4: Clone the repository

Clone the repository and change into this sample's folder:

```bash
git clone https://github.com/aws-samples/amazon-ai-samples.git
cd amazon-ai-samples/Ergo/examples/ergo-on-eks
```

## Step 5: Set the shell variables

Later chapters add four more variables when you have a bucket and a Capacity Block. Replace `us-east-2` with your Region and `<your-12-digit-account-id>` with your account id, then run:

```bash
export AWS_REGION=us-east-2          # your region; the same default is in config.env
export A=<your-12-digit-account-id>  # passed to every script as --account $A
# export AWS_PROFILE=<your-profile>  # if you do not use the default credentials
```

> **Use one region everywhere.** `AWS_REGION` must be the region of your Capacity Block, your EKS cluster and your S3 weights
> bucket. Capacity Block offers are per region and per Availability Zone, so a script that looks in another region finds no
> offers. Set the region once, in [`config.env`](../config.env) (default `us-east-2`). Every script reads that file. If
> `AWS_REGION` is already exported in your shell, that value wins over `config.env`. `scripts/gpu-nodegroup.sh` prints the
> region it uses on its first line.

Other settings (cluster name `ergo-on-eks`, namespace `ergo-demo`, node sizes, Kubernetes 1.35) have defaults in
[`config.env`](../config.env). You can leave them as they are.

## Validation

Run both checks:

```bash
for t in aws eksctl kubectl helm jq curl envsubst python3; do command -v $t >/dev/null && echo "ok  $t" || echo "MISSING  $t"; done
[ "$(aws sts get-caller-identity --query Account --output text)" = "$A" ] && echo "account matches" || echo "WRONG ACCOUNT"
```

**Expected output**:

> `ok  aws`<br>
> `ok  eksctl`<br>
> `ok  kubectl`<br>
> `ok  helm`<br>
> `ok  jq`<br>
> `ok  curl`<br>
> `ok  envsubst`<br>
> `ok  python3`<br>
> `account matches`

Any `MISSING` line, or `WRONG ACCOUNT`, has to be fixed before you go on.

## Good to know

- **Nothing here is exposed to the internet.** Every service is internal to the cluster, and you reach it from your machine through
  `kubectl port-forward` bound to `127.0.0.1`.
- **Read the [Amazon Ergo Open-Weights License](https://huggingface.co/Amazon-FMR/Ergo/blob/main/LICENSE.md)** before you copy the weights. It is `LICENSE.md` in the
  model's Hugging Face repository and includes an Acceptable Use Policy. Also check the
  licenses of vLLM and, if you run the coding-agent test, Codex CLI and the SWE-bench Verified dataset.
- **Plan your GPU window before you buy.** The tests in chapter 7 take under 2 hours; a Capacity Block is at least 24. Decide what else
  you want to run on it.
