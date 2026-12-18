# 3. Create the EKS cluster

[Home](../README.md) · previous: [2. Copy the weights to S3](02-copy-the-weights-to-s3.md) · next: [4. Set up observability](04-set-up-observability.md)

A small EKS cluster with one CPU node and a tiny stand-in model behind the same kind of API that Ergo will have. It lets you try the
tooling and your own client code for about $0.36 an hour, days before any GPU exists.

## Time and cost

- About 20 minutes; most of it is eksctl waiting for CloudFormation.
- About $0.36 an hour until you clean up: EKS control plane $0.10, one m7i.xlarge about $0.20, one NAT gateway about $0.05.

## Step 1: Dry run (creates nothing)

Run the dry run:

```bash
scripts/deploy.sh --dry-run
```

It renders the cluster definition, runs `eksctl --dry-run`, and validates the Helm chart. It needs working credentials and
`kubeconform`.

## Step 2: Create the cluster

Create the cluster. It takes about 20 minutes:

```bash
scripts/deploy.sh --account $A
```

The script asks for confirmation, then does two things for you. You do not run these yourself:

- `eksctl create cluster -f infra/eksctl-cluster.yaml` creates the VPC, the cluster and one node group named `cpu`.
- `helm upgrade --install ergo serving/chart -f serving/chart/values.yaml` installs the stand-in model in namespace `ergo-demo`.

## Step 3: Point kubectl at it

Tell `kubectl` to use the new cluster's kubeconfig:

```bash
export KUBECONFIG=$PWD/.kubeconfig
```

## Validation

Run these three checks:

```bash
kubectl get nodes                       # one node, Ready
kubectl -n ergo-demo get pods           # ergo-llm-..., Running, 1/1
scripts/smoke.sh                        # one chat request and one streaming request against the stand-in
```

**Example output** (names and ages will differ):

> `$ kubectl get nodes`<br>
> `NAME                                           STATUS   ROLES    AGE     VERSION`<br>
> `ip-10-0-2-11.<region>.compute.internal         Ready    <none>   3d12h   v1.35.11-eks-8ea3626`<br>
> <br>
> `$ kubectl -n ergo-demo get pods`<br>
> `NAME                        READY   STATUS    RESTARTS   AGE`<br>
> `ergo-llm-5879765784-nvmfj   1/1     Running   0          3d3h`<br>
> <br>
> `$ scripts/smoke.sh`<br>
> `deployment "ergo-llm" successfully rolled out`<br>
> `Reply: One reason someone might self-host an open-weight model is to avoid the costs and complexity of ...`<br>
> `Total 1.367108s, TTFT 0.285197s, 43.2 tok/s. Report: reports/smoke-20261213T053821Z.md`

What matters: the node is `Ready`, the pod is `1/1 Running`, and `smoke.sh` prints a reply and a speed. The stand-in is a
360-million-parameter model, so the answer will be poor. The point is that the path works: your machine, port-forward, Service, pod.

## What was created

| Piece | Detail |
|---|---|
| Cluster | `ergo-on-eks`, Kubernetes 1.35, in `$AWS_REGION` |
| Network | a new VPC with public and private subnets and **one NAT gateway**. Nodes sit in private subnets with no public address. |
| Node group `cpu` | 1 x m7i.xlarge, 40 GB disk. Runs the system pods and the stand-in. |
| Helm release `ergo` | a llama.cpp server with a small model, and a ClusterIP Service `ergo-llm` |
| Kubeconfig | `.kubeconfig` in the repository, not `~/.kube/config` |

System pods on every node, installed by EKS:

| Pod | Job |
|---|---|
| `aws-node` (VPC CNI) | gives every pod a real VPC address |
| `kube-proxy` | routes Service addresses to pods |
| `coredns` | resolves names such as `ergo-gpu-llm.ergo-demo.svc.cluster.local` |
| `metrics-server` | CPU and memory for `kubectl top` |

## How it works: node groups, labels and taints

Later chapters add more node groups to this cluster. Two mechanisms keep each workload on the right nodes:

- A **label** is a tag on a node. A pod's node selector says "only nodes with this label".
- A **taint** is a keep-out sign on a node. Only pods with a matching toleration may land there.

| Node group | Added in | Instance | Label | Taint |
|---|---|---|---|---|
| `cpu` | this chapter | m7i.xlarge | `workload=cpu-standin` | none |
| `obs` | chapter 4 | m7i.xlarge | `workload=observability` | `observability` |
| `gpu` | chapter 5 | p6-b200.48xlarge | `workload=accelerator` | `accelerator` |
| `sandbox` | chapter 7, optional | m7i.2xlarge | `workload=s12-sandbox` | `s12-sandbox` |

So nothing except the vLLM pod can land on the expensive GPU node.

The cluster once every chapter is done (the last column is the label):

> `$ kubectl get nodes -L workload`<br>
> `NAME                                            STATUS   ROLES    AGE     VERSION                WORKLOAD`<br>
> `ip-10-0-2-11.<region>.compute.internal          Ready    <none>   3d12h   v1.35.11-eks-8ea3626   cpu-standin`<br>
> `ip-10-0-3-12.<region>.compute.internal          Ready    <none>   11h     v1.35.11-eks-ea69a9e   observability`<br>
> `ip-10-0-1-10.<region>.compute.internal          Ready    <none>   18h     v1.35.11-eks-8ea3626   accelerator`<br>
> `ip-10-0-4-13.<region>.compute.internal          Ready    <none>   18h     v1.35.11-eks-8ea3626   s12-sandbox`<br>
> `ip-10-0-5-14.<region>.compute.internal          Ready    <none>   18h     v1.35.11-eks-8ea3626   s12-sandbox`<br>
> `ip-10-0-6-15.<region>.compute.internal          Ready    <none>   2d3h    v1.35.11-eks-8ea3626   s12-sandbox`

## Two settings to review for anything beyond a test

- **The cluster's API endpoint is public** (reachable from any address, protected by IAM). For longer-lived use, restrict it to your
  addresses or make it private in `infra/eksctl-cluster.yaml` (`vpc.clusterEndpoints`, `vpc.publicAccessCIDRs`).
- **Control-plane logging is off**, which keeps CloudWatch costs at zero. Turn on audit logs if your policy requires them.

## Troubleshooting

| What you see | Likely cause | Fix |
|---|---|---|
| `Credentials resolve to account ..., but --account is ...` | wrong profile or wrong id | fix `AWS_PROFILE` or `$A`; nothing was changed |
| The cluster lands in a region you did not mean | `AWS_REGION` in your shell or `config.env` is a different region | delete it with `scripts/teardown.sh --account $A`, export the region, run again |
| Nodes never join | the account blocks internet-gateway traffic and the nodes were moved to public subnets | keep `privateNetworking: true` and the NAT gateway as shipped |
| `eksctl` fails half-way | a CloudFormation stack failed | read the stack's events in the console, then `scripts/teardown.sh --account $A` and retry |
