#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Score the tool calls in one run of run_eval.py, or compare two runs on the same evaluation file.

  score_function_calling.py --before runs/xlam-original
  score_function_calling.py --before runs/xlam-original --after runs/xlam-fine-tuned

An answer is a JSON list of calls: [{"name": ..., "arguments": {...}}, ...]. It is compared with the correct
list as a set, so the order of the calls does not matter. Two numbers per answer:

  strict   1 if every call has the same name and exactly the same arguments, else 0
  lenient  the same, after forgiving how a value is written: 5 and "5", true and "true", letter case, and
           spaces around a text value

An answer that is not a JSON list of calls counts as wrong on both. A Markdown code fence around the list is
removed first. With two runs it also prints how many rows the second run fixed and how many it broke.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import statistics
import sys
from collections import Counter
from pathlib import Path

_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)


def parse_calls(text: str) -> list[dict] | None:
    """The answer as a list of calls, or None when it is not a JSON list of calls."""
    text = (text or "").strip()
    fenced = _FENCE.search(text)
    if fenced:
        text = fenced.group(1).strip()
    try:
        value = json.loads(text)
    except ValueError:
        start, end = text.find("["), text.rfind("]")
        if start < 0 or end <= start:
            return None
        try:
            value = json.loads(text[start : end + 1])
        except ValueError:
            return None
    if isinstance(value, dict):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(call, dict) and "name" in call for call in value):
        return None
    return value


def loose(value):
    """A value with the differences in how it is written removed."""
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, (int, float)):
        return repr(float(value))
    if isinstance(value, str):
        text = value.strip().lower()
        try:
            return repr(float(text))
        except ValueError:
            return text
    if isinstance(value, list):
        return [loose(item) for item in value]
    if isinstance(value, dict):
        return {key: loose(item) for key, item in value.items()}
    return value


def call_key(call: dict, lenient: bool) -> str:
    arguments = call.get("arguments") or {}
    if not isinstance(arguments, dict):
        arguments = {"_": arguments}
    if lenient:
        arguments = loose(arguments)
    return json.dumps([call.get("name"), arguments], sort_keys=True, ensure_ascii=False)


def score(prediction: str, reference: str) -> dict:
    """Score one answer against the correct list of calls."""
    correct = json.loads(reference)
    calls = parse_calls(prediction)
    if calls is None:
        return {"strict": 0, "lenient": 0, "category": "not a JSON list of calls"}
    strict = Counter(call_key(c, False) for c in calls) == Counter(call_key(c, False) for c in correct)
    lenient = strict or Counter(call_key(c, True) for c in calls) == Counter(call_key(c, True) for c in correct)
    if strict:
        category = "correct"
    elif lenient:
        category = "same call, different value format"
    elif Counter(c.get("name") for c in calls) != Counter(c.get("name") for c in correct):
        category = "wrong tools or number of calls"
    else:
        category = "right tools, wrong arguments"
    return {"strict": int(strict), "lenient": int(lenient), "category": category}


def summarize(scores: list[dict]) -> dict:
    """Count a list of scores. The two `_pct` values are percentages."""
    n = len(scores)
    strict, lenient = sum(s["strict"] for s in scores), sum(s["lenient"] for s in scores)
    return {
        "rows": n,
        "strict_correct": strict,
        "strict_pct": round(100 * strict / n, 1) if n else 0.0,
        "lenient_correct": lenient,
        "lenient_pct": round(100 * lenient / n, 1) if n else 0.0,
    }


def load(folder: Path) -> dict[str, dict]:
    """The answered rows of one run, by row ID, each with its score."""
    rows = {}
    for line in (folder / "predictions.jsonl").read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        if "error" not in record:
            rows[record["id"]] = {**record, **score(record["prediction"], record["reference"])}
    return rows


def describe(name: str, rows: list[dict]) -> str:
    n = len(rows)
    strict, lenient = sum(r["strict"] for r in rows), sum(r["lenient"] for r in rows)
    return (f"{name:<8}strict {strict} of {n} ({100 * strict / n:.1f}%) | lenient {lenient} ({100 * lenient / n:.1f}%) | "
            f"median output tokens {statistics.median(r['output_tokens'] for r in rows):g} | "
            f"median seconds {statistics.median(r['seconds'] for r in rows):g}")


def categories(rows: list[dict]) -> str:
    return "\n".join(f"  {n:>4}  {category}" for category, n in Counter(r["category"] for r in rows).most_common())


def paired(before: list[dict], after: list[dict], field: str) -> str:
    """Fixed and broken counts, and the z value of a sign test on them (McNemar's test without correction)."""
    fixed = sum(1 for b, a in zip(before, after) if a[field] and not b[field])
    broken = sum(1 for b, a in zip(before, after) if b[field] and not a[field])
    z = (fixed - broken) / math.sqrt(fixed + broken) if fixed + broken else 0.0
    return f"{field}: fixed {fixed}, broken {broken}, z = {z:.1f}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--before", required=True, type=Path, help="run folder of the first model")
    parser.add_argument("--after", type=Path, help="run folder of the second model; leave out to score one run")
    args = parser.parse_args()

    before = load(args.before)
    if args.after is None:
        rows = [before[i] for i in sorted(before)]
        print(describe("run", rows))
        print(categories(rows))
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
    print(paired(b, a, "strict"))
    print(paired(b, a, "lenient"))
    print("(larger than chance: |z| of 2 or more is a real difference)")
    print("answers, before:")
    print(categories(b))
    print("answers, after:")
    print(categories(a))


if __name__ == "__main__":
    main()
