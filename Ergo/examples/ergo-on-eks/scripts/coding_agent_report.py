#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""
coding_agent_report.py: engineer's notes on one S12 coding-agent run, as one self-contained HTML page.

The page is written in this order:
  1. how the test works (the pod, the network rule, the grading, the settings)
  2. what the GPU node did (tasks, parallelism, wall time, tokens, node cost for the run and per attempt)
  3. run details, with the resolve rate as one plain sentence
  4. a few bugs worked through in full: the issue, the agent's commands in order, its patch, the grade
  5. a plain table of the other bugs (collapsed)
  6. what went wrong, using only causes the data shows

    python3 scripts/coding_agent_report.py reports/s12-<ts> [--out FILE] [--node-hourly-usd 113.67]

Reads only local files: bench/coding-agent/tasks.json (or the task file the run used), reports/s12-<ts>.json and the run directory
with the per-attempt files (agent.jsonl, model.patch, result.json, eval.log). Stdlib only, Python 3.9 or newer.
With --summary-only the worked bugs show counts, the grade and public links, and leave out the issue text, the agent's commands
and the patch (they belong to the projects under test); use that for a report you share.
"""
from __future__ import annotations

import argparse
import ast
import html
import json
import re
from pathlib import Path

e = html.escape
CMD_CHARS = 160
NET_ERRORS = ("CERTIFICATE_VERIFY_FAILED", "Too Many Requests", "Max retries exceeded", "Temporary failure in name resolution")


def as_list(v):
    if isinstance(v, list):
        return v
    for f in (json.loads, ast.literal_eval):
        try:
            return f(v)
        except Exception:  # noqa: BLE001
            pass
    return []


def commands(p: Path):
    """[(command, failed)] in order, from Codex's JSON-lines transcript."""
    steps = []
    if not p.exists():
        return steps
    for line in p.read_text(errors="replace").splitlines():
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except Exception:  # noqa: BLE001
            continue
        it = ev.get("item") or {}
        if ev.get("type") != "item.completed":
            continue
        if it.get("type") == "command_execution":
            cmd = re.sub(r"^/bin/(ba)?sh -l?c\s+", "", it.get("command", ""))
            steps.append((cmd, str(it.get("exit_code")) not in ("0", "None")))
        elif it.get("type") == "file_change":
            steps.append(("file change: " + ", ".join(c.get("path", "") for c in it.get("changes") or []), False))
    return steps


def short(cmd: str) -> str:
    cmd = cmd.strip()
    if len(cmd) > 1 and cmd[0] == cmd[-1] and cmd[0] in "'\"":
        cmd = cmd[1:-1]
    one = " ⏎ ".join(x.strip() for x in cmd.strip().splitlines() if x.strip())
    return one if len(one) <= CMD_CHARS else one[:CMD_CHARS] + "…"


def load(rd: Path, tasks) -> list:
    rows = []
    for t in tasks["tasks"]:
        iid = t["instance_id"]
        res = [json.loads(p.read_text()) for p in sorted((rd / iid).glob("attempt-*/result.json"))]
        final = next((r for r in res if r.get("resolved")), res[-1] if res else None)
        if not final:
            continue
        adir = rd / iid / f"attempt-{final.get('attempt', 1)}"
        patch = (adir / "model.patch").read_text(errors="replace") if (adir / "model.patch").exists() else ""
        evlog = (adir / "eval.log").read_text(errors="replace") if (adir / "eval.log").exists() else ""
        tk = (final.get("codex") or {}).get("tokens") or {}
        st = (final.get("grading") or {}).get("tests_status") or {}
        f2p, p2p = st.get("FAIL_TO_PASS") or {}, st.get("PASS_TO_PASS") or {}
        rows.append(dict(
            t=t, iid=iid, final=final, n_attempts=len(res), patch=patch, steps=commands(adir / "agent.jsonl"), ok=bool(final.get("resolved")),
            mins=(final.get("agent_s") or 0) / 60, timeout=final.get("agent_exit") == 124,
            net=sum(evlog.count(x) for x in NET_ERRORS), errors=(final.get("codex") or {}).get("errors") or [],
            tin=tk.get("input") or 0, cached=tk.get("cached") or 0, tout=tk.get("output") or 0,
            f2p_ok=f2p.get("success", []), f2p_bad=f2p.get("failure", []) if st else as_list(t.get("FAIL_TO_PASS")),
            p2p_ok=p2p.get("success", []), p2p_bad=p2p.get("failure", [])))
    return rows


