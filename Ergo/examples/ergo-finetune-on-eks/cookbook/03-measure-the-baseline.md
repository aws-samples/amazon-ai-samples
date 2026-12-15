# 3. Measure the baseline

previous: [2. Choose the use case and prepare the data](02-choose-the-use-case-and-prepare-the-data.md) · next: [4. Build the training image and rehearse on a small model](04-build-the-training-image-and-rehearse.md)

Before you fine-tune, measure how well Ergo does the task as it is. This chapter builds the score that later chapters
repeat on the fine-tuned model, and gets a first number from Ergo on Amazon Bedrock, with no GPU.

The Bedrock number tells you whether the task has room to improve before you pay for GPUs. The "before" number of the
final comparison is measured again later on the same weights that you fine-tune.

## Time and cost

- About 15 minutes.
- About $2 of Amazon Bedrock usage for the 600 questions: about 750,000 input tokens and 320,000 output tokens at the
  Global profile's prices. See [Amazon Bedrock pricing](https://aws.amazon.com/bedrock/pricing/).

## Before you start

- [Chapter 2](02-choose-the-use-case-and-prepare-the-data.md) is done: `data/prepared/test_eval.jsonl` exists and
  the virtual environment is active.
- You have access to Ergo 1.0 on Amazon Bedrock with the IAM permissions in
  [step 1.2 of the Ergo guide](../../../README.md#12-iam-permissions), through an AWS CLI profile.
- Your machine can reach `demo.neo4jlabs.com` on port 7687. Step 3 runs queries on Neo4j's public demo databases.

## How an answer is scored

| Score | An answer counts as correct when | What it tells you |
|---|---|---|
| **Execution, strict** | its query returns exactly the rows that the reference query returns | the answer is right |
| **Execution, lenient** | as strict, but the answer may return extra columns, such as a count next to a list | the answer is right, with more than was asked |
| **Text, exact** | its query is the reference query, after removing differences in spacing, letter case and quotes | the answer is written the way the dataset writes it |

Use **execution, strict** as the main number. Two different queries can both be right, so the text score is low even
for a good model; it measures style.

For the execution scores, row order, column names and column order are ignored. A row is left out when its reference
query can't be used: it fails, returns nothing, or returns more than 1,000 rows.

## Step 1: Run the scorer's tests

```bash
python -m pytest eval -q
```

**Expected output:**

> `38 passed in 0.04s`

The tests need no network and no model. They check, for example, that a reference query scores full marks against
itself, that a query with a writing clause is blocked, and that extra columns pass only the lenient score.

## Step 2: Ask Ergo on Amazon Bedrock

Set the Region and your AWS CLI profile, then run the evaluation. Replace `<your-profile>`:

```bash
export BEDROCK_REGION=us-west-2
python eval/run_eval.py \
  --data data/prepared/test_eval.jsonl --out runs/bedrock-baseline \
  --base-url https://bedrock-runtime.$BEDROCK_REGION.amazonaws.com/openai/v1 \
  --model global.amazon.ergo-1.0 \
  --aws-profile <your-profile> --aws-region $BEDROCK_REGION --max-cost 10
```

The script creates a short-term Bedrock API key from the profile, sends 8 questions at a time, and stops sending if
the estimated cost passes `--max-cost`. It takes about 3 minutes. If you have a Bedrock API key in
`AWS_BEARER_TOKEN_BEDROCK`, pass `--api-key-env AWS_BEARER_TOKEN_BEDROCK` in place of the two `--aws-` options.

**Example output** (your token counts, cost and similarity will differ a little):

> `600 rows, 0 already answered, 600 to send to global.amazon.ergo-1.0`<br>
> `  25/600 done, estimated cost so far $0.09`<br>
> `  ...`<br>
> `  600/600 done, estimated cost so far $1.72`<br>
> `  "rows": 600,`<br>
> `  "exact_pct": 5.5,`<br>
> `  "similarity": 0.7623,`<br>
> `  "errors": 0,`<br>
> `  "cut_off_by_output_limit": 2,`<br>
> `  "input_tokens": 751462,`<br>
> `  "output_tokens": 322739,`<br>
> `  "estimated_cost_usd_this_run": 1.72`

`exact_pct` is the text score. `errors` must be 0. If the run stops part-way, run the same command again: it keeps the
answers it has and sends only the rest.

## Step 3: Run the answers

```bash
python eval/execution_score.py \
  --predictions runs/bedrock-baseline/predictions.jsonl \
  --data data/prepared/test_eval.jsonl \
  --reference-cache runs/reference_results.json
```

For each row, this runs the reference query and Ergo's query on the row's demo database and compares the results. It
takes a few minutes. `--reference-cache` keeps the reference results in a file, so later runs compare against the
same data and send half as many queries.

**Example output** (your numbers will differ by a few points; see "Reading the result"):

> `600 answers have a demo database; running them against neo4j+s://demo.neo4jlabs.com:7687`<br>
> `  "rows_with_a_database": 600,`<br>
> `  "rows_scored": 522,`<br>
> `  "rows_skipped": 78,`<br>
> `  "correct": 252,`<br>
> `  "execution_pct": 48.3,`<br>
> `  "execution_lenient_pct": 57.9,`<br>
> `  "wrong_reasons": {"different rows": 209, "same rows plus extra columns": 50, "answer too_many_rows": 6, ...},`<br>
> `  "skipped_reasons": {"reference too_many_rows": 42, "reference returns nothing": 36}`

## Validation

Run this to print the three scores together:

```bash
python - <<'EOF'
import json
text = json.load(open("runs/bedrock-baseline/summary.json"))
run = json.load(open("runs/bedrock-baseline/execution_summary.json"))
print(f"execution strict {run['execution_pct']}%  lenient {run['execution_lenient_pct']}%  "
      f"on {run['rows_scored']} rows | text exact {text['exact_pct']}% | request errors {text['errors']}")
EOF
```

**Example output:**

> `execution strict 48.3%  lenient 57.9%  on 522 rows | text exact 5.5% | request errors 0`

The chapter is done when `request errors` is 0 and more than 500 rows were scored.

## Reading the result

Two runs of this chapter on the same 600 questions gave:

| Run | Execution, strict | Execution, lenient | Text, exact |
|---|---|---|---|
| 1 | 46.4% (242 of 522) | 56.9% | 5.5% |
| 2 | 48.3% (252 of 522) | 57.9% | 5.5% |

- **About half of Ergo's answers return the right data,** so the task has room to improve. Nearly all of its queries
  run: in run 2, 4 of 522 failed with an error.
- **The score moves by about 2 points between runs,** because Ergo doesn't give the same answer every time. With 522
  rows, chance alone also moves a score by about 4 points either way. Treat a before-and-after difference smaller than
  that as no difference.
- **The text score is low because style differs, not because the answers are wrong.** Ergo names variables and lays
  out queries differently from the dataset.

These numbers are observations from two runs, given so that you can tell whether your own run behaves normally. They
are not a benchmark.

## What was created

| File | What it holds |
|---|---|
| `runs/bedrock-baseline/predictions.jsonl` | one line per question: Ergo's query, the reference query, tokens, time and the text score |
| `runs/bedrock-baseline/summary.json` | the text score, token totals and estimated cost |
| `runs/bedrock-baseline/execution.jsonl` | one line per question: correct, wrong or skipped, and why |
| `runs/bedrock-baseline/execution_summary.json` | the two execution scores and the reasons |
| `runs/reference_results.json` | what each reference query returned |

The `runs/` folder is in `.gitignore`.

## How it works

**One script for every model.** `run_eval.py` calls an OpenAI-compatible Chat Completions endpoint. Here that is
Amazon Bedrock. Later it is the model server in your cluster, with only `--base-url` and `--model` changed, so the
"before" and "after" scores come from the same code.

**The demo databases.** Neo4j hosts public, read-only copies of the graphs that the dataset's questions are about, at
`demo.neo4jlabs.com`. For each database, the user name, the password and the database name are the same word, for
example `movies`. They are a third-party service: the scores depend on it being reachable, and its data could change.

**Running model-written queries safely.** Ergo's queries are untrusted input. The script sends each one in a
read-only transaction with a 30-second limit, and does not send a query that contains a writing clause such as
`CREATE`, `DELETE` or `SET`; that answer counts as wrong. The demo users are read-only as well.

## Limits of the score

- **Ties.** A question such as "the top 5 by rating" has more than one right answer when ratings tie. A correct query
  can return 5 other rows than the reference and be marked wrong. This affects every model you score in the same way.
- **The reference can be wrong.** A few reference queries don't answer their question. Rows whose reference returns
  nothing are skipped; others remain.
- **Only half of the test rows can be run.** Rows without a demo database have only a text score.

## Troubleshooting

| What you see | Likely cause | Fix |
|---|---|---|
| `ProfileNotFound` or `No credentials found for AWS profile ...` | the profile name is wrong, or its sign-in expired | check `aws sts get-caller-identity --profile <your-profile>` |
| Every request fails with `PermissionDeniedError 403` or `NotFoundError 404` | the account has no access to Ergo, or the model ID or Region is wrong | see [step 1.2 of the Ergo guide](../../../README.md#12-iam-permissions); use `global.amazon.ergo-1.0` |
| `errors` is above 0 with `RateLimitError` | Bedrock is throttling | run the same command again with `--concurrency 4`; answered rows are kept |
| `cut_off_by_output_limit` is high | the output limit is too small for Ergo's reasoning | keep `--max-tokens` at 8192 or higher |
| `Estimated cost ... passed --max-cost` | the cost limit was reached | raise `--max-cost` and run again; answered rows are kept |
| `execution_score.py` fails with `ServiceUnavailable` or times out | `demo.neo4jlabs.com:7687` isn't reachable from your network | try another network; the text score in `summary.json` needs no database |
| `rows_skipped` is much higher than 78 | the demo server is slow or a database is offline | run step 3 again later; delete `runs/reference_results.json` first so failed references are retried |
