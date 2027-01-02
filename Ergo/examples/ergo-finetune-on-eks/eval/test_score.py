# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Tests for score.py. Run: python -m pytest eval/test_score.py"""

import pytest

from score import labels_in_prompt, normalize, score, summarize

REF = "card_arrival"


def test_the_correct_label_scores_full_marks():
    assert score(REF, REF) == {"exact": 1}


@pytest.mark.parametrize(
    "same",
    ["  card_arrival \n", "`card_arrival`", '"card_arrival"', "'card_arrival'", "```\ncard_arrival\n```",
     "```text\ncard_arrival\n```", "Card_Arrival", "CARD_ARRIVAL"],
)
def test_differences_that_do_not_change_the_label_still_match(same):
    assert score(same, REF)["exact"] == 1


@pytest.mark.parametrize(
    "different",
    ["card_delivery_estimate", "card arrival", "card_arrival.", "The label is card_arrival", "card_arrival\ncard_linking", ""],
)
def test_anything_else_is_wrong(different):
    assert score(different, REF)["exact"] == 0


def test_labels_with_capitals_and_punctuation_match_themselves():
    for label in ("Refund_not_showing_up", "reverted_card_payment?"):
        assert score(label, label)["exact"] == 1
    assert score("reverted_card_payment", "reverted_card_payment?")["exact"] == 0


def test_an_empty_reference_never_matches():
    assert score("", "")["exact"] == 0


def test_normalize_is_idempotent():
    once = normalize("```\n  `Card_Arrival` \n```")
    assert once == "card_arrival" and normalize(once) == once


def test_labels_in_prompt_reads_the_list():
    messages = [
        {"role": "system", "content": "Classify the message.\n\nLabels:\nactivate_my_card\nRefund_not_showing_up\n"},
        {"role": "user", "content": "Where is my card?"},
    ]
    assert labels_in_prompt(messages) == {"activate_my_card", "refund_not_showing_up"}


def test_labels_in_prompt_is_empty_without_a_list():
    assert labels_in_prompt([{"role": "system", "content": "Be brief."}]) == set()


def test_summarize_counts_and_averages():
    assert summarize([{"exact": 1}, {"exact": 0}, {"exact": 1}, {"exact": 1}]) == {"rows": 4, "correct": 3, "exact_pct": 75.0}


def test_summarize_of_nothing():
    assert summarize([]) == {"rows": 0, "correct": 0, "exact_pct": 0.0}
