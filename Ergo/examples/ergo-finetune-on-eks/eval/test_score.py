# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Tests for score.py. Run: python -m pytest eval/test_score.py"""

import pytest

from score import normalize, score, summarize

REF = "MATCH (p:Person)-[:ACTED_IN]->(m:Movie) WHERE m.title = 'The Matrix' RETURN p.name LIMIT 5"


def test_reference_scores_full_marks():
    assert score(REF, REF) == {"exact": 1, "similarity": 1.0}


@pytest.mark.parametrize(
    "same",
    [
        REF + ";",
        "```cypher\n" + REF + "\n```",
        "```\n" + REF + "\n```",
        REF.replace(" WHERE", "\n  WHERE").replace(" RETURN", "\nRETURN"),
        REF.replace("MATCH", "match").replace("RETURN", "return").replace("LIMIT", "limit"),
        REF.replace("'The Matrix'", '"The Matrix"'),
        "  " + REF + "  \n",
    ],
)
def test_differences_that_do_not_change_the_query_still_match(same):
    assert score(same, REF)["exact"] == 1


@pytest.mark.parametrize(
    "wrong",
    [
        "MATCH (p:Person) RETURN p.name",
        REF.replace("'The Matrix'", "'the matrix'"),  # text inside a string is case-sensitive
        REF.replace("LIMIT 5", "LIMIT 50"),
        REF.replace("ACTED_IN", "DIRECTED"),
        "I can't write that query.",
        "",
    ],
)
def test_wrong_answers_do_not_match(wrong):
    assert score(wrong, REF)["exact"] == 0


def test_similarity_orders_answers_by_closeness():
    near = score(REF.replace("LIMIT 5", "LIMIT 50"), REF)["similarity"]
    far = score("MATCH (n) RETURN n", REF)["similarity"]
    unrelated = score("I can't write that query.", REF)["similarity"]
    assert 1.0 > near > far > unrelated >= 0.0


def test_empty_answer_and_empty_reference():
    assert score("", REF) == {"exact": 0, "similarity": 0.0}
    assert score("", "")["exact"] == 0  # an empty reference is never a match


def test_quotes_inside_strings_are_kept():
    assert normalize("RETURN 'it''s'") != normalize("RETURN 'its'")
    assert score("""RETURN "say \\"hi\\"" """, """RETURN 'say "hi"'""")["exact"] == 1


def test_summarize():
    scores = [{"exact": 1, "similarity": 1.0}, {"exact": 0, "similarity": 0.5}]
    assert summarize(scores) == {"rows": 2, "exact_pct": 50.0, "similarity": 0.75}
    assert summarize([]) == {"rows": 0, "exact_pct": 0.0, "similarity": 0.0}
