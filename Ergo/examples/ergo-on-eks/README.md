# Deploying Amazon Ergo on Amazon EKS

Run Amazon's open-weight model **Ergo** in your own AWS account on Amazon EKS, served by [vLLM](https://github.com/vllm-project/vllm)
on one 8-GPU node, then test it with an OpenAI-compatible client and a coding agent.

Ten chapters take you from an empty account to Ergo answering requests. Each chapter lists its time and cost, the commands to run, the
output of a successful run, and a troubleshooting table.

## Why self-host on Amazon EKS

- **You pay for GPU hours, not per token.** The cost of a million output tokens depends on how busy the node is. In the
  [`--max-num-seqs` sweep report](sample-reports/max-num-seqs-sweep-report.html) it was about $510 with 1 request at a time and
  about $15 with 128 at a time (`--max-num-seqs 128`), at the price of a longer wait for the first token (p95 22.7 s at 128).
- **Your weights, your nodes.** The weights are in your own Amazon S3 bucket and the model runs on your own nodes.
- **You reuse your platform.** The same Kubernetes, IAM, networking and dashboards as the rest of your workloads.
- **You can split the cost.** Kubecost attributes the GPU node's cost to namespaces and pods.
- **You choose the settings.** Context length, batching and caching are yours to set.

The trade-off: the GPU node costs the same busy or idle, you operate it, and an 8-GPU node is a large commitment. For light or spiky
traffic a managed model API is the better choice.

## Prerequisites

- An AWS account and an IAM identity that can create Amazon EKS clusters, Amazon EC2 and Amazon VPC resources, IAM roles, an Amazon S3
  bucket and an Amazon ECR repository, and can purchase an EC2 Capacity Block
