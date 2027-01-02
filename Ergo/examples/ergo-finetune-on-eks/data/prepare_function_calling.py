#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Turn the xLAM function-calling dataset into chat-format files for fine-tuning and scoring.

Reads xlam_function_calling_60k.json, the data file of Salesforce/xlam-function-calling-60k on Hugging Face
(CC-BY-4.0; you accept the dataset's terms on its page before you can download it), and writes three JSON Lines
files:

  xlam_train.jsonl       training rows
  xlam_validation.jsonl  rows held out of training, for the loss during training
  xlam_test.jsonl        rows held out of training, used for the before-and-after score

Any training row whose request also appears in the test file is dropped, so the model is never trained on a
request it is later scored on.

Each line is {"id", "data_source", "messages"}. `messages` is a chat: a system prompt with the task and the
available tools as JSON, a user turn with the request, and an assistant turn with the correct tool calls as a
JSON list. The same seed always gives the same files; the script prints a SHA-256 of each file so you can check.

usage: prepare_function_calling.py --source <xlam_function_calling_60k.json> --out <folder>
                                   [--train-rows 10000] [--validation-rows 300] [--test-rows 1000] [--seed 1234]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
from pathlib import Path

INSTRUCTION = (
    "You are given a user request and a list of available tools. Decide which tools to call and with which "
    "arguments. Reply with a JSON list of tool calls, each of the form "
    '{"name": "<tool name>", "arguments": {"<argument>": <value>}}. Use only the tools listed, include one call '
    "for each action the request needs, and reply with the JSON list and nothing else.\n\nTools:\n"
)


def to_chat(row: dict) -> dict:
    """One dataset row as a chat example. The dataset stores the tools and the answers as JSON strings."""
    tools, answers = json.loads(row["tools"]), json.loads(row["answers"])
    return {
        "id": f"xlam-{row['id']}",
        "data_source": "xlam",
        "messages": [
            {"role": "system", "content": INSTRUCTION + json.dumps(tools, ensure_ascii=False)},
            {"role": "user", "content": row["query"]},
            {"role": "assistant", "content": json.dumps(answers, ensure_ascii=False)},
        ],
    }


def request_key(chat: dict) -> str:
    return chat["messages"][1]["content"].strip().lower()


def write_jsonl(path: Path, rows: list[dict]) -> str:
    text = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    path.write_text(text, encoding="utf-8")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", required=True, type=Path, help="xlam_function_calling_60k.json from the dataset")
    parser.add_argument("--out", required=True, type=Path, help="folder to write the files to")
    parser.add_argument("--train-rows", type=int, default=10000)
    parser.add_argument("--validation-rows", type=int, default=300)
    parser.add_argument("--test-rows", type=int, default=1000)
    parser.add_argument("--seed", type=int, default=1234)
    args = parser.parse_args()

    rows = [to_chat(row) for row in json.loads(args.source.read_text(encoding="utf-8"))]
    random.Random(args.seed).shuffle(rows)
    test = rows[: args.test_rows]
    test_requests = {request_key(chat) for chat in test}
    rest = [chat for chat in rows[args.test_rows :] if request_key(chat) not in test_requests]
    print(f"dropped {len(rows) - args.test_rows - len(rest)} training rows whose request is also in the test file")
    validation = rest[: args.validation_rows]
    train = rest[args.validation_rows : args.validation_rows + args.train_rows]

    args.out.mkdir(parents=True, exist_ok=True)
    for name, part in (("train", train), ("validation", validation), ("test", test)):
        digest = write_jsonl(args.out / f"xlam_{name}.jsonl", part)
        print(f"{'xlam_' + name + '.jsonl':<24}{len(part):>6} rows  sha256 {digest}")


if __name__ == "__main__":
    main()
