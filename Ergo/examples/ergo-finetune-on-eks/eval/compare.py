#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Compare two scoring runs of run_eval.py on the same evaluation file, row by row.

  compare.py --before runs/original --after runs/fine-tuned
  compare.py --before runs/bedrock-baseline          # one run: its score and its most common mistakes

Prints the two scores, how many rows the second run fixed and how many it broke, whether that difference is
larger than chance, the length and time of the answers, and the label pairs each run confuses most often.
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from score import normalize  # noqa: E402


def load(folder: Path) -> dict[str, dict]:
    """The answered rows of one run, by row ID. A later line for the same row replaces an earlier one."""
    rows = {}
    for line in (folder / "predictions.jsonl").read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        if "error" not in record:
            rows[record["id"]] = record
    return rows


def paired(before: list[int], after: list[int]) -> dict:
    """Fixed and broken counts, and the z value of a sign test on them (McNemar's test without correction)."""
    fixed = sum(1 for b, a in zip(before, after) if a and not b)
    broken = sum(1 for b, a in zip(before, after) if b and not a)
    z = (fixed - broken) / math.sqrt(fixed + broken) if fixed + broken else 0.0
    return {"fixed": fixed, "broken": broken, "z": round(z, 1)}


def describe(name: str, rows: list[dict]) -> str:
    correct = sum(r["exact"] for r in rows)
    labels = {normalize(r["reference"]) for r in rows}  # every label that occurs in the evaluation file
    not_a_label = sum(1 for r in rows if normalize(r["prediction"]) not in labels)
    return (f"{name:<8}{correct:>6} of {len(rows)} correct ({100 * correct / len(rows):.1f}%) | "
            f"median output tokens {statistics.median(r['output_tokens'] for r in rows):g} | "
            f"median seconds {statistics.median(r['seconds'] for r in rows):g} | "
            f"answers that are not a label {not_a_label}")


def confusions(rows: list[dict], top: int) -> list[str]:
    pairs = Counter((r["reference"], r["prediction"].strip()[:60]) for r in rows if not r["exact"])
    return [f"  {n:>3}  {reference}  ->  {prediction or '(empty)'}" for (reference, prediction), n in pairs.most_common(top)]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--before", required=True, type=Path, help="run folder of the first model")
    parser.add_argument("--after", type=Path, help="run folder of the second model; leave out to describe one run")
    parser.add_argument("--top", type=int, default=5, help="how many confused label pairs to print for each run")
    args = parser.parse_args()

    before = load(args.before)
    if args.after is None:
        rows = [before[i] for i in sorted(before)]
        print(describe("run", rows))
        print("most common mistakes (correct label -> answer):")
        print("\n".join(confusions(rows, args.top)))
        return
    after = load(args.after)
    ids = sorted(set(before) & set(after))
    if not ids:
        sys.exit("The two runs have no answered rows in common.")
    if len(ids) < max(len(before), len(after)):
        print(f"note: comparing the {len(ids)} rows both runs answered (before {len(before)}, after {len(after)})")
    b, a = [before[i] for i in ids], [after[i] for i in ids]
    print(describe("before", b))
    print(describe("after", a))
    result = paired([r["exact"] for r in b], [r["exact"] for r in a])
    verdict = "larger than chance" if abs(result["z"]) >= 2 else "within chance"
    print(f"fixed {result['fixed']}, broken {result['broken']}, z = {result['z']} ({verdict}: |z| of 2 or more is a real difference)")
    for name, rows in (("before", b), ("after", a)):
        print(f"most common mistakes, {name} (correct label -> answer):")
        print("\n".join(confusions(rows, args.top)))


if __name__ == "__main__":
    main()
