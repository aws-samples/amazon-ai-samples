#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Score a model's intent label against the correct label.

One number per answer:

  exact   1 if the answer is the correct label after normalizing, else 0

Normalizing removes differences that don't change which label was meant: a Markdown code fence, surrounding
quotes or backticks, spaces and line breaks around the label, and letter case. Anything else, such as a
sentence that contains the label, counts as wrong: the task asks for the label and nothing else.

It is the same for every model you score, which is what a before-and-after comparison needs.
"""

from __future__ import annotations

import re

_FENCE = re.compile(r"^```[a-zA-Z]*\s*\n(.*?)\n?```\s*$", re.S)


def normalize(answer: str) -> str:
    """Return the answer in a canonical text form."""
    text = answer.strip()
    fenced = _FENCE.match(text)
    if fenced:
        text = fenced.group(1)
    return " ".join(text.strip().strip("`'\"").lower().split())


def labels_in_prompt(messages: list[dict]) -> set[str]:
    """The labels listed after 'Labels:' in the system prompt, normalized. Empty if there is no such list."""
    for message in messages:
        if message["role"] == "system" and "Labels:\n" in message["content"]:
            listed = message["content"].split("Labels:\n", 1)[1]
            return {normalize(line) for line in listed.splitlines() if line.strip()}
    return set()


def score(prediction: str, reference: str) -> dict:
    """Score one answer against the correct label."""
    return {"exact": int(normalize(prediction) == normalize(reference) and bool(reference.strip()))}


def summarize(scores: list[dict]) -> dict:
    """Count a list of scores. `exact_pct` is a percentage."""
    n = len(scores)
    correct = sum(s["exact"] for s in scores)
    return {"rows": n, "correct": correct, "exact_pct": round(100 * correct / n, 1) if n else 0.0}
