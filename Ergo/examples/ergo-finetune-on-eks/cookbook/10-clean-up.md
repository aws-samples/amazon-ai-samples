# 10. Clean up

previous: [9. Merge, serve and compare](09-merge-serve-and-compare.md) · optional, before this chapter: [A second use case: function calling](second-use-case-function-calling.md)

This chapter saves what you want to keep, releases the GPU node, and deletes what this sample created. The cluster,
the weights bucket and the GPU node group belong to the inference sample; its
[chapter 10](../../ergo-on-eks/cookbook/10-clean-up.md) removes them.

## Time and cost

- About 10 minutes for this sample's resources.
- Nothing new is billed. The Capacity Block is already paid for and ends on its own.

## Step 1: Check what you keep

In a new terminal, set `A`, `AWS_REGION` and `ERGO_WEIGHTS_BUCKET` again, and run
`export KUBECONFIG=$PWD/../ergo-on-eks/.kubeconfig` so that `kubectl` talks to this cluster.

Amazon EKS sets the GPU node group to 0 nodes 40 minutes before the block ends, and the node's disk goes with it.

| Item | Where it is | Survives the node? |
|---|---|---|
| The adapter and the training checkpoints | `s3://<bucket>/ergo-finetune/checkpoints/banking77/` | yes |
| The same for the [second use case](second-use-case-function-calling.md), if you ran it | `s3://<bucket>/ergo-finetune/checkpoints/xlam/` | yes |
| The scores and answers | `runs/` on your machine | yes |
| The merged weights, 626 GB | the node's disk | no. Rebuild them from the adapter with `finetune.sh merge` |

Check that the adapter is in S3:

```bash
aws s3 ls s3://$ERGO_WEIGHTS_BUCKET/ergo-finetune/checkpoints/banking77/ --recursive | grep adapter_model
```

## Step 2: Release the GPU node

```bash
kill %1 2>/dev/null                                   # the port-forward, if it still runs
scripts/finetune.sh stop serve --account $A
(cd ../ergo-on-eks && scripts/gpu-nodegroup.sh scale 0 --account $A)
```

You are not refunded for the rest of the block. Releasing the node stops anything from running on it by accident.

## Step 3: Delete what this sample created

Each line deletes one thing. Skip a line to keep that thing; the adapter in S3 is the one you are most likely to
want.

```bash
# the jobs' AWS access: the pod identity, its IAM role and the service account
eksctl delete podidentityassociation --cluster ergo-slim --region $AWS_REGION \
  --namespace ergo-demo --service-account-name ergo-finetune
kubectl -n ergo-demo delete serviceaccount ergo-finetune --ignore-not-found

# the data, the warm-up checkpoints and the adapter in S3
aws s3 rm s3://$ERGO_WEIGHTS_BUCKET/ergo-finetune/ --recursive

# the training image
aws ecr delete-repository --repository-name ergo-finetune --force --region $AWS_REGION
```

## Step 4: Delete the cluster and the weights

Follow the inference sample's [chapter 10](../../ergo-on-eks/cookbook/10-clean-up.md) for the GPU node group, the
cluster, its VPC, the vLLM image and the weights bucket. The cluster costs about $0.36 an hour until you do.

## Validation

```bash
helm list --namespace ergo-demo --kubeconfig ../ergo-on-eks/.kubeconfig | grep ergo-ft || echo "no releases of this sample"
aws s3 ls s3://$ERGO_WEIGHTS_BUCKET/ergo-finetune/ | head -n 3
aws ecr describe-repositories --repository-names ergo-finetune --region $AWS_REGION 2>&1 | grep -c RepositoryNotFoundException
```

You should see `no releases of this sample`, nothing from the second command, and `1` from the third, if you
deleted everything in step 3.

## What still costs money

| Item | Cost | Removed by |
|---|---|---|
| The EKS cluster, NAT gateway and CPU node | about $0.36 an hour | the inference sample's chapter 10 |
| The weights in S3, 583 GiB | about $14 a month | the inference sample's chapter 10 |
| The adapter and checkpoints in S3, if you kept them | under $1 a month | step 3 |
| The training image in ECR, if you kept it | under $2 a month | step 3 |

## Troubleshooting

| What you see | Likely cause | Fix |
|---|---|---|
| `eksctl delete podidentityassociation` finds nothing | it was already deleted, or the cluster name differs | `aws eks list-pod-identity-associations --cluster-name ergo-slim --namespace ergo-demo` |
| `scale 0` fails because the node group is gone | the block ended and the inference sample's `delete` already ran | nothing to do |
| The bucket still shows objects under `ergo-finetune/` | the bucket has versioning on | delete the old versions, or add a lifecycle rule that expires them |
