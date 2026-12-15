# 2. Choose the use case and prepare the data

previous: [1. Before you start](01-before-you-start.md) · next: [3. Measure the baseline](03-measure-the-baseline.md)

Fine-tuning needs a task where the model has room to improve and where you can measure the improvement. This chapter
picks that task, **writing Cypher graph queries from a question**, and turns a public dataset into the files that the
later chapters train on and score with. Everything runs on your own machine.

## Time and cost

- About 10 minutes.
- No AWS cost. The prepared files take about 110 MB of disk.

## Why this task

- **A clear right answer.** A Cypher query can be run against a graph database, so an answer can be checked by what
  it returns, not by how it reads. [Chapter 3](03-measure-the-baseline.md) does that.
- **Room to improve.** Before fine-tuning, Ergo's queries return the right data for about half of the test questions
  (measured in chapter 3).
- **Short examples.** A typical example is a schema of about 1,500 characters, a one-line question and a one-line
  query. Short examples keep GPU memory and training time low.
- **A use on AWS.** Cypher is the language of Neo4j, and Amazon Neptune supports openCypher.

## The dataset

[`neo4j/text2cypher-2024v1`](https://huggingface.co/datasets/neo4j/text2cypher-2024v1) on Hugging Face, released by
Neo4j under the Apache-2.0 license. Each row has:

| Field | What it holds |
|---|---|
| `question` | a question in plain English |
| `schema` | the graph's node labels, relationship types and properties |
| `cypher` | a reference query that answers the question |
| `database_reference_alias` | for about half of the rows, the public Neo4j demo database the query runs on |

It has 39,554 training rows and 4,833 test rows. Review the dataset's license and card before you use it.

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

> `dropped 2020 training rows whose prompt is also in the test split`<br>
> `train.jsonl         37034 rows  sha256 b9c3b11c1e16923e`<br>
> `validation.jsonl      500 rows  sha256 19cf52197d3ccf95`<br>
> `test.jsonl           4833 rows  sha256 1058a05d845c9df0`<br>
> `test_eval.jsonl       600 rows  sha256 bb71be1f55f5240b`

The script uses a fixed seed, so your row counts and SHA-256 values should match these as long as the dataset on
Hugging Face hasn't changed. A second run gives the same files.

## Validation

Run this to look at one training example:

```bash
head -n 1 data/prepared/train.jsonl | python -m json.tool | cut -c1-160
```

It prints one chat with three messages: a `system` message with the task, a `user` message with the schema and the
question, and an `assistant` message with the reference query.

## What was created

| File in `data/prepared/` | Rows | Used for |
|---|---|---|
| `train.jsonl` | 37,034 | fine-tuning |
| `validation.jsonl` | 500 | the loss during fine-tuning; taken out of the training rows |
| `test.jsonl` | 4,833 | the dataset's whole test split, for reference |
| `test_eval.jsonl` | 600 | the before-and-after score: a fixed sample of test rows that name a demo database |

The folder is in `.gitignore`. The data is rebuilt from the public dataset, not stored in the repository.

## How it works

**Chat format.** Each row becomes a short conversation, which is the form Ergo is trained and served in:

| Message | Content |
|---|---|
| `system` | the task: write one Cypher query from the schema, with no explanation and no code fence |
| `user` | `Schema:` followed by the row's schema, then `Question:` followed by the row's question |
| `assistant` | the reference query |

Fine-tuning teaches the model to produce the `assistant` message. Scoring sends the first two messages and compares
the model's reply with the third.

**Repeated rows are dropped.** In this dataset, 2,020 training rows have exactly the same schema and question as a
test row. A model trained on them would have seen the test questions, and its score would look better than it is. The
script keeps the test split as it is and drops those rows from training.

**The scoring sample.** `test_eval.jsonl` holds 600 test rows chosen with the fixed seed from the rows that name a demo
database, because only those can be scored by running the query. Use the same file for every model you compare.

## Troubleshooting

| What you see | Likely cause | Fix |
|---|---|---|
| `ModuleNotFoundError: No module named 'datasets'` | the virtual environment isn't active | `source .venv/bin/activate`, then `pip install -r requirements.txt` |
| A warning about unauthenticated requests to the Hugging Face Hub | no Hugging Face token is set | none needed: the dataset is public. Set `HF_TOKEN` for faster downloads |
| Row counts or SHA-256 values differ | the dataset changed on Hugging Face, or you passed another `--seed`, `--eval-rows` or `--validation-rows` | use the defaults; if the dataset changed, your scores won't be comparable with the ones in this cookbook |
| The download fails | no route to `huggingface.co` | check your network or proxy, then run the script again |
