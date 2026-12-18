# 10. Clean up

[Home](../README.md) · previous: [9. Run it day to day](09-run-it-day-to-day.md)

Nothing left billing, and the evidence of your run saved.

## Time and cost

- About 30 minutes, almost all of it waiting: the node groups take 3 to 4 minutes each to delete and the cluster about 15.
- Nothing new is billed. The hourly charges stop as each piece is deleted.

If you created your cluster under a different name, set `CLUSTER_NAME` to that name before you run the clean-up commands.

## Step 1: Save what you want to keep

EKS scales the GPU node to 0 forty minutes before the block ends. Take these first; you cannot get them later.

Replace `<block-start>` with the start time of your Capacity Block, for example `2026-12-12T11:30:00+00:00`, then run this to save
the start-up log and the metrics history:

```bash
kubectl -n ergo-demo logs deploy/ergo-gpu-llm -c server | head -400 > vllm-startup-log.txt

kubectl -n observability port-forward --address 127.0.0.1 svc/kubecost-prometheus-server 19090:80 &
python3 scripts/capture_metrics.py --raw ergo-run-data --start <block-start>   # CloudWatch and dashboard history
```

**Example output** from `capture_metrics.py`:

> `window 2026-12-12T11:30:00+00:00 to 2026-12-13T01:24:27+00:00, instance <instance-id>`<br>
> `  cw-CPUUtilization.json (167 points)`<br>
> `  cw-NetworkIn.json (167 points)`<br>
> `  ...`<br>
> `  prometheus-history.json (gpu_util_avg 80, gpu_power_total_w 80, out_tokens_per_s 80, ...)`

A file with 0 points means that source was not reachable; for Prometheus, check the port-forward.

The test reports are already on your machine, in `reports/`. If you commit them, mask your account id first: it appears in the image
name inside the reports.

## Step 2: Delete the GPU, observability and test resources

All except `observability.sh down` ask for confirmation first. Run these three commands in this order:

```bash
scripts/gpu-nodegroup.sh delete --account $A      # vLLM release, GPU node group, the weights-read pod identity
scripts/observability.sh down   --account $A      # dashboards and their node
scripts/coding-agent-infra.sh down       --account $A      # only if you ran the coding-agent test
```

If you want to keep the cluster for another GPU window, stop here. The cluster then costs about $0.36 an hour.

## Step 3: Delete the cluster (optional)

First delete the S3 gateway endpoint from chapter 5. It was created outside eksctl, so eksctl does not
know about it, and a VPC that still has an endpoint may refuse to delete:

```bash
VPC=$(aws eks describe-cluster --name ergo-on-eks --query cluster.resourcesVpcConfig.vpcId --output text)
EP=$(aws ec2 describe-vpc-endpoints --filters Name=vpc-id,Values=$VPC Name=service-name,Values=com.amazonaws.$AWS_REGION.s3 \
     --query 'VpcEndpoints[].VpcEndpointId' --output text)
[ -n "$EP" ] && aws ec2 delete-vpc-endpoints --vpc-endpoint-ids $EP

scripts/teardown.sh --account $A                  # the cluster, its VPC and its NAT gateway
```

## Validation

`teardown.sh` ends by checking that no NAT gateway, Elastic IP or CloudFormation stack of the cluster remains.

**Expected output** (the last lines of `teardown.sh`):

> `No NAT gateway or Elastic IP tagged for ergo-on-eks remains.`<br>
> `Leftover check (CloudFormation stacks named eksctl-ergo-on-eks-*):`<br>
> `None. Teardown complete.`

You can also look yourself. The first command must not list `ergo-on-eks`. The second lists every NAT gateway in the Region, so any
that it prints must belong to your other workloads:

```bash
eksctl get cluster --region $AWS_REGION                                                      # ergo-on-eks is gone
aws ec2 describe-nat-gateways --region $AWS_REGION --query "NatGateways[?State!='deleted'].[NatGatewayId,State]" --output text
```

## What remains on purpose

| Item | Cost | Remove it with |
|---|---|---|
| Weights in S3 (626 GB) | about $15 a month | `aws s3 rm s3://$ERGO_WEIGHTS_BUCKET --recursive`, then `aws s3 rb s3://$ERGO_WEIGHTS_BUCKET`. Keep them if you plan another run; copying them again takes hours. |
| vLLM image in ECR | cents a month | `aws ecr delete-repository --repository-name vllm/vllm-openai --force --region $AWS_REGION` |
| The Capacity Block | already paid | nothing to do; it ends by itself and cannot be refunded |

## Troubleshooting

| What you see | Likely cause | Fix |
|---|---|---|
| `teardown.sh` warns about a NAT gateway in state `deleting` | deletion takes a few minutes | check again in 5 minutes |
| A CloudFormation stack fails to delete | something outside eksctl still uses the VPC: the S3 gateway endpoint above, or a leftover network interface | delete that resource, then run `teardown.sh` again |
| The GPU node group will not delete | the node is still draining | wait; or let the block end, which removes the instance |
