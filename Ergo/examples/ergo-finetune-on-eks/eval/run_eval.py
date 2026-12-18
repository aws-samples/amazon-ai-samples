#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Ask a model for the answer to each row of an evaluation file, and score the answers.

By default an answer is an intent label (--task labels). For the function-calling use case, pass
--task function-calling: an answer is then a JSON list of tool calls, scored by score_function_calling.py.

Works with any OpenAI-compatible Chat Completions endpoint, so the same script scores Ergo on Amazon Bedrock and
Ergo served from your own cluster:

  # Amazon Bedrock, signing in with an AWS CLI profile
  run_eval.py --data test.jsonl --out runs/bedrock \
      --base-url https://bedrock-runtime.us-west-2.amazonaws.com/openai/v1 \
      --model global.amazon.ergo-1.0 --aws-profile <profile> --aws-region us-west-2 --max-cost 10

  # a model server in your cluster (no key)
  run_eval.py --data test.jsonl --out runs/original --base-url http://localhost:8080/v1 --model ergo

It writes predictions.jsonl (one line per row, appended as answers arrive) and summary.json to --out. A rerun
with the same --out skips rows that already have an answer. No key is ever printed or written.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import score_function_calling  # noqa: E402
from score import labels_in_prompt, normalize, score, summarize  # noqa: E402


def make_client(args):
    import openai

    if args.aws_profile:
        import boto3
        from aws_bedrock_token_generator import BedrockTokenGenerator

        # Use only the named profile: ignore any Bedrock key in the environment, so calls go to the right account.
        os.environ.pop("AWS_BEARER_TOKEN_BEDROCK", None)
        credentials = boto3.Session(profile_name=args.aws_profile).get_credentials()
        if credentials is None:
            sys.exit(f"No credentials found for AWS profile {args.aws_profile!r}")
        api_key = BedrockTokenGenerator().get_token(credentials, args.aws_region)
    elif args.api_key_env:
        api_key = os.environ.get(args.api_key_env) or sys.exit(f"{args.api_key_env} isn't set")
    else:
        api_key = "not-needed"  # a model server without authentication
    return openai.OpenAI(api_key=api_key, base_url=args.base_url, timeout=args.timeout, max_retries=0)