def outcome(r) -> str:
    return ("resolved" if r["ok"] else "not resolved") + (", stopped at the time limit" if r["timeout"] else "")


def why_not(r) -> str:
    if r["ok"]:
        return ""
    if not r["final"].get("patch_bytes"):
        return "the agent left no patch"
    if r["f2p_bad"]:
        return f"{len(r['f2p_bad'])} of the {len(r['f2p_bad']) + len(r['f2p_ok'])} tests that had to start passing still fail"
    if r["p2p_bad"]:
        return f"{len(r['p2p_bad'])} tests that passed before the change fail after it"
    return f"status: {r['final'].get('status')}"


def grade(r) -> str:
    n_f, n_p = len(r["f2p_ok"]) + len(r["f2p_bad"]), len(r["p2p_ok"]) + len(r["p2p_bad"])
    s = (f"Tests that had to start passing: {len(r['f2p_ok'])} of {n_f}. Tests that had to keep passing: {len(r['p2p_ok'])} of {n_p}. "
         + ("Resolved." if r["ok"] else f"Not resolved: {why_not(r)}."))
    return s


def patch_counts(patch: str):
    lines = patch.splitlines()
    return (sum(1 for x in lines if x.startswith("+") and not x.startswith("+++")),
            sum(1 for x in lines if x.startswith("-") and not x.startswith("---")))


def worked(rows):
    """Pick up to four bugs by rule: the quickest resolved fix, the shortest time-limit stop that resolved, the shortest time-limit stop
    that did not, and the quickest not-resolved bug that did not hit the limit. Only bugs with a patch and a transcript."""
    ok = [r for r in rows if r["steps"] and r["patch"]]
    rules = [
        ("A quick fix", lambda r: r["ok"] and not r["timeout"], lambda r: (r["mins"], r["iid"])),
        ("Stopped at the time limit, and still resolved", lambda r: r["ok"] and r["timeout"], lambda r: (len(r["steps"]), r["iid"])),
        ("Stopped at the time limit, not resolved", lambda r: not r["ok"] and r["timeout"], lambda r: (len(r["steps"]), r["iid"])),
        ("Not resolved, no time-limit stop", lambda r: not r["ok"] and not r["timeout"], lambda r: (r["mins"], r["iid"]))]
    out, used = [], set()
    for title, test, key in rules:
        pool = [r for r in ok if test(r) and r["iid"] not in used]
        if pool:
            r = min(pool, key=key)
            used.add(r["iid"])
            out.append((title, r))
    return out


