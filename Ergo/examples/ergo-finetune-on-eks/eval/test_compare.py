# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Tests for compare.py. Run: python -m pytest eval/test_compare.py"""

import json

from compare import confusions, load, paired


def test_paired_counts_fixed_and_broken():
    assert paired([0, 0, 0, 1, 1], [1, 1, 1, 0, 1]) == {"fixed": 3, "broken": 1, "z": 1.0}


def test_paired_with_no_changes():
    assert paired([1, 0], [1, 0]) == {"fixed": 0, "broken": 0, "z": 0.0}


def test_load_skips_errors_and_keeps_the_last_answer(tmp_path):
    lines = [
        {"id": "a", "error": "RateLimitError"},
        {"id": "a", "prediction": "x", "exact": 0},
        {"id": "a", "prediction": "y", "exact": 1},
        {"id": "b", "error": "RateLimitError"},
    ]
    (tmp_path / "predictions.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))
    assert load(tmp_path) == {"a": {"id": "a", "prediction": "y", "exact": 1}}


def test_confusions_lists_the_most_common_first():
    rows = [
        {"reference": "card_arrival", "prediction": "card_delivery_estimate", "exact": 0},
        {"reference": "card_arrival", "prediction": "card_delivery_estimate", "exact": 0},
        {"reference": "pin_blocked", "prediction": "", "exact": 0},
        {"reference": "pin_blocked", "prediction": "pin_blocked", "exact": 1},
    ]
    assert confusions(rows, 5) == ["    2  card_arrival  ->  card_delivery_estimate", "    1  pin_blocked  ->  (empty)"]