def ask(client, args, row: dict) -> dict:
    """One request, with retries for throttling and capacity errors. Returns the prediction record."""
    import openai

    messages = [m for m in row["messages"] if m["role"] != "assistant"]
    reference = next(m["content"] for m in row["messages"] if m["role"] == "assistant")
    extra = {"reasoning_effort": args.reasoning_effort} if args.reasoning_effort else {}
    if args.no_thinking:  # a self-hosted model server only: the chat template then starts the answer directly
        extra = {"extra_body": {"chat_template_kwargs": {"enable_thinking": False}}}
    started = time.perf_counter()
    for attempt in range(1, args.max_attempts + 1):
        try:
            response = client.chat.completions.create(
                model=args.model, messages=messages, max_completion_tokens=args.max_tokens, **extra
            )
            break
        except (openai.RateLimitError, openai.InternalServerError, openai.APIConnectionError) as err:
            if attempt == args.max_attempts:
                return {"id": row["id"], "error": f"{type(err).__name__}: {str(err)[:200]}"}
            time.sleep(min(2**attempt, 60) + random.random())
        except openai.APIStatusError as err:  # a request the server refused: don't retry
            return {"id": row["id"], "error": f"{type(err).__name__} {err.status_code}: {str(err)[:200]}"}
    choice = response.choices[0]
    prediction = choice.message.content or ""
    usage = response.usage
    if args.task == "function-calling":
        scored = score_function_calling.score(prediction, reference)
    else:
        labels = labels_in_prompt(messages)
        scored = {"valid_label": normalize(prediction) in labels if labels else None, **score(prediction, reference)}
    return {
        "id": row["id"],
        "data_source": row.get("data_source"),
        "prediction": prediction,
        "reference": reference,
        "finish_reason": choice.finish_reason,
        "input_tokens": usage.prompt_tokens if usage else 0,
        "output_tokens": usage.completion_tokens if usage else 0,
        "seconds": round(time.perf_counter() - started, 2),
        **scored,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data", required=True, type=Path, help="evaluation file from prepare_dataset.py")
    parser.add_argument("--out", required=True, type=Path, help="folder for predictions.jsonl and summary.json")
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--aws-profile", help="AWS CLI profile for a short-term Amazon Bedrock key")
    parser.add_argument("--aws-region", default="us-west-2")
    parser.add_argument("--api-key-env", help="environment variable that holds the API key")
    parser.add_argument("--task", choices=["labels", "function-calling"], default="labels",
                        help="how an answer is scored: an intent label (default) or a JSON list of tool calls")
    parser.add_argument("--limit", type=int, help="score only the first N rows")
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--max-tokens", type=int, default=8192, help="output limit; Ergo's thinking counts toward it")
    parser.add_argument("--reasoning-effort", default="medium", help="low|medium|high|xhigh|max, or '' to omit")
    parser.add_argument("--no-thinking", action="store_true",
                        help="self-hosted vLLM only: answer without a thinking step (chat template enable_thinking=false)")
    parser.add_argument("--max-attempts", type=int, default=5)
    parser.add_argument("--timeout", type=float, default=600)
    parser.add_argument("--price-in", type=float, default=1.00, help="USD per 1M input tokens, for the cost estimate")
    parser.add_argument("--price-out", type=float, default=3.00, help="USD per 1M output tokens")
    parser.add_argument("--max-cost", type=float, help="stop sending requests when the estimated cost passes this (USD)")
    args = parser.parse_args()

    rows = [json.loads(line) for line in args.data.read_text(encoding="utf-8").splitlines() if line.strip()]
    if args.limit:
        rows = rows[: args.limit]
    args.out.mkdir(parents=True, exist_ok=True)
    predictions_path = args.out / "predictions.jsonl"
    done: dict[str, dict] = {}
    if predictions_path.exists():
        for line in predictions_path.read_text(encoding="utf-8").splitlines():
            record = json.loads(line)
            if "error" not in record:
                done[record["id"]] = record
    todo = [row for row in rows if row["id"] not in done]
    print(f"{len(rows)} rows, {len(done)} already answered, {len(todo)} to send to {args.model}")

    client = make_client(args) if todo else None
    lock = threading.Lock()
    stop = threading.Event()
    errors: list[dict] = []
    cost = 0.0

    def work(row):
        if stop.is_set():
            return None
        return ask(client, args, row)

    with ThreadPoolExecutor(args.concurrency) as pool, predictions_path.open("a", encoding="utf-8") as out:
        futures = [pool.submit(work, row) for row in todo]
        for n, future in enumerate(as_completed(futures), 1):
            record = future.result()
            if record is None:
                continue
            with lock:
                out.write(json.dumps(record, ensure_ascii=False) + "\n")
                out.flush()
                if "error" in record:
                    errors.append(record)
                else:
                    done[record["id"]] = record
                    cost += (record["input_tokens"] * args.price_in + record["output_tokens"] * args.price_out) / 1e6
                if args.max_cost and cost > args.max_cost and not stop.is_set():
                    stop.set()
                    print(f"Estimated cost ${cost:.2f} passed --max-cost ${args.max_cost:.2f}: stopping.")
            if n % 25 == 0:
                print(f"  {n}/{len(todo)} done, estimated cost so far ${cost:.2f}")

    answered = [done[row["id"]] for row in rows if row["id"] in done]
    if args.task == "function-calling":
        # score again from the saved answers, so that a rerun over an existing --out is scored by this task's rule
        answered = [{**r, **score_function_calling.score(r["prediction"], r["reference"])} for r in answered]
        summarize_rows, extra_counts = score_function_calling.summarize, {}
    else:
        summarize_rows = summarize
        extra_counts = {"not_a_label": sum(1 for r in answered if r.get("valid_label") is False)}
    summary = {
        "model": args.model,
        "base_url": args.base_url,
        "data": args.data.name,
        "reasoning_effort": "" if args.no_thinking else args.reasoning_effort,
        "thinking": not args.no_thinking,
        "task": args.task,
        **summarize_rows(answered),
        "rows_requested": len(rows),
        **extra_counts,
        "errors": len(errors),
        "cut_off_by_output_limit": sum(1 for r in answered if r["finish_reason"] == "length"),
        "input_tokens": sum(r["input_tokens"] for r in answered),
        "output_tokens": sum(r["output_tokens"] for r in answered),
        "estimated_cost_usd_this_run": round(cost, 2),
        "by_data_source": {},
    }
    for source in sorted({r["data_source"] for r in answered if r.get("data_source")}):
        summary["by_data_source"][source] = summarize_rows([r for r in answered if r["data_source"] == source])
    (args.out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k != "by_data_source"}, indent=2))
    if errors:
        print(f"{len(errors)} request(s) failed, for example: {errors[0]['error']}")
        sys.exit(1 if not answered else 0)


if __name__ == "__main__":
    main()