def worked_html(title, r, tasks, summary_only) -> str:
    t, fin = r["t"], r["final"]
    gh, pr = f"https://github.com/{t['repo']}", r["iid"].rsplit("-", 1)[-1]
    add, rem = patch_counts(r["patch"])
    tok = (f"{r['tin'] / 1e6:.2f}M tokens in ({100 * r['cached'] / r['tin']:.0f}% from the prefix cache), {r['tout'] / 1e3:.1f}k out"
           if r["tin"] else "no token count recorded")
    head = (f"<h3>{e(title)}: <code>{e(r['iid'])}</code></h3>\n<p>{e(t['repo'])}, difficulty \"{e(str(t.get('difficulty')))}\". "
            f"The agent ran {len(r['steps'])} commands in {r['mins']:.1f} minutes ({e(tok)}). Its patch adds {add} line{'s' if add != 1 else ''} "
            f"and removes {rem}. Outcome: {e(outcome(r))}.</p>\n")
    links = (f"<p class='m'>Public sources: <a href='{gh}/pull/{pr}'>the fix in {e(t['repo'])}</a> (never shown to the agent), "
             f"<a href='{gh}/tree/{t['base_commit']}'>the code at the starting commit</a>, task in "
             f"<a href='{e(tasks['source'])}'>SWE-bench Verified</a>.</p>\n")
    if summary_only:
        return head + f"<p>{e(grade(r))}</p>\n" + links
    issue = t.get("problem_statement", "")
    n = len(r["steps"])
    items = "".join(f"<li{' class=err' if bad else ''}><code>{e(short(c))}</code>{' (non-zero exit)' if bad else ''}</li>" for c, bad in r["steps"])
    steps = (f"<details><summary>{n} commands, in the order they ran</summary><ol>{items}</ol></details>" if n > 25
             else f"<p>The commands, in the order they ran:</p><ol>{items}</ol>")
    names = "".join(f"<li>{e(x)}</li>" for x in (r["f2p_ok"] + r["f2p_bad"])[:6] if not x.startswith("("))
    extra = ""
    if r["timeout"]:
        extra = ("<p>The agent was still working when the limit hit. The patch it had at that moment was graded as it was.</p>")
    if r["net"] and not r["ok"]:
        extra += (f"<p>The grading log has {r['net']} errors from tests that call an outside website. Those tests cannot pass without a route "
                  "to that site, so part of this miss may come from the environment. We did not investigate.</p>")
    if r["errors"]:
        extra += f"<p>The agent stopped with an error: {e(str(r['errors'][0])[:300])}</p>"
    return (head + f"<p><b>The issue the agent was given</b> ({len(issue.split())} words):</p><pre>{e(issue)}</pre>\n{steps}\n"
            f"<p><b>The patch</b> (+{add} −{rem}):</p><pre class='patch'>{e(r['patch'])}</pre>\n"
            f"<p><b>The grade.</b> {e(grade(r))}</p>\n" + (f"<ul class='tests'>{names}</ul>\n" if names else "") + extra + links)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("run_dir")
    ap.add_argument("--out", default="")
    ap.add_argument("--repo", default=str(Path(__file__).resolve().parents[1]))
    ap.add_argument("--tasks", default="", help="task file of the run; default: the one recorded in the run's summary, else bench/coding-agent/tasks.json")
    ap.add_argument("--node-hourly-usd", type=float, default=0.0, help="GPU node price per hour; adds the cost lines")
    ap.add_argument("--summary-only", action="store_true",
                    help="worked bugs show counts, the grade and public links only: no issue text, commands or patch. Use this for a report you share")
    ap.add_argument("--title", default="", help="page title")
    a = ap.parse_args()
    rd = Path(a.run_dir)
    sp = Path(str(rd) + ".json")
    summ = json.loads(sp.read_text()) if sp.exists() else {}
    cfg = summ.get("config") or {}
    tfile = Path(a.tasks) if a.tasks else Path(cfg.get("tasks") or "")
    if not tfile.is_file():
        tfile = Path(a.repo) / "bench" / "coding-agent" / "tasks.json"
    tasks = json.loads(tfile.read_text())
    rows = load(rd, tasks)
    if not rows:
        print(f"no graded attempts under {rd}")
        return 1

    n, nres = len(rows), sum(r["ok"] for r in rows)
    n_att = sum(r["n_attempts"] for r in rows)
    wall = (summ.get("wall_s") or 0) / 60
    rec = [r for r in rows if r["tin"]]
    tin, cached, tout = sum(r["tin"] for r in rec), sum(r["cached"] for r in rec), sum(r["tout"] for r in rec)
    limit_min = (cfg.get("agent_timeout") or 0) / 60 or max([r["mins"] for r in rows if r["timeout"]] or [0])
    limit = f"{limit_min:.0f}-minute" if limit_min else "no recorded"
    att = cfg.get("attempts") or 1
    title = a.title or "Coding agent on 100 SWE-bench bugs: engineer's notes".replace("100", str(n))

    setup = [
        f"Codex CLI {e(str(summ.get('codex_version', '')))} runs once per bug, inside its own Kubernetes pod. The pod uses the bug's SWE-bench image, with the repository at /testbed.",
        "The agent gets the GitHub issue text and a short prompt. It does not get the human fix or the hidden tests.",
        f"Codex calls the model <code>{e(str(cfg.get('model')))}</code> at <code>{e(str(cfg.get('endpoint')))}</code>, with a context of {e(str(cfg.get('ctx')))} tokens and reasoning set to {e(str(cfg.get('reasoning')))}.",
        ("The run was started with the agent's network locked. In that mode an init container sets firewall rules so the pod can reach only the model endpoint and cluster DNS (default rules in bench/coding-agent/run_agent_test.py)."
         if cfg.get("egress") == "locked" else f"The run's network setting was {e(str(cfg.get('egress') or 'open'))}, so the agent may have been able to reach the internet."),
        f"When the agent stops, or when the {limit} limit passes, the patch is saved. A clean pod from the same image applies the patch and runs the hidden tests.",
        "A bug counts as resolved when every test that had to start passing passes and every test that had to keep passing still passes.",
        f"There is a {limit} limit per attempt and {att} attempt per bug." if att == 1 else f"There is a {limit} limit per attempt and up to {att} attempts per bug.",
        f"The tasks are {n} from <a href='{e(tasks['source'])}'>SWE-bench Verified</a>, dataset revision <code>{e(str(tasks.get('revision', '')))}</code>. "
        + e(tasks.get("selection") or f"Run label: {cfg.get('target_label') or ''}")]
    setup_html = "".join(f"<p>{x}</p>" for x in setup)

    node = [f"{n} tasks, {cfg.get('parallel')} at a time." if cfg.get("parallel") else f"{n} tasks."]
    if wall:
        node.append(f"Wall time for the run: {wall:.0f} minutes.")
    if tin:
        node.append(f"Input tokens: {tin / 1e6:.1f}M, of which {100 * cached / tin:.0f}% came from the prefix cache. Output tokens: {tout / 1e6:.2f}M. "
                    f"These sums cover the {len(rec)} attempts with a token count; the {n - len(rec)} others have none (see the end of these notes).")
    if a.node_hourly_usd and wall:
        cost = a.node_hourly_usd * round(wall, 1) / 60   # the run report states wall time to 0.1 min; use the same figure
        node.append(f"The GPU node costs ${a.node_hourly_usd:g} an hour. Over the run that is ${cost:.0f}, or ${cost / n_att:.2f} per attempt (run cost divided by {n_att} attempts).")
    node.append("This is one configuration, not tuned. This report has no other settings to compare against, and no GPU utilisation or per-stream token rates.")
    node_html = "".join(f"<p>{x}</p>" for x in node)

    details = [f"Resolved {nres} of {n} bugs under a {limit} limit and {att} attempt{'s' if att != 1 else ''} per bug."]
    if summ.get("start"):
        details.append(f"Started {e(str(summ.get('start')))} UTC, ended {e(str(summ.get('end', '')))} UTC.")
    details_html = "".join(f"<p>{x}</p>" for x in details)

    picks = worked(rows)
    picked = {r["iid"] for _, r in picks}
    worked_html_ = "".join(worked_html(tt, r, tasks, a.summary_only) for tt, r in picks)
    rest = [r for r in rows if r["iid"] not in picked]
    table = "".join(f"<tr><td>{e(r['iid'])}</td><td>{e(outcome(r))}</td><td class='n'>{r['mins']:.1f}</td></tr>" for r in rest)

    bad = [r for r in rows if not r["ok"]]
    lim = [r for r in rows if r["timeout"]]
    lim_ok = [r for r in lim if r["ok"]]
    no_tok = [r for r in rows if not r["tin"]]
    net_bad = [r for r in bad if r["net"]]
    why = []
    why.append(f"{len(bad)} of {n} bugs were not resolved. For {sum(1 for r in bad if r['f2p_bad'])} of them, at least one test that had to start passing still fails. "
               f"For {sum(1 for r in bad if not r['f2p_bad'] and r['p2p_bad'])}, the target tests pass but a test that passed before now fails. "
               f"We did not read the {len(bad)} patches to find out why, so we cannot say what kinds of mistakes these are.")
    if lim:
        why.append(f"{len(lim)} attempts stopped at the time limit. {len(lim_ok)} of those were still graded as resolved and {len(lim) - len(lim_ok)} were not. "
                   "Time is the only cause we can name for those stops: the agent was still running when the limit hit. We did not check whether more time would have changed the grade.")
    if no_tok:
        why.append(f"{len(no_tok)} attempts have no token count" + (", and all of them are time-limit stops" if all(r["timeout"] for r in no_tok) else "")
                   + ". Codex writes its usage only when a turn completes, so a turn cut off by the limit leaves none. agent-run.sh tries to recover a count from Codex's session log "
                   "for these cases, but that code is marked in run_agent_test.py as not yet checked on a live run. We did not investigate why no count was recovered here. "
                   "So a time-limit stop can be resolved and still show no tokens: the patch was graded, the usage figure is just missing. The token totals above are lower than the real use by that much.")
    if net_bad:
        why.append(f"{len(net_bad)} of the not-resolved bugs {'has' if len(net_bad) == 1 else 'have'} errors in the grading log from tests that call an outside website. "
                   "These tests cannot pass without a route to that site, so some of those misses may come from the environment and not from the patch. We did not investigate.")
    errs = [r for r in rows if r["errors"]]
    if errs:
        why.append(f"{len(errs)} attempts logged an agent error. We did not look into them.")
    why_html = "".join(f"<p>{x}</p>" for x in why)

    page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{e(title)}</title><style>
