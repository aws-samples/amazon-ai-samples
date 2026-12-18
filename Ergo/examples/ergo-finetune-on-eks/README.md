# Fine-tuning Amazon Ergo on Amazon EKS

Fine-tune Amazon's open-weight model **Ergo** on your own task with LoRA, on one 8-GPU node in Amazon EKS, then
serve the fine-tuned model with [vLLM](https://github.com/vllm-project/vllm) and measure what changed.

Ten chapters take you from a public dataset to a before-and-after score. Each chapter lists its time and cost, the
commands to run, the output of a successful run, and a troubleshooting table.

This sample builds on [Deploying Amazon Ergo on Amazon EKS](../ergo-on-eks/README.md), which creates the cluster,
copies the weights to Amazon S3 and manages the GPU node. This sample adds the data, the training, merge and
serving jobs, and the scoring.

## What the example run showed

The cookbook's task is sorting a customer's banking message into one of 77 intents
([Banking77](https://huggingface.co/datasets/PolyAI/banking77)). Three passes over 9,497 training messages, about
3 hours 30 minutes on one node, gave:

| | Original Ergo | Fine-tuned |
|---|---|---|
| Correct labels on 3,080 test messages | 82.6% | 93.0% (92.4% and 92.8% in two repeat runs) |
| Median output tokens per answer | 132 | 6 |
| Median time per answer | 4.4 s | 1.2 s |

Along with the gain in correct answers, the fine-tuned model answers directly, with no thinking step: about 95%
fewer output tokens per answer (a median of 6 against 132) and about 73% less time (1.2 s against 4.4 s).

Each column is the model at its best: the original with its thinking step, the fine-tuned model answering
directly. With thinking off the original scores 65.4%. After a single pass of 74 minutes the fine-tuned model
scores 89.2%.

Both models were served in the same 4-bit weights format, on the same node, with the same vLLM settings and the
same prompt. These are the results of one training run on one dataset, not a benchmark.
[Chapter 9](cookbook/09-merge-serve-and-compare.md) has every number, including what the fine-tuned model got
worse at: it should not be asked to think.

**A second task, function calling.** The same recipe was then run on a task closer to agent work: given a request
and a list of tools, reply with the calls to make
([xLAM function calling](https://huggingface.co/datasets/Salesforce/xlam-function-calling-60k)). Two passes over
10,000 training rows, about 2 hours 30 minutes, gave:

| | Original Ergo | Fine-tuned |
|---|---|---|
| Exactly correct calls on 1,000 test requests | 76.6% | 83.1% (83.9% and 83.9% in two repeat runs) |
| Median output tokens per answer | 204 | 48 |
| Median time per answer | 7.7 s | 3.0 s |

The gain is smaller here, and part of it is the model learning how the dataset writes argument values.
[A second use case: function calling](cookbook/second-use-case-function-calling.md) has the steps, every number
and what the result does not show.

## What kind of fine-tuning this is

**Supervised fine-tuning.** The model is shown examples of an input with the correct answer, here a customer's
message with its label, and is trained to write that answer. Only the answer counts toward the training loss. There
is no reward signal and no second model, so this is not reinforcement learning or distillation.

**With LoRA, not full fine-tuning.** The original weights stay frozen. LoRA (low-rank adaptation) adds two small
matrices beside each attention and dense feed-forward layer and trains only those: 70 million parameters, 0.01% of
the model. That is why training fits on one node, and why the result is a 280 MB adapter rather than a second
626 GB model.

**Merged before serving.** A job adds the adapter into a copy of the weights. The merged copy has the same files
and formats as the release, so vLLM serves it with the same settings as the original and needs no adapter support.

[Chapter 8](cookbook/08-fine-tune.md) has the settings and explains what is trained;
[chapter 9](cookbook/09-merge-serve-and-compare.md) explains the merge.

## How it works

![Architecture: on one EC2 Capacity Block GPU node in an Amazon EKS cluster, a training job, a merge job and vLLM take turns; the weights, the data and the adapter move between Amazon S3 and the node's disk; scoring runs from your machine](cookbook/images/architecture.png)

Everything runs on one GPU node in a private subnet. The weights and the data are copied from Amazon S3 to the node's
disk once. The training job, the merge job and vLLM then take turns on that node, and the adapter is copied back to
Amazon S3 so that it outlives the node. Nothing is exposed to the internet: you reach vLLM through a
`kubectl port-forward`.

1. **Data.** A script turns the public dataset into chat-format files: a system prompt with the task, the
   customer's message, and the correct label as the answer.
2. **Baseline.** One scoring script calls any OpenAI-compatible endpoint. It scores Ergo on Amazon Bedrock first,
   with no GPU, and later the original and the fine-tuned weights on your own node.
3. **Training.** A Kubernetes Job runs [NVIDIA NeMo AutoModel](https://github.com/NVIDIA-NeMo/Automodel) on the
   4-bit Ergo weights (`Amazon-FMR/Ergo`, 626 GB) across 8 GPUs. LoRA trains 70 million added parameters, 0.01% of
   the model, and saves a 280 MB adapter to Amazon S3.
4. **Merge.** A second Job adds the adapter into a copy of the weights. The copy has the same files and formats as
   the release, so vLLM serves it with the same settings as the original.
5. **Compare.** The same test messages go to both models, and a script counts which answers were fixed and which
   were broken.

## Prerequisites

- Everything the inference sample lists in its [prerequisites](../ergo-on-eks/README.md#prerequisites): an AWS
  account and an IAM identity that can create Amazon EKS, Amazon EC2, Amazon VPC, IAM, Amazon S3 and Amazon ECR
  resources and purchase an EC2 Capacity Block
- `aws` (version 2), `eksctl`, `kubectl`, `helm`, `envsubst`, `jq`, `curl`, `kubeconform`, `git` and `python3` (3.10 or later) on your machine
- Access to Ergo 1.0 on Amazon Bedrock for the first baseline in chapter 3 (optional: chapter 7 measures the
  baseline that the comparison uses)

[Chapter 1](cookbook/01-before-you-start.md) checks the tools.

## Capacity and cost

| Item | What this cookbook used | Cost |
|---|---|---|
| GPU node | 1 x `p6-b200.48xlarge` (8 x B200) from an [EC2 Capacity Block](https://aws.amazon.com/ec2/capacityblocks/); chapters 6 to 9 used about 5 hours of it | paid up front, not refundable. An 18-hour block was $2,080 in us-east-2 in December 2026 |
| Image build | one 48-vCPU instance for 2 hours | about $20 |
| Cluster | the inference sample's EKS cluster, NAT gateway and CPU node | about $0.36 an hour |
| Storage | the weights in S3 (583 GiB), the training image in ECR (16.9 GB) | about $16 a month |
| Amazon Bedrock | 3,080 requests in chapter 3 | about $4 |

Prices change. Check the offer before you buy a Capacity Block.

## Chapters

Follow them in order. Chapters 1 to 5 can be done days before the GPU exists. Chapters 6 to 9 happen inside the
Capacity Block.

| # | Chapter | You get | Time | Needs the GPU node |
|---|---|---|---|---|
| 1 | [Before you start](cookbook/01-before-you-start.md) | the plan, tools and the variables every chapter uses | 15 min | no |
| 2 | [Choose the use case and prepare the data](cookbook/02-choose-the-use-case-and-prepare-the-data.md) | training, validation and test files | 5 min | no |
| 3 | [Measure the baseline](cookbook/03-measure-the-baseline.md) | the scoring script and a first score from Amazon Bedrock | 15 min | no |
| 4 | [Build the training image](cookbook/04-build-the-training-image.md) | NeMo AutoModel as an image in Amazon ECR | 2 h | no |
| 5 | [Prepare the cluster and the jobs](cookbook/05-prepare-the-cluster-and-the-jobs.md) | the weights in S3, the cluster, the jobs' access tested | 1 h | no |
| 6 | [Reserve the GPU node and warm up](cookbook/06-reserve-the-gpu-node-and-warm-up.md) | the node, with the weights on it and a passed warm-up | 30 min on the node | yes |
| 7 | [Score the original model](cookbook/07-score-the-original-model.md) | the "before" scores, with thinking on and off | 25 min | yes |
| 8 | [Fine-tune](cookbook/08-fine-tune.md) | a LoRA adapter in S3 | 3 h 30 min | yes |
| 9 | [Merge, serve and compare](cookbook/09-merge-serve-and-compare.md) | the fine-tuned model behind an API, the "after" score and the comparison | 25 min | yes |
| 10 | [Clean up](cookbook/10-clean-up.md) | nothing left that costs money | 10 min | no |

Optional, between chapters 9 and 10: [A second use case: function calling](cookbook/second-use-case-function-calling.md)
repeats chapters 2 to 9 on another task, in about 3 hours 15 minutes on the node.

## What is in this folder

| Path | What it holds |
|---|---|
| [`cookbook/`](cookbook/) | the ten chapters |
| [`data/prepare_dataset.py`](data/prepare_dataset.py) | turns the dataset into chat-format files |
| [`data/prepare_function_calling.py`](data/prepare_function_calling.py) | the same for the second use case |
| [`eval/`](eval/) | `run_eval.py` asks a model and scores it, `compare.py` compares two runs, `score.py` is the scoring rule; `score_function_calling.py` scores and compares tool calls for the second use case; with tests |
| [`train/ergo_banking77_lora_mxfp4.yaml`](train/ergo_banking77_lora_mxfp4.yaml) | the NeMo AutoModel recipe: model, LoRA, optimizer and data settings |
| [`train/merge_adapter.py`](train/merge_adapter.py) | merges an adapter into a copy of the weights; with tests |
| [`train/make_tiny_checkpoint.py`](train/make_tiny_checkpoint.py) | builds the small stand-in model for the warm-up job |
| [`training/chart/`](training/chart/) | one Helm chart for the training job, the merge job and vLLM |
| [`scripts/finetune.sh`](scripts/finetune.sh) | runs each of those and the checks before them: `dry-run`, `prep`, `prep-check`, `warmup`, `train`, `merge`, `serve-original`, `serve-merged`, `stop`, `status`, `logs` |
| [`infra/eksctl-finetune.yaml`](infra/eksctl-finetune.yaml) | the jobs' IAM role: read the weights, read and write one prefix |
| [`config.env`](config.env) | the settings, each with a default |

## Using your own task

Keep the chat format and change three things:

1. **The data.** Write your own `train.jsonl`, `validation.jsonl` and `test.jsonl` in `data/prepared/`, in the
   format [chapter 2](cookbook/02-choose-the-use-case-and-prepare-the-data.md) describes.
2. **The score.** `eval/score.py` decides when an answer is correct. Replace its rule with one that fits your
   task.
3. **The number of steps.** One pass over the data is the number of training rows divided by 16. Set `TRAIN_STEPS`
   to about three passes, and compare the score after each.

Measure the original model on your task first (chapter 3). Fine-tuning helps when its mistakes follow a pattern
that examples can teach.

[A second use case: function calling](cookbook/second-use-case-function-calling.md) is a worked example of these
three changes.

## Security

- Nothing is exposed to the internet. The nodes are in private subnets, and you reach the model through
  `kubectl port-forward`.
- The jobs run as one service account whose IAM role can read the weights prefix and read and write one work
  prefix in your bucket, and nothing else.
- No credentials, account IDs or profile names are stored in this folder. The account is passed with `--account`.

## Licenses and terms

- Read the [Amazon Ergo Open-Weights License](https://huggingface.co/Amazon-FMR/Ergo/blob/main/LICENSE.md),
  including its Acceptable Use Policy, before you copy or change the weights.
- [Banking77](https://huggingface.co/datasets/PolyAI/banking77) is released by PolyAI under CC-BY-4.0.
- [xLAM function calling](https://huggingface.co/datasets/Salesforce/xlam-function-calling-60k) is released by
  Salesforce under CC-BY-4.0. It is gated: you accept its terms on Hugging Face before you download it.
- [NVIDIA NeMo AutoModel](https://github.com/NVIDIA-NeMo/Automodel) is Apache-2.0. The recipe in `train/` is based
  on one of its examples.
- The code in this folder is MIT-0, like the rest of this repository.
