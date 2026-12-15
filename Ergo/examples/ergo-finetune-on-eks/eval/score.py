#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Score generated Cypher queries against reference queries, as text.

Two numbers per answer:

  exact       1 if the answer equals the reference after normalizing, else 0
  similarity  0 to 1: how much of the two token sequences is the same (difflib ratio)

Normalizing removes differences that don't change a query: a Markdown code fence, a trailing semicolon, runs of
spaces and line breaks, the case of text outside quoted strings, and the choice of quote character.

This is a text comparison. Two different queries can both be correct, so `exact` undercounts correct answers.
It is the same for every model you score, which is what a before-and-after comparison needs.
"""

from __future__ import annotations

import difflib
import re

_FENCE = re.compile(r"^```[a-zA-Z]*\s*\n(.*?)\n?```\s*$", re.S)
_STRING = re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"")
_TOKEN = re.compile(r"\"(?:[^\"\\]|\\.)*\"|[A-Za-z_][A-Za-z_0-9]*|\d+(?:\.\d+)?|<>|<=|>=|=~|->|<-|[^\sA-Za-z_0-9]")


def normalize(query: str) -> str:
    """Return the query in a canonical text form."""
    text = query.strip()
    fenced = _FENCE.match(text)
    if fenced:
        text = fenced.group(1).strip()
    text = text.rstrip(";").strip()

    parts, last = [], 0
    for match in _STRING.finditer(text):
        parts.append(text[last : match.start()].lower())  # outside strings: case doesn't matter in this comparison
        inner = re.sub(r"\\(['\"])", r"\1", match.group(0)[1:-1])  # drop the escape before a quote character
        parts.append('"' + inner.replace('"', '\\"') + '"')  # inside strings: keep case, one quote style
        last = match.end()
    parts.append(text[last:].lower())
    return " ".join("".join(parts).split())


def tokens(query: str) -> list[str]:
    return _TOKEN.findall(normalize(query))


def score(prediction: str, reference: str) -> dict:
    """Score one answer against its reference."""
    pred, ref = tokens(prediction), tokens(reference)
    return {
        "exact": int(pred == ref and bool(ref)),
        "similarity": round(difflib.SequenceMatcher(None, pred, ref, autojunk=False).ratio(), 4),
    }


def summarize(scores: list[dict]) -> dict:
    """Average a list of scores. `exact` is a percentage."""
    n = len(scores)
    if n == 0:
        return {"rows": 0, "exact_pct": 0.0, "similarity": 0.0}
    return {
        "rows": n,
        "exact_pct": round(100 * sum(s["exact"] for s in scores) / n, 1),
        "similarity": round(sum(s["similarity"] for s in scores) / n, 4),
    }
