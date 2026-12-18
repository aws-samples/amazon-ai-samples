# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Tests for score_function_calling.py. Run: python -m pytest eval/test_score_function_calling.py"""

import json

from score_function_calling import paired, parse_calls, score, summarize

REFERENCE = json.dumps([
    {"name": "get_weather", "arguments": {"city": "Paris", "days": 3}},
    {"name": "get_time", "arguments": {"zone": "CET"}},
])


def test_same_calls_are_correct():
    assert score(REFERENCE, REFERENCE) == {"strict": 1, "lenient": 1, "category": "correct"}


def test_order_of_calls_and_of_arguments_does_not_matter():
    answer = json.dumps([
        {"name": "get_time", "arguments": {"zone": "CET"}},
        {"name": "get_weather", "arguments": {"days": 3, "city": "Paris"}},
    ])
    assert score(answer, REFERENCE)["strict"] == 1


def test_code_fence_is_removed():
    assert score(f"```json\n{REFERENCE}\n```", REFERENCE)["strict"] == 1


def test_value_written_differently_is_lenient_only():
    answer = json.dumps([
        {"name": "get_weather", "arguments": {"city": " paris", "days": "3"}},
        {"name": "get_time", "arguments": {"zone": "CET"}},
    ])
    assert score(answer, REFERENCE) == {"strict": 0, "lenient": 1, "category": "same call, different value format"}


def test_wrong_argument_value():
    answer = REFERENCE.replace("Paris", "Lyon")
    assert score(answer, REFERENCE) == {"strict": 0, "lenient": 0, "category": "right tools, wrong arguments"}


def test_missing_call():
    answer = json.dumps([{"name": "get_time", "arguments": {"zone": "CET"}}])
    assert score(answer, REFERENCE)["category"] == "wrong tools or number of calls"


def test_repeated_call_is_not_the_same_as_one_call():
    one = json.dumps([{"name": "get_time", "arguments": {"zone": "CET"}}])
    two = json.dumps([{"name": "get_time", "arguments": {"zone": "CET"}}] * 2)
    assert score(two, one)["lenient"] == 0


def test_text_that_is_not_a_list_of_calls():
    for answer in ("", "I would call get_weather for Paris.", '{"city": "Paris"}', "[1, 2]"):
        assert score(answer, REFERENCE) == {"strict": 0, "lenient": 0, "category": "not a JSON list of calls"}


def test_list_inside_a_sentence_is_found():
    assert score(f"Here are the calls: {REFERENCE}", REFERENCE)["strict"] == 1


def test_single_call_without_a_list_is_accepted():
    assert parse_calls('{"name": "get_time", "arguments": {}}') == [{"name": "get_time", "arguments": {}}]


def test_paired_counts_fixed_and_broken():
    before = [{"strict": 0}, {"strict": 1}, {"strict": 0}, {"strict": 1}]
    after = [{"strict": 1}, {"strict": 0}, {"strict": 1}, {"strict": 1}]
    assert paired(before, after, "strict") == "strict: fixed 2, broken 1, z = 0.6"


def test_summarize_counts_both_scores():
    scores = [{"strict": 1, "lenient": 1}, {"strict": 0, "lenient": 1}, {"strict": 0, "lenient": 0}, {"strict": 1, "lenient": 1}]
    assert summarize(scores) == {"rows": 4, "strict_correct": 2, "strict_pct": 50.0, "lenient_correct": 3, "lenient_pct": 75.0}


def test_summarize_of_nothing():
    assert summarize([])["strict_pct"] == 0.0