- `aws` (version 2), `eksctl`, `kubectl`, `helm` (v3+), `jq`, `curl`, `envsubst` and `python3` on your machine, and [`uv`](https://docs.astral.sh/uv/) (only for the coding-agent test)
- About 1 TB of temporary disk in AWS to copy the model weights once (chapter 2)

[Chapter 1](cookbook/01-before-you-start.md) checks all of these.

## Capacity requirements

Ergo (MXFP4 build, 626 GB of weights) needs **1 x p6-b200.48xlarge** (8 x B200 GPUs, 1,440 GB of GPU memory).

GPU instances of this size are reserved with [Amazon EC2 Capacity Blocks for ML](https://aws.amazon.com/ec2/capacityblocks/). A
Capacity Block is paid upfront and cannot be cancelled or refunded. [Chapter 5](cookbook/05-reserve-gpu-capacity.md) shows how to find
and buy one, and ties a GPU node group to it that starts by itself when the block opens.

## Architecture

![Architecture: an EC2 Capacity Block GPU node in an Amazon EKS cluster serves Ergo with vLLM; weights come from Amazon S3 through a gateway endpoint; applications and test jobs call the in-cluster Service](cookbook/images/architecture.png)

The weights are copied once from Hugging Face to a private Amazon S3 bucket. When the Capacity Block opens, the GPU node joins the
cluster, an init container copies the weights to the node's disk, and vLLM loads Ergo on 8 GPUs. Applications call
`http://ergo-gpu-llm.ergo-demo.svc.cluster.local/v1` from inside the cluster. Nothing is exposed to the internet.

For a one-page visual explanation of every piece (the model, the GPU choice, the weights path, vLLM, the pods and the network), see
[`cookbook/ergo-on-eks-explained.html`](cookbook/ergo-on-eks-explained.html). GitHub shows an `.html` file as source code, so download the
file and open it in your browser. From a clone you can also open it directly: `open cookbook/ergo-on-eks-explained.html` on macOS,
`xdg-open cookbook/ergo-on-eks-explained.html` on Linux, or `start cookbook\ergo-on-eks-explained.html` on Windows. The same lines are
at the top of every `.html` file in this folder.

## Chapters

Follow them in order. Chapters 1 to 5 can be done days before the GPU exists. Chapters 6 to 9 happen inside the Capacity Block.

| # | Chapter | You get | Time | Needs a GPU |
|---|---|---|---|---|
| 1 | [Before you start](cookbook/01-before-you-start.md) | tools, permissions, the variables every chapter uses | 30 min | no |
| 2 | [Copy the weights to S3](cookbook/02-copy-the-weights-to-s3.md) | Ergo's 626 GB in a private bucket in your Region | a few hours, mostly waiting | no |
| 3 | [Create the EKS cluster](cookbook/03-create-the-eks-cluster.md) | a small cluster with a stand-in model you can call | about 20 min | no |
| 4 | [Set up observability](cookbook/04-set-up-observability.md) | a dashboard for tokens, latency, cost and GPUs | about 15 min | no |
| 5 | [Reserve GPU capacity](cookbook/05-reserve-gpu-capacity.md) | a Capacity Block and a GPU node group that starts by itself | 30 min, plus the wait for the block | buys it |
| 6 | [Serve Ergo with vLLM](cookbook/06-serve-ergo-with-vllm.md) | Ergo answering requests | about 25 min after the block starts | yes |
| 7 | [Test it](cookbook/07-test-it.md) | a smoke check, speed numbers, a coding-agent score | under 2 hours | yes |
| 8 | [Use Ergo from your application](cookbook/08-use-ergo-from-your-application.md) | working request examples and the settings that matter | 15 min | yes |
| 9 | [Run it day to day](cookbook/09-run-it-day-to-day.md) | how to change flags, read errors and fix known failures | reference | yes |
| 10 | [Clean up](cookbook/10-clean-up.md) | nothing left billing | 30 min | no |

## How to read the chapters

- **A grey box with a copy button is a command for you to run.** Run commands from this folder on your machine unless a chapter says
  otherwise.
- **A quoted block titled "Expected output" shows what a successful run prints.** Yours should match it. **A block titled "Example
  output"** comes from one run on the reference configuration: names, ids, Availability Zones, dates, prices and timings in yours
  will differ. Neither is for copying.
- `<angle brackets>` mean "put your value here". Nothing in this folder holds an account id, a bucket name or credentials.
- Every script that changes AWS resources takes `--account <12-digit-id>` and stops if your credentials belong to another account.
- Scripts write a kubeconfig to `.kubeconfig` in this folder, so your `~/.kube/config` is never touched.

## What it costs

| Item | Cost | When |
|---|---|---|
| Capacity Block, 1 x p6-b200.48xlarge, 24 hours or more | see [EC2 Capacity Blocks for ML pricing](https://aws.amazon.com/ec2/capacityblocks/pricing/) for the hourly rate in your Region | paid upfront, **not refundable** |
| EKS control plane, one small node, one NAT gateway | about $0.36 an hour ([Amazon EKS](https://aws.amazon.com/eks/pricing/), [Amazon EC2](https://aws.amazon.com/ec2/pricing/on-demand/) and [Amazon VPC](https://aws.amazon.com/vpc/pricing/) pricing) | from chapter 3 until clean-up |
| Observability node (m7i.xlarge) | about $0.20 an hour | from chapter 4 until clean-up |
| Sandbox nodes for the coding-agent test (m7i.2xlarge) | about $0.40 an hour each | only if you run that test |
| Weights in Amazon S3 (626 GB) | about $15 a month ([Amazon S3 pricing](https://aws.amazon.com/s3/pricing/)) | until you delete the bucket |
| Temporary instance to copy the weights | a few dollars | chapter 2 only |

The GPU node costs the same busy or idle, so the cost per token depends on how busy you keep it. Cost examples in the chapters use
$113.67 an hour for the GPU node; replace it with your own rate. At that rate a million output tokens cost about $529 with one request
at a time and about $44 with 32 requests at a time, on the same node.

## Reference configuration

The commands, settings and numbers in the chapters come from this configuration:

| | |
|---|---|
| Instance | 1 x p6-b200.48xlarge (8 x B200), EC2 Capacity Block |
| Kubernetes | Amazon EKS 1.35, EKS AL2023 NVIDIA AMI |
| Model | `Amazon-FMR/Ergo`, MXFP4 build |
| Server | vLLM nightly `899943466f2d`, tensor parallel 8 with expert parallel, 131,072-token context |

The numbers are observations from this one configuration, given so that you can tell whether your own deployment behaves normally.
They are not a benchmark and not a performance commitment. The serving settings are a working baseline and were not tuned.

## What is in this folder

| Path | What it is |
|---|---|
| `cookbook/` | the ten chapters |
| `scripts/` | the commands the chapters run: cluster, GPU node group, serving, dashboards, tests, clean-up |
| `infra/` | eksctl definitions for the cluster and its node groups |
| `serving/` | a Helm chart for the model server, with the settings that serve Ergo |
| `observability/` | an OpenTelemetry collector, Jaeger, the NVIDIA DCGM exporter, Kubecost values and a Grafana dashboard |
| `bench/` | test drivers: serving scenarios, a high-volume tool-call test, and a coding-agent harness on SWE-bench Verified tasks |
| `sample-reports/` | five HTML reports and one Markdown report from the reference configuration, to compare your own with. Download a file and open it in your browser to read it |
| `config.env` | every setting in one place; nothing account-specific is stored |

## Before you run it

- **It costs money.** The Capacity Block is paid upfront, and the cluster bills by the hour until you delete it.
  [Chapter 10](cookbook/10-clean-up.md) removes everything.
- **This is sample code, for non-production usage.** You should work with your security and legal teams to meet your organizational
  security, regulatory and compliance requirements before deployment. The model endpoint has no authentication and is reachable only
  inside the cluster. Add an authenticating layer before any shared use, and review the security checklist in
  [chapter 9](cookbook/09-run-it-day-to-day.md).
- **Third-party software and data.** The chapters pull software and data that are not part of this repository and have their own
  licenses. Review their terms before use.

  | Part | Used for | License |
  |---|---|---|
  | Ergo model weights | the model | [Amazon Ergo Open-Weights License](https://huggingface.co/Amazon-FMR/Ergo/blob/main/LICENSE.md) |
  | vLLM image (`vllm/vllm-openai`) | serves Ergo | Apache-2.0 |
  | llama.cpp server image | serves the CPU stand-in model | MIT |
  | SmolLM2-360M-Instruct, GGUF build by bartowski | the CPU stand-in model | see its model card on Hugging Face |
  | Jaeger | traces | Apache-2.0 |
  | NVIDIA DCGM exporter | GPU metrics | Apache-2.0 |
  | AWS Distro for OpenTelemetry collector | metrics and traces | Apache-2.0 |
  | AWS CLI image | copies the weights to the node | Apache-2.0 |
  | OpenAI Codex CLI | the coding-agent test | Apache-2.0 |
  | Grafana | dashboards (installed unmodified from the official `grafana/grafana` Helm chart by `scripts/observability.sh`) | [AGPL-3.0](https://github.com/grafana/grafana/blob/main/LICENSE) |
  | Prometheus | metrics store (installed with the Kubecost Helm chart) | [Apache-2.0](https://github.com/prometheus/prometheus/blob/main/LICENSE) |
  | `curlimages/curl` image (`curlimages/curl:8.11.1`) | downloads the weights file in the chart's `http` mode | [curl license](https://curl.se/docs/copyright.html) (MIT-style) |
  | Kubecost, the NVIDIA device plugin, the SWE-bench Verified dataset and its task images | cost view, GPU scheduling, the coding-agent test | see each project |

  Licenses are listed for convenience. Check each project's own terms before you use it.

## Security

See [CONTRIBUTING](https://github.com/aws-samples/amazon-ai-samples/blob/main/CONTRIBUTING.md#security-issue-notifications) for more information.

## License

This sample is licensed under the MIT-0 License. See the [LICENSE](https://github.com/aws-samples/amazon-ai-samples/blob/main/LICENSE) file at the root of this repository.
