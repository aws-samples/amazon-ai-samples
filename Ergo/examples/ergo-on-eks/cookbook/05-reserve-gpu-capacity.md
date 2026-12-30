# 5. Reserve GPU capacity

[Home](../README.md) · previous: [4. Set up observability](04-set-up-observability.md) · next: [6. Serve Ergo with vLLM](06-serve-ergo-with-vllm.md)

An EC2 Capacity Block for one 8-GPU instance, a GPU node group tied to it, and a scheduled start, so that the node joins the cluster
and Ergo begins to load the moment the block opens, with nobody at the keyboard.

## Time and cost

- About 30 minutes of work, then the wait until the block starts.
- **The Capacity Block is paid upfront and cannot be cancelled or refunded.** See
  [Amazon EC2 Capacity Blocks for ML pricing](https://aws.amazon.com/ec2/capacityblocks/pricing/) for the hourly rate of each instance type and Region.
  Step 2 lists the live offers with the total price of each.
- The node group itself costs nothing while it has 0 nodes.

## Before you start

This chapter needs the variables from chapters 1 to 3 in your shell. Check them:

```bash
for v in AWS_REGION A ERGO_WEIGHTS_BUCKET KUBECONFIG; do echo "$v=$(printenv $v || echo MISSING)"; done
```

Every line must show a value. If one says `MISSING`, set it again as in chapter 1 (`AWS_REGION`, `A`), chapter 2
(`ERGO_WEIGHTS_BUCKET`) or chapter 3 (`KUBECONFIG`).

Every command in this chapter runs on your machine, from this folder. A lead-in that says "run" means run the block as it is. A
lead-in that says "replace" means put your own value in place of the text in `<angle brackets>` first.

## Step 1: Pick the instance

The rule: all 626 GB of Ergo's weights must fit in GPU memory on one node, with room left for the KV cache, which is the model's
working memory for live conversations. On a p6-b200.48xlarge the weights take about 74 GiB per GPU and about 80 GiB per GPU is left
for the KV cache, enough for about 42 conversations at the full 131,072-token context.

| Instance | GPUs | GPU memory | Fits on one node |
|---|---|---|---|
| **p6-b200.48xlarge** | 8 x B200 | 1,440 GB | yes; used for every measurement in this cookbook |
| p5en.48xlarge | 8 x H200 | 1,128 GB | yes; not measured in this cookbook |
| p5.48xlarge | 8 x H100 | 640 GB | no: the weights alone fill it |

Run this to set the instance type the later steps use:

```bash
export GPU_INSTANCE_TYPE=p6-b200.48xlarge
```

## Step 2: Find a block

A Capacity Block reserves GPU instances for a fixed window of 24 hours or more. Run this to list what is on offer. It is read-only,
and the search covers about 8 days ahead:

```bash
scripts/gpu-nodegroup.sh offers --account $A
```

**Example output** (your Availability Zone, dates and prices will differ):

> `|  <cb-offer-id> |  us-east-2b |  2026-12-13T11:30:00+00:00  |  2026-12-14T11:30:00+00:00  |  2727.9800 |`<br>
> `|  <cb-offer-id> |  us-east-2b |  2026-12-13T06:10:00+00:00  |  2026-12-14T11:30:00+00:00  |  3334.2000 |`

Each row is one offer: its id, Availability Zone, start, end and total price in US dollars. An empty table means nothing is on offer
right now; look again later.

Run this to list the Availability Zones your cluster covers. It prints the zone names on one line:

```bash
aws ec2 describe-subnets --filters "Name=tag:Name,Values=eksctl-ergo-on-eks-cluster/SubnetPrivate*" \
  --query 'Subnets[].AvailabilityZone' --output text
```

Now choose one offer. It must meet both conditions:

- It is in the **same Region as the cluster and the weights bucket**.
- Its Availability Zone is one of the zones the second command printed.

## Step 3: Buy the block

> [!WARNING]
> This is the one step with no undo. A Capacity Block cannot be cancelled or refunded. Agree the offer and the price with
> whoever pays first.

**3.1** Offer ids rotate, so run the list again right before you buy:

```bash
scripts/gpu-nodegroup.sh offers --account $A
```

**3.2** Replace `<cb-offer-id>` with the id in the first column of the offer you chose, then run:

```bash
export CB_OFFER_ID=<cb-offer-id>
```

**3.3** Run this to buy the block. This is the command that spends the money:

```bash
aws ec2 purchase-capacity-block --region $AWS_REGION --capacity-block-offering-id $CB_OFFER_ID \
  --instance-platform Linux/UNIX \
  --tag-specifications 'ResourceType=capacity-reservation,Tags=[{Key=project,Value=ergo-on-eks}]'
```

**3.4** Run this to find the reservation you just bought:

```bash
aws ec2 describe-capacity-reservations --region $AWS_REGION --filters Name=tag:project,Values=ergo-on-eks \
  --query 'CapacityReservations[].[CapacityReservationId,AvailabilityZone,State,StartDate,EndDate]' --output text
```

**Example output** (your reservation id, Availability Zone and dates will differ):

> `<cr-id>   us-east-2b   scheduled   2026-12-12T11:30:00+00:00   2026-12-13T11:30:00+00:00`

The line shows the reservation id, its Availability Zone, its state, and the start and end of the window. The state is
`payment-pending` at first and becomes `scheduled` within a few minutes.

**3.5** Replace `<cr-id>` and `<availability-zone>` with the first two values of that line, then run:

```bash
export GPU_CAPACITY_RESERVATION_ID=<cr-id>
export GPU_AZ=<availability-zone>
```

## Step 4: Copy the vLLM image to your own registry (optional, recommended)

Ergo support is in vLLM's main branch but not yet in a tagged release, so this cookbook pins one nightly build. Nightly tags can be
removed from Docker Hub; a copy in your Amazon ECR cannot disappear on the day.

Run this to copy the image. It needs `crane` (chapter 1) and takes about 15 minutes for the 10 GB image:

```bash
TAG=nightly-899943466f2da961fc8b31da38a951547966b749
REG=$A.dkr.ecr.$AWS_REGION.amazonaws.com
aws ecr create-repository --repository-name vllm/vllm-openai --region $AWS_REGION
aws ecr get-login-password --region $AWS_REGION | crane auth login --username AWS --password-stdin $REG
crane copy --platform linux/amd64 docker.io/vllm/vllm-openai:$TAG $REG/vllm/vllm-openai:$TAG
export GPU_VLLM_IMAGE_REPO=$REG/vllm/vllm-openai
```

Run this to check that both registries hold the same image:

```bash
crane digest --platform linux/amd64 docker.io/vllm/vllm-openai:$TAG
crane digest $REG/vllm/vllm-openai:$TAG
```

**Expected output** (the two lines must be identical):

> `sha256:15ebd9a7364b8076b0a4c6a52714899015068ee3dff83f28c54a202c0c217073`<br>
> `sha256:15ebd9a7364b8076b0a4c6a52714899015068ee3dff83f28c54a202c0c217073`

> [`crane`](https://github.com/google/go-containerregistry) is a small tool for copying images between registries.
> `docker pull`, `docker tag` and `docker push` work too.

If you skip this step, run nothing here. `GPU_VLLM_IMAGE_REPO` stays unset and the node pulls the image from Docker Hub.

## Step 5: Check everything before creating anything

Run this to check the variables this chapter has set:

```bash
for v in GPU_INSTANCE_TYPE GPU_CAPACITY_RESERVATION_ID GPU_AZ GPU_VLLM_IMAGE_REPO; do echo "$v=$(printenv $v || echo MISSING)"; done
```

The first three must show a value. `GPU_VLLM_IMAGE_REPO` says `MISSING` only if you skipped step 4.

Run the dry run. It creates nothing, prints the node group and the vLLM pod it would create, and ends without an error:

```bash
scripts/gpu-nodegroup.sh dry-run --account $A
```

## Step 6: Create the GPU node group at 0 nodes

Run this to create the node group. It asks for confirmation first:

```bash
scripts/gpu-nodegroup.sh create --account $A
```

It adds three things:

| Piece | Why |
|---|---|
| **S3 gateway endpoint** on the cluster's VPC (free) | the weights go straight from S3 to the node instead of through the NAT gateway |
| **Pod identity** for service account `ergo-vllm` | that service account, and nothing else, may list and read `s3://<bucket>/ergo-mxfp4/` |
| **Node group `gpu`** with 0 nodes | tied to your reservation and its zone; EKS NVIDIA image; 1,500 GB gp3 disk (16,000 IOPS, 1,000 MiB/s); label `workload=accelerator`; taint `accelerator` |

Run this to prove that the weights are reachable now, from a CPU node, rather than finding out when the block opens:

```bash
scripts/gpu-nodegroup.sh prep-check --account $A      # lists the weights, reads config.json, expects "OK: denied outside the prefix"
```

**Example output** (shortened):

> `pod/ergo-gpu-weights-check condition met`<br>
> `arn:aws:sts::<account-id>:assumed-role/ergo-on-eks-ergo-weights-read/eks-ergo-on-eks-ergo-gpu-w-...`<br>
> `Total Objects: 76`<br>
> `   Total Size: 626100480344`<br>
> `{`<br>
> `  "architectures": [`<br>
> `    "ErgoForCausalLM"`<br>
> `  ],`<br>
> `  ...`<br>
> `OK: denied outside the prefix`

The second line shows the pod is using the read-only role, not the node's. The last line is the one to look for: the same pod was
refused when it tried to read outside the weights prefix.

## Step 7: Arm the unattended start

Run this to arm the start:

```bash
scripts/gpu-nodegroup.sh arm --account $A
```

The script does two things for you. You do not run these yourself:

- adds a scheduled action to the node group that sets it to 1 node at the block's start time, so the node starts by itself;
- installs the Helm release `ergo-gpu` (vLLM with `serving/chart/values-ergo-vllm.yaml`), which waits for the node.

The vLLM pod stays `Pending` until the node exists. When the block opens, the node joins, the pod is placed on it, the weights are
copied and Ergo loads. If the block has already started, `arm` starts the node at once.

## Validation

Run this to check the result:

```bash
scripts/gpu-nodegroup.sh status --account $A
```

You should see the node group `gpu` with 0 nodes, a scheduled action at the block's start time, the reservation in state `scheduled`,
and the pod `ergo-gpu-llm-...` in `Pending`. Chapter 6 shows the output of this same command once the block is running.

## How it works

How the GPU node joins the cluster and how a coding-agent pod reaches Ergo:

![Architecture: the Capacity Block GPU node joins the EKS cluster, copies the weights from Amazon S3 and serves Ergo to pods in the cluster](images/architecture.png)

- At 0 nodes nothing runs and nothing is billed beyond the block itself.
- EKS adds its own scheduled action that scales the group to 0 **40 minutes before the block ends**; EC2 takes the instance back at
  the 30-minute mark. Do not edit or delete that action. Plan to be finished an hour before the end.
- The NVIDIA device plugin, installed by eksctl, tells Kubernetes the node has 8 GPUs. `create` also makes sure the plugin tolerates
  the `accelerator` taint; without that the node would show 0 GPUs.
- Pods on the GPU node cannot use the node's own AWS credentials (`disablePodIMDS`). They get AWS access only through pod identity.

## Troubleshooting

| What you see | Likely cause | Fix |
|---|---|---|
| `offers` lists nothing | no blocks on offer for that instance type in the region | try again later, or try the other instance type or another region (the cluster and the weights must move with it) |
| `purchase-capacity-block` says the offering is invalid | the offer id rotated | list offers again and use the new id |
| `prep-check` is denied on the weights | wrong bucket name or prefix in your variables | fix `ERGO_WEIGHTS_BUCKET`; the prefix is `ergo-mxfp4/`; run `create` again |
| `create` fails on the availability zone | the block's zone has no private subnet in the cluster | recreate the cluster with that zone included |
| You need to stop the unattended start | | `scripts/gpu-nodegroup.sh disarm --account $A` |
