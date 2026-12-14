#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""
Build a task file for run_agent_test.py from SWE-bench Verified: either a fixed list of task ids, or a seeded random sample.
Task files are not stored in this repository; build them from the public dataset before the first run.

    # the 24 tasks of the reference run
    uv run --with-requirements bench/coding-agent/requirements.txt bench/coding-agent/build_tasks.py \\
        --ids-file bench/coding-agent/task-ids-24.txt --out bench/coding-agent/tasks.json
    # 100 more, picked at random with a fixed seed
    uv run --with-requirements bench/coding-agent/requirements.txt bench/coding-agent/build_tasks.py --n 100 --seed 13 \\
        --exclude-file bench/coding-agent/tasks.json --exclude-repos psf/requests --out bench/coding-agent/tasks-extra-100.json
    scripts/run-coding-agent.sh --tasks bench/coding-agent/tasks-extra-100.json ...

The dataset revision already carries each task's image name and eval script, so a task is the dataset row without the
human fix (`patch`), the hidden tests' source (`test_patch`) and the maintainers' hints (`hints_text`). Those three are
never written to the task file, so nothing given to the agent can contain them.

Needs the `datasets` package (installed with swebench in bench/coding-agent/.venv) and access to huggingface.co.
"""
from __future__ import annotations

import argparse
import collections
import json
import random
from pathlib import Path

SOURCE = "https://huggingface.co/datasets/SWE-bench/SWE-bench_Verified"
DROP = ("patch", "test_patch", "hints_text")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--ids-file", default="", help="file with one instance id per line (lines starting with # are ignored); overrides --n and --seed")
    ap.add_argument("--n", type=int, default=100)
    ap.add_argument("--seed", type=int, default=13)
    ap.add_argument("--revision", default="78f471bf655a3137b2e8a75af1501690ec009ec3", help="dataset revision; default: the one tasks.json uses")
    ap.add_argument("--exclude-file", action="append", default=[], help="task file whose tasks are left out (repeatable)")
    ap.add_argument("--exclude-repos", default="", help="comma list of repos to leave out, e.g. psf/requests (its tests call an outside website)")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()

    from datasets import load_dataset  # imported here so --help works without the package
    ds = load_dataset("SWE-bench/SWE-bench_Verified", split="test", revision=a.revision)
    skip_ids = {t["instance_id"] for f in a.exclude_file for t in json.loads(Path(f).read_text())["tasks"]}
    skip_repos = {r.strip() for r in a.exclude_repos.split(",") if r.strip()}
    pool = sorted((r for r in ds if r["instance_id"] not in skip_ids and r["repo"] not in skip_repos), key=lambda r: r["instance_id"])
    if a.ids_file:
        ids = [ln.strip() for ln in Path(a.ids_file).read_text().splitlines() if ln.strip() and not ln.startswith("#")]
        by_id = {r["instance_id"]: r for r in ds}
        missing = [i for i in ids if i not in by_id]
        if missing:
            raise SystemExit(f"not in the dataset at this revision: {missing}")
        picked = [by_id[i] for i in ids]                      # keep the order of the file
        how = f"the {len(ids)} tasks listed in {a.ids_file}"
    else:
        if a.n > len(pool):
            raise SystemExit(f"asked for {a.n} tasks but only {len(pool)} are left after the exclusions")
        picked = sorted(random.Random(a.seed).sample(pool, a.n), key=lambda r: r["instance_id"])
        how = (f"{a.n} of {len(ds)} Verified tasks, uniform random sample with seed {a.seed} from the {len(pool)} left after leaving out "
               f"{len(skip_ids)} tasks already in {', '.join(a.exclude_file) or 'no file'} and the repos {', '.join(sorted(skip_repos)) or 'none'}")
    tasks = [{k: v for k, v in r.items() if k not in DROP} for r in picked]
    mix = collections.Counter(t["difficulty"] for t in tasks)
    repos = collections.Counter(t["repo"] for t in tasks)
    out = {"source": SOURCE, "revision": a.revision,
           "selection": f"{how}. Difficulty mix: {dict(mix)}. Repos: {dict(repos)}.",
           "note": "The gold patch, the test patch and the hints are deliberately not stored. FAIL_TO_PASS/PASS_TO_PASS and eval_script come from the dataset row.",
           "tasks": tasks}
    Path(a.out).write_text(json.dumps(out, indent=1))
    print(f"wrote {a.out}: {len(tasks)} tasks; difficulty {dict(mix)}; repos {dict(repos)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
