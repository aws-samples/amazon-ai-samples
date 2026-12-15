#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Turn the text-to-Cypher dataset into chat-format files for fine-tuning and scoring.

Reads neo4j/text2cypher-2024v1 from Hugging Face (Apache-2.0) and writes four JSON Lines files:

  train.jsonl       training rows
  validation.jsonl  rows held out of the training split, for the loss during training
  test.jsonl        the dataset's whole test split
  test_eval.jsonl   a fixed sample of the test rows that name a Neo4j demo database, used for the
                    before-and-after score (eval/execution_score.py runs those queries)

The dataset repeats some test prompts in its training split. Training on them would inflate the score, so any
training row whose schema and question also appear in the test split is dropped.

Each line is {"id", "data_source", "database", "messages"}. `messages` is a chat: a system prompt with the task,
a user turn with the graph schema and the question, and an assistant turn with the reference Cypher query.
The same seed always gives the same files; the script prints a SHA-256 of each file so you can check.

usage: prepare_dataset.py --out <folder> [--eval-rows 600] [--validation-rows 500] [--seed 1234]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
from pathlib import Path

DATASET = "neo4j/text2cypher-2024v1"

SYSTEM_PROMPT = (
    "You write Cypher queries for a Neo4j graph database. Use only the node labels, relationship types and "
    "properties in the schema. Reply with one Cypher query and nothing else: no explanation and no code fence."
)


def to_chat(row: dict) -> dict:
    """One dataset row as a chat example."""
    user = f"Schema:\n{row['schema'].strip()}\n\nQuestion: {row['question'].strip()}"
    return {
        "id": row["instance_id"],
        "data_source": row["data_source"],
        "database": row["database_reference_alias"],
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user},
            {"role": "assistant", "content": row["cypher"].strip()},
        ],
    }


def write_jsonl(path: Path, rows: list[dict]) -> str:
    """Write rows as JSON Lines and return the file's SHA-256."""
    text = "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows)
    path.write_text(text, encoding="utf-8")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", required=True, type=Path, help="folder for the output files")
    parser.add_argument("--eval-rows", type=int, default=600, help="rows sampled for scoring, from test rows with a demo database")
    parser.add_argument("--validation-rows", type=int, default=500, help="rows held out of the training split")
    parser.add_argument("--seed", type=int, default=1234)
    parser.add_argument("--cache-dir", type=Path, default=None, help="Hugging Face cache folder")
    args = parser.parse_args()

    from datasets import load_dataset  # imported here so --help works without the package

    dataset = load_dataset(DATASET, cache_dir=str(args.cache_dir) if args.cache_dir else None)
    train = sorted((to_chat(row) for row in dataset["train"]), key=lambda r: r["id"])
    test = sorted((to_chat(row) for row in dataset["test"]), key=lambda r: r["id"])

    # Keep the test split as it is, and drop training rows that have the same prompt as a test row.
    test_prompts = {row["messages"][1]["content"] for row in test}
    before = len(train)
    train = [row for row in train if row["messages"][1]["content"] not in test_prompts]
    print(f"dropped {before - len(train)} training rows whose prompt is also in the test split")

    rng = random.Random(args.seed)
    rng.shuffle(train)
    validation, train = train[: args.validation_rows], train[args.validation_rows :]
    with_database = [row for row in test if row["database"]]  # only these can be scored by running the query
    test_eval = sorted(rng.sample(with_database, args.eval_rows), key=lambda r: r["id"])

    args.out.mkdir(parents=True, exist_ok=True)
    for name, rows in [("train", train), ("validation", validation), ("test", test), ("test_eval", test_eval)]:
        digest = write_jsonl(args.out / f"{name}.jsonl", rows)
        print(f"{name + '.jsonl':<18}{len(rows):>7} rows  sha256 {digest[:16]}")


if __name__ == "__main__":
    main()