body{{font:15px/1.55 -apple-system,Segoe UI,Helvetica,Arial,sans-serif;margin:24px auto;max-width:900px;padding:0 16px;color:#1f2937}}
h1{{font-size:22px}} h2{{font-size:18px;margin-top:30px;border-bottom:1px solid #d1d5db;padding-bottom:3px}} h3{{font-size:16px;margin-top:26px}}
pre{{white-space:pre-wrap;font:12.5px/1.45 ui-monospace,Menlo,monospace;background:#f3f4f6;padding:10px;border-radius:4px;max-height:420px;overflow:auto}}
code{{font:13px ui-monospace,Menlo,monospace}} li{{margin:2px 0}} li.err{{color:#7f1d1d}} .m{{color:#6b7280;font-size:13px}}
table{{border-collapse:collapse}} td,th{{border-bottom:1px solid #e5e7eb;padding:2px 14px 2px 0;text-align:left;font-size:13px}} td.n{{text-align:right}}
summary{{cursor:pointer}}
</style></head><body>
<h1>{e(title)}</h1>
<h2>How the test works</h2>
{setup_html}
<h2>What the GPU node did</h2>
{node_html}
<h2>Run details</h2>
{details_html}
<h2>Bugs worked through</h2>
<p>These were picked by rule, not by hand: the quickest fix, the shortest time-limit stop that resolved, the shortest time-limit stop that did not, and the quickest miss without a time-limit stop.{'' if a.summary_only else f' Commands are cut to {CMD_CHARS} characters here.'}</p>
{worked_html_}
<h2>The other {len(rest)} bugs</h2>
<details><summary>Show the table</summary><table><tr><th>Bug</th><th>Outcome</th><th>Agent minutes</th></tr>{table}</table></details>
<h2>What went wrong</h2>
{why_html}
<p class="m">Built by scripts/coding_agent_report.py from the run's own files.</p>
</body></html>"""
    page = re.sub(r"\b\d{12}(?=\.dkr\.ecr)", "<account-id>", page)
    out = Path(a.out).expanduser() if a.out else Path(str(rd) + "-notes.html")
    out.write_text(page, encoding="utf-8")
    print(f"wrote {out}: {nres} resolved of {n}, {len(page) // 1024} KB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
