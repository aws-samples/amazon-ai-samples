# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Tests for execution_score.py that need no network. Run: python -m pytest eval/test_execution_score.py"""

import pytest

from execution_score import as_rows, clean, contains_result, is_read_only, judge, plain, same_result, summarize


class FakeNode(dict):
    def __init__(self, labels, **props):
        super().__init__(props)
        self.labels = frozenset(labels)


class FakeDatabases:
    """Stands in for the demo server: maps a query text to (status, records)."""

    def __init__(self, answers):
        self.answers, self.sent = answers, []

    def run(self, database, query):
        self.sent.append(query)
        if not is_read_only(clean(query)):
            return "blocked", None
        status, records = self.answers[query]
        return status, (as_rows(records) if records is not None else None)


@pytest.mark.parametrize(
    "query",
    [
        "CREATE (n:Person) RETURN n",
        "MATCH (n) DETACH DELETE n",
        "MATCH (n) SET n.x = 1 RETURN n",
        "MERGE (n:Person {name: 'a'}) RETURN n",
        "MATCH (n) REMOVE n.x",
        "DROP INDEX foo",
        "LOAD CSV FROM 'file:///x' AS row RETURN row",
        "match (n) FOREACH (x IN [1] | set n.y = x)",
    ],
)
def test_writing_queries_are_blocked(query):
    assert not is_read_only(query)


@pytest.mark.parametrize(
    "query",
    [
        "MATCH (n:Person) RETURN n.name",
        "MATCH (n) WHERE n.title = 'How to create and delete a set' RETURN n",  # the words are inside a string
        "MATCH (n) RETURN n.`set` AS created",  # backticked name, and 'created' is not 'create'
        "MATCH (n:Dataset) RETURN n.offset, n.createdAt",
    ],
)
def test_reading_queries_are_allowed(query):
    assert is_read_only(query)


def test_clean_removes_fence_and_semicolon():
    assert clean("```cypher\nMATCH (n) RETURN n;\n```") == "MATCH (n) RETURN n"
    assert clean("  MATCH (n) RETURN n ;  ") == "MATCH (n) RETURN n"


def test_row_order_column_order_and_names_do_not_matter():
    a = as_rows([("Alice", 3), ("Bob", 5)])
    b = as_rows([(5, "Bob"), (3, "Alice")])
    assert same_result(a, b)


def test_different_data_duplicates_and_extra_columns_do_matter():
    ref = as_rows([("Alice", 3), ("Bob", 5)])
    assert not same_result(as_rows([("Alice", 3)]), ref)
    assert not same_result(as_rows([("Alice", 3), ("Bob", 6)]), ref)
    assert not same_result(as_rows([("Alice", 3), ("Bob", 5), ("Bob", 5)]), ref)
    assert not same_result(as_rows([("Alice", 3, "x"), ("Bob", 5, "y")]), ref)


def test_lenient_allows_extra_columns_only():
    ref = as_rows([("Ann", ["a", "b"]), ("Bo", ["c"])])
    assert contains_result(as_rows([("Ann", 2, ["a", "b"]), (1, "Bo", ["c"])]), ref)  # extra count column
    assert contains_result(ref, ref)
    assert not contains_result(as_rows([("Ann", 2, ["a", "b"])]), ref)  # a row is missing
    assert not contains_result(as_rows([("Ann", 2, ["a", "b"]), ("Bo", 1, ["x"])]), ref)  # a value differs
    assert not contains_result(as_rows([("Ann",), ("Bo",)]), ref)  # a column is missing
    assert not contains_result(as_rows([("Ann", "Bo", ["a", "b"], ["c"]), ("x",)]), ref)  # one answer row can't serve two


def test_values_are_compared_by_content():
    assert plain(1.0000001) == plain(1.0)
    assert plain([1, [2, 3]]) == (1, (2, 3))
    assert plain({"b": 1, "a": 2}) == plain({"a": 2, "b": 1})
    assert plain(FakeNode({"Person"}, name="Ann")) == plain(FakeNode({"Person"}, name="Ann"))
    assert plain(FakeNode({"Person"}, name="Ann")) != plain(FakeNode({"Movie"}, name="Ann"))


def test_judge_outcomes():
    ref, good, bad, broken = "MATCH (n) RETURN n.name", "MATCH (m) RETURN m.name AS x", "MATCH (n) RETURN 1", "MATCH ("
    db = FakeDatabases(
        {
            ref: ("ok", [("Ann",), ("Bo",)]),
            good: ("ok", [("Bo",), ("Ann",)]),
            bad: ("ok", [(1,)]),
            broken: ("error:CypherSyntaxError", None),
        }
    )
    cache = {}
    assert judge(db, "movies", good, ref, cache, "a")["outcome"] == "correct"
    assert judge(db, "movies", bad, ref, cache, "a") == {"outcome": "wrong", "lenient": "wrong", "why": "different rows"}
    assert judge(db, "movies", broken, ref, cache, "a")["why"] == "answer error:CypherSyntaxError"
    assert judge(db, "movies", "MATCH (n) DELETE n", ref, cache, "a")["why"] == "answer blocked"
    assert db.sent.count(ref) == 1  # the reference ran once; later rows used the cache
    assert judge(db, "movies", ref.lower(), ref, cache, "a")["why"] == "same query"
    db.answers["WIDE"] = ("ok", [("Ann", 7), ("Bo", 9)])
    assert judge(db, "movies", "WIDE", ref, cache, "a") == {
        "outcome": "wrong", "lenient": "correct", "why": "same rows plus extra columns"}


def test_rows_with_an_unusable_reference_are_skipped():
    db = FakeDatabases({"R1": ("ok", []), "R2": ("error:ClientError", None), "R3": ("too_many_rows", None),
                        "R4": ("ok", [(None,)]), "P": ("ok", [])})
    assert judge(db, "movies", "P", "R4", {}, "4") == {"outcome": "skipped", "why": "reference returns nothing"}
    assert judge(db, "movies", "P", "R1", {}, "1") == {"outcome": "skipped", "why": "reference returns nothing"}
    assert judge(db, "movies", "P", "R2", {}, "2")["outcome"] == "skipped"
    assert judge(db, "movies", "P", "R3", {}, "3")["outcome"] == "skipped"


def test_summarize():
    results = [
        {"outcome": "correct", "lenient": "correct", "why": "same rows"},
        {"outcome": "wrong", "lenient": "correct", "why": "same rows plus extra columns"},
        {"outcome": "wrong", "lenient": "wrong", "why": "answer error:CypherSyntaxError"},
        {"outcome": "skipped", "why": "reference returns nothing"},
    ]
    summary = summarize(results)
    assert (summary["rows_scored"], summary["rows_skipped"], summary["correct"]) == (3, 1, 1)
    assert summary["execution_pct"] == 33.3
    assert summary["execution_lenient_pct"] == 66.7
