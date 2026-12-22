#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Turn the Banking77 dataset into chat-format files for fine-tuning and scoring.

Reads PolyAI/banking77 from Hugging Face (CC-BY-4.0) and writes three JSON Lines files:

  train.jsonl       training rows
  validation.jsonl  rows held out of the training split, for the loss during training
  test.jsonl        the dataset's whole test split, used for the before-and-after score

Any training row whose message also appears in the test split is dropped, so the model is never trained on a
message it is later scored on.

Each line is {"id", "data_source", "messages"}. `messages` is a chat: a system prompt with the task and the list
of labels, a user turn with the customer's message, and an assistant turn with the correct label.
The same seed always gives the same files; the script prints a SHA-256 of each file so you can check.

usage: prepare_dataset.py --out <folder> [--validation-rows 500] [--seed 1234]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
from pathlib import Path

DATASET = "PolyAI/banking77"

INSTRUCTION = (
    "Classify the customer's banking message by intent. Reply with exactly one label from the list and nothing else."
)


def system_prompt(labels: list[str]) -> str:
    return INSTRUCTION + "\n\nLabels:\n" + "\n".join(labels)


def to_chat(split: str, index: int, row: dict, labels: list[str], system: str) -> dict:
    """One dataset row as a chat example."""
    return {
        "id": f"banking77-{split}-{index}",
        "data_source": "banking77",
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": row["text"]},
            {"role": "assistant", "content": labels[row["label"]]},
        ],
    }


def message_key(chat: dict) -> str:
    return chat["messages"][1]["content"].strip().lower()


def write_jsonl(path: Path, rows: list[dict]) -> str:
    text = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    path.write_text(text, encoding="utf-8")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", required=True, type=Path, help="folder to write the files to")
    parser.add_argument("--validation-rows", type=int, default=500)
    parser.add_argument("--seed", type=int, default=1234)
    args = parser.parse_args()

    from datasets import load_dataset  # imported here so --help works without the package

    dataset = load_dataset(DATASET)
    labels = dataset["train"].features["label"].names
    system = system_prompt(labels)
    train = [to_chat("train", i, row, labels, system) for i, row in enumerate(dataset["train"])]
    test = [to_chat("test", i, row, labels, system) for i, row in enumerate(dataset["test"])]

    test_messages = {message_key(chat) for chat in test}
    kept = [chat for chat in train if message_key(chat) not in test_messages]
    print(f"dropped {len(train) - len(kept)} training rows whose message is also in the test split")
    random.Random(args.seed).shuffle(kept)
    validation, train = kept[: args.validation_rows], kept[args.validation_rows :]

    args.out.mkdir(parents=True, exist_ok=True)
    for name, rows in (("train", train), ("validation", validation), ("test", test)):
        digest = write_jsonl(args.out / f"{name}.jsonl", rows)
        print(f"{name + '.jsonl':<18}{len(rows):>6} rows  sha256 {digest}")
    print(f"{len(labels)} labels")


if __name__ == "__main__":
    main()
