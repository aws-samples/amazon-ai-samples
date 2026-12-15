#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Score generated Cypher queries by running them: does the answer return the same data as the reference query?

About half of the dataset's test rows name one of Neo4j's public, read-only demo databases
(neo4j+s://demo.neo4jlabs.com, where the user name, password and database name are all the same word, for example
`movies`). For those rows this script runs the reference query and the model's query and compares what they return.

Each answer gets two verdicts. Row order, column names and column order are ignored in both.

  strict   the answer returns exactly the reference's rows
  lenient  the answer returns the same number of rows, and each reference row's values all appear in one of the
           answer's rows. An answer that adds columns (a count next to a list, say) still passes.

Rows are left out of the score when the reference query itself can't be used: it fails, returns nothing or only
nulls (any empty answer would match), or returns more than --max-rows rows. Queries that end in ORDER BY ... LIMIT
can return different rows when values tie, so a correct answer can still be marked wrong; that affects every model
you score in the same way.

Safety: every query runs in a read-only transaction with a time limit, and a query that contains a writing clause
(CREATE, MERGE, DELETE, SET, REMOVE, DROP, LOAD CSV, FOREACH) is not sent at all and counts as wrong.

usage: execution_score.py --predictions runs/<name>/predictions.jsonl --data test_eval.jsonl
                          [--reference-cache references.json] [--max-rows 1000] [--timeout 30] [--concurrency 4]

It writes execution.jsonl and execution_summary.json next to the predictions file.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from score import normalize  # noqa: E402

DEMO_URI = "neo4j+s://demo.neo4jlabs.com:7687"
ALIAS_PREFIX = "neo4jlabs_demo_db_"
DATABASE_NAMES = {"eoflix": "neoflix"}  # the dataset spells this one without its first letter
_STRING = re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"|`[^`]*`")
_WRITE = re.compile(r"\b(create|merge|delete|detach|set|remove|drop|foreach|load\s+csv)\b", re.I)
_FENCE = re.compile(r"^```[a-zA-Z]*\s*\n(.*?)\n?```\s*$", re.S)


def clean(query: str) -> str:
    """The query text to run: no Markdown code fence, no trailing semicolon."""
    text = query.strip()
    fenced = _FENCE.match(text)
    if fenced:
        text = fenced.group(1).strip()
    return text.rstrip(";").strip()


def is_read_only(query: str) -> bool:
    """False if the query has a writing clause outside quoted strings and backticked names."""
    return not _WRITE.search(_STRING.sub("''", query))


def plain(value):
    """A returned value as plain, hashable, comparable data."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return round(value, 6)
    if isinstance(value, (list, tuple)):
        return tuple(plain(v) for v in value)
    labels = getattr(value, "labels", None)
    if labels is not None:  # a node: its labels and properties, not its internal id
        return ("node", tuple(sorted(labels)), plain(dict(value)))
    rel_type = getattr(value, "type", None)
    if rel_type is not None and hasattr(value, "nodes"):  # a relationship
        return ("rel", rel_type, plain(dict(value)))
    if hasattr(value, "nodes") and hasattr(value, "relationships"):  # a path
        return ("path", tuple(plain(n) for n in value.nodes), tuple(plain(r) for r in value.relationships))
    if isinstance(value, dict):
        return tuple(sorted((str(k), plain(v)) for k, v in value.items()))
    return str(value)  # dates, durations, points


def as_rows(records) -> list[list[str]]:
    """Returned records as a sorted list of rows. Each row is its values as text, sorted, so column order doesn't matter."""
    return sorted(sorted(repr(plain(v)) for v in record) for record in records)


def same_result(prediction: list[list[str]], reference: list[list[str]]) -> bool:
    """Strict: exactly the same rows."""
    return prediction == reference


def contains_result(prediction: list[list[str]], reference: list[list[str]]) -> bool:
    """Lenient: as many rows, and every reference row's values are all found in its own answer row."""
    if len(prediction) != len(reference):
        return False
    remaining = [Counter(row) for row in prediction]
    for ref_row in sorted(reference, key=len, reverse=True):
        need = Counter(ref_row)
        for i, have in enumerate(remaining):
            if not need - have:
                del remaining[i]
                break
        else:
            return False
    return True


