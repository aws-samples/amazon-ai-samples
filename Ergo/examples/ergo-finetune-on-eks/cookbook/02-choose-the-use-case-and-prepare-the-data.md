# 2. Choose the use case and prepare the data

previous: [1. Before you start](01-before-you-start.md) · next: [3. Measure the baseline](03-measure-the-baseline.md)

Fine-tuning needs a task where the model has room to improve and where you can measure the improvement. This chapter
picks that task, **sorting a customer's banking message into one of 77 intents**, and turns a public dataset into the
files that the later chapters train on and score with. Everything runs on your own machine.

## Time and cost

- About 5 minutes.
- No AWS cost. The prepared files take about 28 MB of disk.

## Why this task

- **A clear right answer.** Each message has one correct label, so an answer is right or wrong. No judgment is
  needed to score it.
- **Room to improve.** Before fine-tuning, Ergo picks the right label for about 83% of the test messages (measured
  in [chapter 3](03-measure-the-baseline.md)), and only when it reasons first. Most of its mistakes are between labels that mean nearly the same
  thing, such as `card_arrival` and `card_delivery_estimate`. Which of the two applies is a convention of the
  dataset, and a convention is something training examples can teach.
- **Short examples.** A message is one or two sentences and the answer is one label. Short examples keep GPU memory
  and training time low: one pass over the training data takes about 75 minutes
  ([chapter 8](08-fine-tune.md)).
- **A common need.** Routing support messages to the right queue or workflow is a frequent use of a language model.

## The dataset

[`PolyAI/banking77`](https://huggingface.co/datasets/PolyAI/banking77) on Hugging Face, released by PolyAI under the
CC-BY-4.0 license. Each row has:

| Field | What it holds |
|---|---|
| `text` | a customer's message to an online bank, in English, for example "I am still waiting on my card?" |
| `label` | one of 77 intents, for example `card_arrival` |

It has 10,003 training rows and 3,080 test rows. Review the dataset's license and card before you use it.

## Step 1: Set up Python

Run these from this sample's folder, `Ergo/examples/ergo-finetune-on-eks`. You need Python 3.10 or later.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Step 2: Prepare the data

```bash
python data/prepare_dataset.py --out data/prepared
```

**Expected output:**

> `dropped 6 training rows whose message is also in the test split`<br>
> `train.jsonl         9497 rows  sha256 6d9c5d2d497c29e3`<br>
> `validation.jsonl     500 rows  sha256 4a42512c845e14b9`<br>
> `test.jsonl          3080 rows  sha256 f5a56601ee63a275`<br>
> `77 labels`

The script uses a fixed seed, so your row counts and SHA-256 values should match these as long as the dataset on
Hugging Face hasn't changed. A second run gives the same files.

## Validation

Run this to look at one training example:

```bash
head -n 1 data/prepared/train.jsonl | python -c "
import json, sys
for m in json.loads(sys.stdin.readline())['messages']:
    print(m['role'].upper() + ':', m['content'][:150].replace('\n', ' | '))"
```

It prints one chat with three messages: a `SYSTEM` message with the task and the start of the label list, a `USER`
message with the customer's message, and an `ASSISTANT` message with the correct label.

## What was created

| File in `data/prepared/` | Rows | Used for |
|---|---|---|
| `train.jsonl` | 9,497 | fine-tuning |
| `validation.jsonl` | 500 | the loss during fine-tuning; taken out of the training rows |
| `test.jsonl` | 3,080 | the before-and-after score: the dataset's whole test split |

The folder is in `.gitignore`. The data is rebuilt from the public dataset, not stored in the repository.

## How it works

**Chat format.** Each row becomes a short conversation, which is the form Ergo is trained and served in:

| Message | Content |
|---|---|
| `system` | the task: classify the message by intent and reply with exactly one label and nothing else, followed by the list of all 77 labels |
| `user` | the customer's message |
| `assistant` | the correct label |

Fine-tuning teaches the model to produce the `assistant` message. Scoring sends the first two messages and compares
the model's reply with the third.

**The label list is in every prompt.** The original model has never seen these labels, so it needs the list to
answer at all. Keeping the same prompt for training and for both scoring runs means the before-and-after difference
comes from the fine-tuning and not from the prompt. The list makes each prompt about 575 tokens long.

**Repeated rows are dropped.** In this dataset, 6 training rows have the same message as a test row. A model trained
on them would have seen those test messages. The script keeps the test split as it is and drops those rows from
training.

**The test split is used whole.** With 3,080 rows, chance alone moves a score by a little over 1 point either way,
so a difference of a few points can be told apart from noise.

## Good to know

- **Measure before you choose.** A first version of this cookbook fine-tuned Ergo to write graph database queries.
  One pass over 37,000 examples changed how the answers were written but not how often they were right, because
  most of the original model's mistakes there came from questions with more than one reasonable reading. Before you
  pay for GPUs, look at what the original model gets wrong on your task
  ([chapter 3](03-measure-the-baseline.md) shows how). Fine-tuning helps when the mistakes follow a pattern that
  examples can teach.

## Troubleshooting

| What you see | Likely cause | Fix |
|---|---|---|
| `ModuleNotFoundError: No module named 'datasets'` | the virtual environment isn't active | `source .venv/bin/activate`, then `pip install -r requirements.txt` |
| A warning about unauthenticated requests to the Hugging Face Hub | no Hugging Face token is set | none needed: the dataset is public. Set `HF_TOKEN` for faster downloads |
| Row counts or SHA-256 values differ | the dataset changed on Hugging Face, or you passed another `--seed` or `--validation-rows` | use the defaults; if the dataset changed, your scores won't be comparable with the ones in this cookbook |
| The download fails | no route to `huggingface.co` | check your network or proxy, then run the script again |
