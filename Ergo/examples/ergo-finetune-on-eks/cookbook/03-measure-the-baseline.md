# 3. Measure the baseline

previous: [2. Choose the use case and prepare the data](02-choose-the-use-case-and-prepare-the-data.md) · next: [4. Build the training image](04-build-the-training-image.md)

Before you fine-tune, measure how well Ergo does the task as it is. This chapter sets up the score that later
chapters repeat on the fine-tuned model, and gets a first number from Ergo on Amazon Bedrock, with no GPU.

The Bedrock number tells you whether the task has room to improve before you pay for GPUs. It is not the "before"
number of the final comparison. That one is measured in [chapter 7](07-score-the-original-model.md), on the same
4-bit weights and the same model server as the fine-tuned model.

## Time and cost

- About 15 minutes.
- About $4 of Amazon Bedrock usage for the 3,080 test messages: about 1.8 million input tokens and 800,000 output
  tokens at the Global profile's prices. See [Amazon Bedrock pricing](https://aws.amazon.com/bedrock/pricing/).

## Before you start

- [Chapter 2](02-choose-the-use-case-and-prepare-the-data.md) is done: `data/prepared/test.jsonl` exists and the
  virtual environment is active.
- You have access to Ergo 1.0 on Amazon Bedrock with the IAM permissions in
  [step 1.2 of the Ergo guide](../../../README.md#12-iam-permissions), through an AWS CLI profile.

## How an answer is scored

An answer is correct when it is the message's label, and nothing else. Differences that don't change which label
was meant are ignored: letter case, spaces around the label, and surrounding quotes, backticks or a code fence. A
sentence that contains the right label counts as wrong, because the task asks for the label alone.

The score is the percentage of correct answers. Two more numbers are worth reading with it:

| Number | What it tells you |
|---|---|
| `not_a_label` | how many answers were not one of the 77 labels at all |
| `output_tokens` | how much the model wrote, reasoning included. It drives the time and cost of each answer |

## Step 1: Run the scorer's tests

```bash
python -m pytest eval -q
```

**Expected output:**

> `26 passed in 0.08s`

The tests need no network and no model. They check, for example, that a label scores full marks against itself,
that quotes and letter case don't matter, and that a sentence around the label is marked wrong.

## Step 2: Ask Ergo on Amazon Bedrock

Set the Region and your AWS CLI profile, then run the evaluation. Replace `<your-profile>`:

```bash
export BEDROCK_REGION=us-west-2
python eval/run_eval.py \
  --data data/prepared/test.jsonl --out runs/bedrock-baseline \
  --base-url https://bedrock-runtime.$BEDROCK_REGION.amazonaws.com/openai/v1 \
  --model global.amazon.ergo-1.0 \
  --aws-profile <your-profile> --aws-region $BEDROCK_REGION --max-cost 10
```

The script creates a short-term Bedrock API key from the profile, sends 8 messages at a time, and stops sending if
the estimated cost passes `--max-cost`. It took 9 minutes here. If you have a Bedrock API key in
`AWS_BEARER_TOKEN_BEDROCK`, pass `--api-key-env AWS_BEARER_TOKEN_BEDROCK` in place of the two `--aws-` options.

To try it on a few rows first, add `--limit 20`. A later run without `--limit` keeps those 20 answers and sends
the rest.

**Example output**, shortened (your token counts, cost and score will differ a little):

> `3080 rows, 0 already answered, 3080 to send to global.amazon.ergo-1.0`<br>
> `  25/3080 done, estimated cost so far $0.03`<br>
> `  ...`<br>
> `  3075/3080 done, estimated cost so far $4.21`<br>
> `  "rows": 3080,`<br>
> `  "correct": 2549,`<br>
> `  "exact_pct": 82.8,`<br>
> `  "rows_requested": 3080,`<br>
> `  "not_a_label": 1,`<br>
> `  "errors": 0,`<br>
> `  "cut_off_by_output_limit": 0,`<br>
> `  "input_tokens": 1825945,`<br>
> `  "output_tokens": 797297,`<br>
> `  "estimated_cost_usd_this_run": 4.22`

`exact_pct` is the score. `errors` must be 0. If the run stops part-way, run the same command again: it keeps the
answers it has and sends only the rest.

## Step 3: Look at the mistakes

```bash
python eval/compare.py --before runs/bedrock-baseline
```

**Example output:**

> `run       2549 of 3080 correct (82.8%) | median output tokens 126 | median seconds 1.11 | answers that are not a label 1`<br>
> `most common mistakes (correct label -> answer):`<br>
> `   23  order_physical_card  ->  get_physical_card`<br>
> `   22  get_physical_card  ->  change_pin`<br>
> `   12  beneficiary_not_allowed  ->  failed_transfer`<br>
> `   11  direct_debit_payment_not_recognised  ->  card_payment_not_recognised`<br>
> `   11  declined_transfer  ->  declined_card_payment`

## Validation

The chapter is done when the summary shows `"rows": 3080` and `"errors": 0`.

## Reading the result

- **Ergo picks the right label for about 83% of the messages,** so about 530 of the 3,080 are wrong and the task
  has room to improve.
- **The mistakes follow patterns.** Ergo nearly always answers with a real label (1 answer of 3,080 was not one).
  It picks a neighbouring label: `get_physical_card` where the dataset says `order_physical_card`, for example.
  The label names alone don't say where the dataset draws that line. Training examples do, which is why this task
  suits fine-tuning.
- **Ergo reasons before it answers.** The median answer used 126 output tokens for a label of about 5 tokens. The
  rest is reasoning, which you pay for and wait for.

These numbers are observations from one run, given so that you can tell whether your own run behaves normally. They
are not a benchmark.

## What was created

| File | What it holds |
|---|---|
| `runs/bedrock-baseline/predictions.jsonl` | one line per message: Ergo's answer, the correct label, tokens, time and the score |
| `runs/bedrock-baseline/summary.json` | the score, token totals and estimated cost |

The `runs/` folder is in `.gitignore`.

## How it works

**One script for every model.** `run_eval.py` calls an OpenAI-compatible Chat Completions endpoint. Here that is
Amazon Bedrock. Later it is the model server in your cluster, with only `--base-url` and `--model` changed, so the
"before" and "after" scores come from the same code.

**Answers vary from run to run.** The script doesn't set a temperature, so Ergo may answer the same message
differently in two runs. On 3,080 messages, expect the score to move by about 1 point between runs.

**Why this isn't the final "before" number.** Amazon Bedrock may serve a different build of the weights than
the 4-bit one that this cookbook fine-tunes. To compare like with like, chapter 7 scores the original
4-bit weights on the same vLLM server that later serves the fine-tuned ones. Here that gave 82.6%, close to the
82.8% from Bedrock.

## Troubleshooting

| What you see | Likely cause | Fix |
|---|---|---|
| `ProfileNotFound` or `No credentials found for AWS profile ...` | the profile name is wrong, or its sign-in expired | check `aws sts get-caller-identity --profile <your-profile>` |
| Every request fails with `PermissionDeniedError 403` or `NotFoundError 404` | the account has no access to Ergo, or the model ID or Region is wrong | see [step 1.2 of the Ergo guide](../../../README.md#12-iam-permissions); use `global.amazon.ergo-1.0` |
| Requests fail with `AuthenticationError 401` part-way through | the short-term key or the profile's sign-in expired | sign in again and run the same command; answered rows are kept |
| `errors` is above 0 with `RateLimitError` | Bedrock is throttling | run the same command again with `--concurrency 4`; answered rows are kept |
| `cut_off_by_output_limit` is high | the output limit is too small for Ergo's reasoning | keep `--max-tokens` at 8192 or higher |
| `Estimated cost ... passed --max-cost` | the cost limit was reached | raise `--max-cost` and run again; answered rows are kept |