class DemoDatabases:
    """Read-only access to the demo databases, one driver per database."""

    def __init__(self, timeout: float, max_rows: int):
        self.timeout, self.max_rows = timeout, max_rows
        self.drivers, self.lock = {}, threading.Lock()

    def run(self, database: str, query: str):
        """Return (status, rows). status is ok, blocked, too_many_rows or error:<name>."""
        import neo4j

        text = clean(query)
        if not text:
            return "error:empty", None
        if not is_read_only(text):
            return "blocked", None
        with self.lock:
            if database not in self.drivers:
                self.drivers[database] = neo4j.GraphDatabase.driver(
                    DEMO_URI, auth=(database, database), connection_timeout=20
                )
            driver = self.drivers[database]
        try:
            with driver.session(database=database, default_access_mode=neo4j.READ_ACCESS) as session:
                result = session.run(neo4j.Query(text, timeout=self.timeout))
                records = result.fetch(self.max_rows + 1)
                result.consume()
        except Exception as err:  # syntax errors, unknown properties, timeouts
            return f"error:{type(err).__name__}", None
        if len(records) > self.max_rows:
            return "too_many_rows", None
        return "ok", as_rows(records)

    def close(self):
        for driver in self.drivers.values():
            driver.close()


def judge(databases: DemoDatabases, database: str, prediction: str, reference: str, cache: dict, key: str) -> dict:
    """Run both queries and return the outcome for one row."""
    if key in cache:
        ref_status, ref_rows = cache[key]["status"], cache[key]["rows"]
    else:
        ref_status, ref_rows = databases.run(database, reference)
        cache[key] = {"status": ref_status, "rows": ref_rows}
    if ref_status != "ok":
        return {"outcome": "skipped", "why": f"reference {ref_status}"}
    if not ref_rows or all(value == "None" for row in ref_rows for value in row):
        return {"outcome": "skipped", "why": "reference returns nothing"}
    if normalize(prediction) == normalize(reference):
        return {"outcome": "correct", "lenient": "correct", "why": "same query"}
    status, pred_rows = databases.run(database, prediction)
    if status != "ok":
        return {"outcome": "wrong", "lenient": "wrong", "why": f"answer {status}"}
    if same_result(pred_rows, ref_rows):
        return {"outcome": "correct", "lenient": "correct", "why": "same rows"}
    if contains_result(pred_rows, ref_rows):
        return {"outcome": "wrong", "lenient": "correct", "why": "same rows plus extra columns"}
    return {"outcome": "wrong", "lenient": "wrong", "why": "different rows"}


def summarize(results: list[dict]) -> dict:
    scored = [r for r in results if r["outcome"] != "skipped"]
    correct = sum(r["outcome"] == "correct" for r in scored)
    lenient = sum(r["lenient"] == "correct" for r in scored)
    return {
        "rows_with_a_database": len(results),
        "rows_scored": len(scored),
        "rows_skipped": len(results) - len(scored),
        "correct": correct,
        "execution_pct": round(100 * correct / len(scored), 1) if scored else 0.0,
        "execution_lenient_pct": round(100 * lenient / len(scored), 1) if scored else 0.0,
        "wrong_reasons": dict(Counter(r["why"] for r in scored if r["outcome"] == "wrong").most_common()),
        "skipped_reasons": dict(Counter(r["why"] for r in results if r["outcome"] == "skipped").most_common()),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--predictions", required=True, type=Path, help="predictions.jsonl from run_eval.py")
    parser.add_argument("--data", required=True, type=Path, help="the evaluation file the predictions were made from")
    parser.add_argument("--reference-cache", type=Path, help="keep reference results here, to reuse across runs")
    parser.add_argument("--max-rows", type=int, default=1000)
    parser.add_argument("--timeout", type=float, default=30, help="seconds per query")
    parser.add_argument("--concurrency", type=int, default=4, help="keep this low: the server is shared and public")
    args = parser.parse_args()

    database_of = {}
    for line in args.data.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if (row.get("database") or "").startswith(ALIAS_PREFIX):
            name = row["database"][len(ALIAS_PREFIX) :]
            database_of[row["id"]] = DATABASE_NAMES.get(name, name)
    predictions = {}
    for line in args.predictions.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        if "error" not in record and record["id"] in database_of:
            predictions[record["id"]] = record
    cache = json.loads(args.reference_cache.read_text()) if args.reference_cache and args.reference_cache.exists() else {}
    print(f"{len(predictions)} answers have a demo database; running them against {DEMO_URI}")

    logging.getLogger("neo4j").setLevel(logging.ERROR)  # the server warns about unknown property names in answers
    databases = DemoDatabases(args.timeout, args.max_rows)

    def work(record):
        database = database_of[record["id"]]
        verdict = judge(databases, database, record["prediction"], record["reference"], cache, record["id"])
        return {"id": record["id"], "database": database, "data_source": record.get("data_source"), **verdict}

    try:
        with ThreadPoolExecutor(args.concurrency) as pool:
            results = list(pool.map(work, predictions.values()))
    finally:
        databases.close()

    out_dir = args.predictions.parent
    with (out_dir / "execution.jsonl").open("w", encoding="utf-8") as out:
        for result in results:
            out.write(json.dumps(result) + "\n")
    if args.reference_cache:
        args.reference_cache.write_text(json.dumps(cache), encoding="utf-8")
    summary = summarize(results)
    (out_dir / "execution_summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
