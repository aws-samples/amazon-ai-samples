#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""
coding_agent_report.py: one self-contained HTML page that shows an S12 coding-agent run visually.

Top of the page: the score, time, tokens and cost, a tile per bug, and bars for time and tokens per bug.
Then one card per bug, in the order things happened:
  1. the bug (the GitHub issue the agent was given)
  2. what the agent did (one coloured block per command: look, edit, run)
  3. before and after (the code the agent started from next to the code it left, per file)
  4. the agent's own summary
  5. the grade (which hidden tests had to start passing, and whether they did)

    python3 scripts/coding_agent_report.py reports/s12-<ts> [--out FILE] [--node-hourly-usd 113.67]

Reads only local files: bench/coding-agent/tasks.json, reports/s12-<ts>.json and the run directory with the per-attempt files
(agent.jsonl, model.patch, result.json). Stdlib only. The page contains the model's patches and its final messages.
"""
from __future__ import annotations

import argparse
import ast
import html
import json
import re
import statistics
from pathlib import Path

e = html.escape
KINDS = {"look": ("Look", "#60a5fa"), "edit": ("Edit", "#f59e0b"), "run": ("Run or test", "#34d399"), "other": ("Other", "#cbd5e1")}


def as_list(v):
    if isinstance(v, list):
        return v
    for f in (json.loads, ast.literal_eval):
        try:
            return f(v)
        except Exception:  # noqa: BLE001
            pass
    return []


def kind_of(cmd: str) -> str:
    """Rough label for one shell command the agent ran."""
    c = re.sub(r"^/bin/(ba)?sh -l?c\s+", "", cmd).strip("'\"")
    if re.search(r"apply_patch|sed -i|perl -p?i|write_text\(|\.write\(|cat\s*>|tee\s|git apply|patch -p|>\s*\S+\.(py|rst|txt|cfg|toml)\b", c):
        return "edit"
    if re.search(r"pytest|unittest|runtests\.py|tox\b|python[\d.]*\s+-(m|c)\b|python[\d.]*\s+-\s*<<|python[\d.]*\s+\S+\.py|conda activate", c):
        return "run"
    if re.search(r"\b(rg|grep|find|ls|cat|head|tail|nl|sed -n|wc|git (log|show|diff|status|blame|grep)|pwd|tree|awk)\b", c):
        return "look"
    return "other"


def transcript(p: Path):
    """(steps, first message, last message) from Codex's JSON-lines transcript."""
    steps, msgs = [], []
    if not p.exists():
        return steps, "", ""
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
            cmd = it.get("command", "")
            steps.append((kind_of(cmd), re.sub(r"^/bin/(ba)?sh -l?c\s+", "", cmd), str(it.get("exit_code"))))
        elif it.get("type") == "file_change":
            paths = ", ".join(c.get("path", "") for c in it.get("changes") or [])
            steps.append(("edit", "file change: " + paths, "0"))
        elif it.get("type") == "agent_message" and it.get("text"):
            msgs.append(it["text"])
    return steps, (msgs[0] if msgs else ""), (msgs[-1] if msgs else "")


def parse_diff(diff: str):
    """Unified diff -> [{path, new, deleted, rows:[(before_no, before_text, after_no, after_text, kind)]}]; kind: ctx, chg, hunk."""
    files, cur, dels, adds, la, lb = [], None, [], [], 0, 0

    def flush():
        nonlocal dels, adds, la, lb
        for i in range(max(len(dels), len(adds))):
            d = dels[i] if i < len(dels) else None
            a = adds[i] if i < len(adds) else None
            cur["rows"].append((la if d is not None else "", d, lb if a is not None else "", a, "chg"))
            la += d is not None
            lb += a is not None
        dels, adds = [], []

    for ln in diff.splitlines():
        if ln.startswith("diff --git"):
            if cur:
                flush()
            m = re.match(r"diff --git a/(\S+) b/(\S+)", ln)
            cur = {"path": m.group(2) if m else ln, "new": False, "deleted": False, "rows": [], "added": 0, "removed": 0}
            files.append(cur)
        elif cur is None:
            continue
        elif ln.startswith("new file"):
            cur["new"] = True
        elif ln.startswith("deleted file"):
            cur["deleted"] = True
        elif ln.startswith("@@"):
            flush()
            m = re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*)", ln)
            if m:
                la, lb = int(m.group(1)), int(m.group(2))
                cur["rows"].append(("", m.group(3).strip(), "", "", "hunk"))
        elif ln.startswith(("--- ", "+++ ", "index ", "similarity ", "rename ", "old mode", "new mode", "\\ ")):
            continue
        elif ln.startswith("+"):
            adds.append(ln[1:])
            cur["added"] += 1
        elif ln.startswith("-"):
            dels.append(ln[1:])
            cur["removed"] += 1
        elif cur["rows"]:
            flush()
            cur["rows"].append((la, ln[1:], lb, ln[1:], "ctx"))
            la += 1
            lb += 1
    if cur:
        flush()
    return files


def side_by_side(f) -> str:
    rows = []
    for a_no, a, b_no, b, k in f["rows"]:
        if k == "hunk":
            rows.append(f"<tr class='hunk'><td colspan='4'>{e(a) or '&nbsp;'}</td></tr>")
        elif k == "ctx":
            rows.append(f"<tr><td class='n'>{a_no}</td><td>{e(a)}</td><td class='n'>{b_no}</td><td>{e(b)}</td></tr>")
        else:
            left = f"<td class='n del'>{a_no}</td><td class='del'>{e(a)}</td>" if a is not None else "<td class='n none'></td><td class='none'></td>"
            right = f"<td class='n add'>{b_no}</td><td class='add'>{e(b)}</td>" if b is not None else "<td class='n none'></td><td class='none'></td>"
            rows.append(f"<tr>{left}{right}</tr>")
    note = " · new file" if f["new"] else " · file deleted" if f["deleted"] else ""
    return (f"<div class='file'><div class='fname'><b>{e(f['path'])}</b><span class='m'>{note} · "
            f"<span class='plus'>+{f['added']}</span> <span class='minus'>−{f['removed']}</span></span></div>"
            f"<div class='sbs'><table><colgroup><col style='width:46px'><col><col style='width:46px'><col></colgroup><thead><tr><th colspan='2'>Before: the code the agent started from</th>"
            f"<th colspan='2'>After: the code the agent left</th></tr></thead><tbody>{''.join(rows)}</tbody></table></div></div>")


def strip(steps) -> str:
    if not steps:
        return "<p class='m'>No transcript.</p>"
    blocks = "".join(
        f"<i class='{'fail' if x not in ('0', 'None') else ''}' style='background:{KINDS[k][1]}' title='{e((KINDS[k][0] + ': ' + c)[:300], quote=True)}'></i>"
        for k, c, x in steps)
    counts = {k: sum(1 for s in steps if s[0] == k) for k in KINDS}
    legend = " ".join(f"<span class='lg'><i style='background:{KINDS[k][1]}'></i>{KINDS[k][0]} {counts[k]}</span>" for k in KINDS if counts[k])
    return f"<div class='strip'>{blocks}</div><div class='m'>{legend} · one block per command, left to right in the order it ran; a dark outline marks a command that returned an error. Hover a block to see the command.</div>"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("run_dir")
    ap.add_argument("--out", default="")
    ap.add_argument("--repo", default=str(Path(__file__).resolve().parents[1]))
    ap.add_argument("--tasks", default="", help="task file of the run; default: the one recorded in the run's summary, else bench/coding-agent/tasks.json")
    ap.add_argument("--node-hourly-usd", type=float, default=0.0, help="GPU node price per hour; adds the cost figures")
    ap.add_argument("--summary-only", action="store_true",
                    help="leave out the issue text, the agent's commands and words, the code changes and the test names; "
                         "keep the scores, times, tokens and links to the public sources. Use this for a report you share")
    ap.add_argument("--title", default="", help="page title; default: a title with the run name")
    a = ap.parse_args()
    rd = Path(a.run_dir)
    sp = Path(str(rd) + ".json")
    summ = json.loads(sp.read_text()) if sp.exists() else {}
    cfg = summ.get("config") or {}
    tfile = Path(a.tasks) if a.tasks else Path(cfg.get("tasks") or "")
    if not tfile.is_file():
        tfile = Path(a.repo) / "bench" / "coding-agent" / "tasks.json"
    tasks = json.loads(tfile.read_text())

    rows = []
    for t in tasks["tasks"]:
        iid = t["instance_id"]
        res = [json.loads(p.read_text()) for p in sorted((rd / iid).glob("attempt-*/result.json"))]
        final = next((r for r in res if r.get("resolved")), res[-1] if res else None)
        if not final:
            continue
        adir = rd / iid / f"attempt-{final.get('attempt', 1)}"
        patch = (adir / "model.patch").read_text(errors="replace") if (adir / "model.patch").exists() else ""
        steps, first, last = transcript(adir / "agent.jsonl")
        evlog = (adir / "eval.log").read_text(errors="replace") if (adir / "eval.log").exists() else ""
        net = sum(evlog.count(x) for x in ("CERTIFICATE_VERIFY_FAILED", "Too Many Requests", "Max retries exceeded", "Temporary failure in name resolution"))
        tk = (final.get("codex") or {}).get("tokens") or {}
        tot = lambda k: sum(((x.get("codex") or {}).get("tokens") or {}).get(k) or 0 for x in res)  # noqa: E731  all attempts of this bug
        rows.append(dict(t=t, iid=iid, final=final, n_attempts=len(res), files=parse_diff(patch), steps=steps, first=first, last=last,
                         ok=bool(final.get("resolved")), mins=(final.get("agent_s") or 0) / 60, tin=tk.get("input") or 0, net=net,
                         timeout=final.get("agent_exit") == 124, errors=(final.get("codex") or {}).get("errors") or [],
                         first_ok=bool(res[0].get("resolved")),
                         cached=tk.get("cached") or 0, tout=tk.get("output") or 0,
                         att_mins=[(x.get("agent_s") or 0) / 60 for x in res], all_mins=sum((x.get("agent_s") or 0) for x in res) / 60, all_in=tot("input"), all_cached=tot("cached"), all_out=tot("output")))
    if not rows:
        print(f"no graded attempts under {rd}")
        return 1

    n, nres = len(rows), sum(r["ok"] for r in rows)
    wall = (summ.get("wall_s") or 0) / 60
    tin, cached, tout = sum(r["all_in"] for r in rows), sum(r["all_cached"] for r in rows), sum(r["all_out"] for r in rows)
    n_att = sum(r["n_attempts"] for r in rows)
    med = statistics.median(m for r in rows for m in r["att_mins"])
    kpis = [(f"{nres} of {n}", f"bugs resolved; {sum(r['first_ok'] for r in rows)} of them on the first attempt"), (f"{wall:.0f} min", "whole run" + (f", {cfg.get('parallel')} at a time" if cfg.get("parallel") else "")),
            (f"{med:.1f} min", "median agent time per attempt"), (f"{tin / 1e6:.1f}M", f"input tokens over {n_att} attempts, {100 * cached / tin:.0f}% from the prefix cache" if tin else "input tokens"),
            (f"{tout / 1e6:.2f}M", "output tokens")]
    if a.node_hourly_usd and wall and nres:
        cost = a.node_hourly_usd * round(wall, 1) / 60   # the run report states wall time to 0.1 min; use the same figure
        kpis.append((f"${cost / nres:.2f}", f"GPU node cost per resolved bug (${cost:.0f} for the run at ${a.node_hourly_usd:g}/h)"))
    kpi_html = "".join(f"<div class='kpi'><div class='k'>{e(k)}</div><div class='m'>{e(v)}</div></div>" for k, v in kpis)

    tiles = "".join(f"<a class='tile {'ok' if r['ok'] else 'bad'}' href='#{e(r['iid'])}' title='{e(r['iid'])}'><b>{e(r['iid'].split('__')[-1])}</b>"
                    + f"<span>{r['mins']:.0f} min · {len(r['steps'])} cmds{' · time limit' if r['timeout'] else ''}</span></a>" for r in rows)
    mx_m, mx_t = max(r["all_mins"] for r in rows) or 1, max(r["all_in"] for r in rows) or 1
    bars = "".join(
        f"<tr><td class='bn'><a href='#{e(r['iid'])}'>{e(r['iid'].split('__')[-1])}</a>{f" <span class='m'>×{r['n_attempts']}</span>" if r['n_attempts'] > 1 else ''}</td>"
        + f"<td class='bc'><div class='bar {'ok' if r['ok'] else 'bad'}' style='width:{78 * r['all_mins'] / mx_m:.1f}%'></div><span>{r['all_mins']:.1f} min</span></td>"
        + f"<td class='bc'><div class='bar cache' style='width:{78 * r['all_cached'] / mx_t:.1f}%'></div><div class='bar fresh' style='width:{78 * (r['all_in'] - r['all_cached']) / mx_t:.1f}%'></div>"
        + f"<span>{f"{r['all_in'] / 1e6:.2f}M" if r['all_in'] else 'not recorded (the agent hit its time limit)'}</span></td></tr>" for r in rows)

    egress = cfg.get("egress")
    details = [("Model and endpoint", f"{cfg.get('model')} at {cfg.get('endpoint')}"), ("Coding tool", f"Codex CLI {summ.get('codex_version', '')}"),
               ("Context / reasoning", f"{cfg.get('ctx')} tokens / {cfg.get('reasoning')}"), ("Attempts per bug", f"up to {cfg.get('attempts')}"),
               ("Agent's network", "locked: the agent pod reaches only what the harness allows; graded in a separate clean pod" if egress == "locked" else f"{egress or 'open'}: NOT a valid score if the agent could reach the internet"),
               ("Tasks", f"{n} from SWE-bench Verified, revision {str(tasks.get('revision', ''))[:10]}"),
               ("Done rule", "every test that had to start passing passes, and every test that had to keep passing still passes"),
               ("Start / end (UTC)", f"{summ.get('start', '')} / {summ.get('end', '')}")]
    if a.summary_only:
        details = [d for d in details if not d[0].startswith("Start / end")]
    det_html = "".join(f"<tr><td>{e(k)}</td><td>{e(str(v))}</td></tr>" for k, v in details)
    title = a.title or f"Coding agent on real bugs: visual report, run {rd.name}"
    tile_hint = "Click a tile for that bug's numbers and links." if a.summary_only else "Click a tile to see what the agent did."
    foot = ("This summary leaves out the issue text, the agent's commands and words, the code changes and the test names, because they belong to the "
            "projects under test. Each bug links to its public sources. Run scripts/coding_agent_report.py without --summary-only to build the full "
            "report on your own machine.") if a.summary_only else (
            "Built by scripts/coding_agent_report.py from the run's own files (transcripts, patches, grading results). \"Before\" and \"After\" are "
            "reconstructed from each patch, so they show the changed parts of each file with a few lines around them, not whole files.")

    cards = []
    for r in rows:
        t, fin = r["t"], r["final"]
        gh, pr = f"https://github.com/{t['repo']}", r["iid"].rsplit("-", 1)[-1]
        issue = t.get("problem_statement", "")
        st = ((fin.get("grading") or {}).get("tests_status")) or {}
        f2p_ok, f2p_bad = (st.get("FAIL_TO_PASS") or {}).get("success", []), (st.get("FAIL_TO_PASS") or {}).get("failure", [])
        p2p_ok, p2p_bad = (st.get("PASS_TO_PASS") or {}).get("success", []), (st.get("PASS_TO_PASS") or {}).get("failure", [])
        if not st:
            f2p_bad = as_list(t.get("FAIL_TO_PASS"))
        tl = "".join(f"<li class='ok'>✔ {e(x)}</li>" for x in f2p_ok[:12]) + "".join(f"<li class='bad'>✘ {e(x)}</li>" for x in f2p_bad[:12])
        more = len(f2p_ok) + len(f2p_bad) - min(len(f2p_ok), 12) - min(len(f2p_bad), 12)
        why = ""
        if not r["ok"]:
            why = ("no patch was produced" if not fin.get("patch_bytes") else f"{len(f2p_bad)} of the tests that had to start passing still fail" if f2p_bad
                   else f"{len(p2p_bad)} tests that had to keep passing now fail" if p2p_bad else f"status: {fin.get('status')}")
        files_html = "".join(side_by_side(f) for f in r["files"]) or "<p class='m'>The agent left no change.</p>"
        nadd, nrem = sum(f["added"] for f in r["files"]), sum(f["removed"] for f in r["files"])
        if a.summary_only:
            counts = {k: sum(1 for x in r["steps"] if x[0] == k) for k in KINDS}
            what = ", ".join(f"{counts[k]} {KINDS[k][0].lower()}" for k in KINDS if counts[k]) or "no transcript"
            cards.append(f"""<section class="card" id="{e(r['iid'])}">
<h2>{e(r['iid'])} <span class="pill {'ok' if r['ok'] else 'bad'}">{'resolved' if r['ok'] else 'not resolved'}</span>{' <span class="pill warn">stopped at the time limit</span>' if r['timeout'] else ''}{' <span class="pill warn">tests need an outside website</span>' if r['net'] and not r['ok'] else ''}</h2>
<div class="m">{e(t['repo'])} · {e(str(t.get('difficulty')))} · attempt {fin.get('attempt')} of {r['n_attempts']} · {r['mins']:.1f} min ·
 {f"{r['tin'] / 1e6:.2f}M tokens in ({100 * r['cached'] / r['tin']:.0f}% cached), {r['tout'] / 1e3:.1f}k out" if r['tin'] else "tokens not recorded"}</div>
<p>Commands the agent ran: {len(r['steps'])} ({e(what)}). Change it left: {len(r['files'])} file{'s' if len(r['files']) != 1 else ''}, <span class="plus">+{nadd}</span> <span class="minus">−{nrem}</span> lines.</p>
<p>{'<b class="okt">Resolved.</b>' if r['ok'] else f'<b class="badt">Not resolved:</b> {e(why)}.'}
 Tests that had to start passing: {len(f2p_ok)} of {len(f2p_ok) + len(f2p_bad)}. Tests that had to keep passing: {len(p2p_ok)} of {len(p2p_ok) + len(p2p_bad)}.</p>
<p class="m">Public sources: <a href="{gh}/pull/{pr}">the issue's fix in {e(t['repo'])}</a> · <a href="{gh}/tree/{t['base_commit']}">the code at the starting commit</a> · task <code>{e(r['iid'])}</code> in <a href="{e(tasks['source'])}">SWE-bench Verified</a></p>
</section>""")
            continue
        cards.append(f"""<section class="card" id="{e(r['iid'])}">
<h2>{e(r['iid'])} <span class="pill {'ok' if r['ok'] else 'bad'}">{'resolved' if r['ok'] else 'not resolved'}</span>{' <span class="pill warn">stopped at the time limit</span>' if r['timeout'] else ''}{' <span class="pill warn">tests need an outside website</span>' if r['net'] and not r['ok'] else ''}</h2>
<div class="m">{e(t['repo'])} · {e(str(t.get('difficulty')))} · attempt {fin.get('attempt')} of {r['n_attempts']} · {r['mins']:.1f} min · {len(r['steps'])} commands ·
 {f"{r['tin'] / 1e6:.2f}M tokens in ({100 * r['cached'] / r['tin']:.0f}% cached), {r['tout'] / 1e3:.1f}k out" if r['tin'] else "tokens not recorded"} ·
 <a href="{gh}/tree/{t['base_commit']}">code at the starting commit</a> · <a href="{gh}/pull/{pr}">the human fix</a> (never shown to the agent)</div>
<h3><span class="num">1</span>The bug</h3>
<details{' open' if len(issue) < 900 else ''}><summary>The GitHub issue the agent was given ({len(issue.split())} words)</summary><pre class="issue">{e(issue)}</pre></details>
<h3><span class="num">2</span>What the agent did</h3>
{strip(r['steps'])}
{f"<p class='say'><b>Its plan, in its own words:</b> {e(r['first'][:600])}</p>" if r['first'] and r['first'] != r['last'] else ""}
<h3><span class="num">3</span>Before and after <span class="m">{len(r['files'])} file{'s' if len(r['files']) != 1 else ''} · <span class="plus">+{nadd}</span> <span class="minus">−{nrem}</span> lines</span></h3>
{files_html}
<h3><span class="num">4</span>The agent's summary</h3>
<p class="say">{e(r['last'][:1200]) or "<span class='m'>It ended without a final message.</span>"}</p>
<h3><span class="num">5</span>The grade</h3>
<p>{'<b class="okt">Resolved.</b>' if r['ok'] else f'<b class="badt">Not resolved:</b> {e(why)}.'}
 Tests that had to start passing: {len(f2p_ok)} of {len(f2p_ok) + len(f2p_bad)}. Tests that had to keep passing: {len(p2p_ok)} of {len(p2p_ok) + len(p2p_bad)}.</p>
<ul class="tests">{tl}{f"<li class='m'>and {more} more</li>" if more > 0 else ""}</ul>
{f"<p class='note'><b>Read this miss with care.</b> The grading log has {r['net']} errors from tests that call an outside website (certificate or rate-limit errors). Those tests cannot pass in a sandbox that has no working route to that site, whatever the patch does, so the failing tests here are at least partly the environment and not the change the agent made.</p>" if r['net'] and not r['ok'] else ""}
{f"<p class='note'><b>The agent was stopped at its time limit</b> while still working. What it had changed by then was graded as it was.</p>" if r['timeout'] else ""}
{f"<p class='note'><b>The agent stopped with an error:</b> {e(str(r['errors'][0])[:300])}</p>" if r['errors'] else ""}
</section>""")

    label = cfg.get("target_label") or rd.name
    page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{e(title.split(", run ")[0])}</title><style>
body{{font:14px/1.5 -apple-system,Segoe UI,Helvetica,Arial,sans-serif;margin:24px auto;max-width:1180px;padding:0 16px;color:#1f2937;background:#f8fafc}}
h1{{font-size:24px;margin:0 0 4px}} h2{{font-size:17px;margin:0 0 4px}} h3{{font-size:14.5px;margin:18px 0 8px}} a{{color:#2563eb}}
.m{{color:#6b7280;font-size:12.5px;font-weight:400}} .card{{background:#fff;border:1px solid #e5e7eb;border-radius:12px;padding:16px 18px;margin:14px 0}}
.kpis{{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px;margin:14px 0}}
.kpi{{background:#fff;border:1px solid #e5e7eb;border-radius:12px;padding:12px 14px}} .kpi .k{{font-size:26px;font-weight:800;color:#0f172a}}
.tiles{{display:grid;grid-template-columns:repeat(auto-fill,minmax(128px,1fr));gap:8px}}
.tile{{display:block;border-radius:10px;padding:8px 10px;text-decoration:none;color:#0f172a;border:1px solid}} .tile b{{display:block;font-size:13px}} .tile span{{font-size:11.5px;color:#475569}}
.tile.ok{{background:#dcfce7;border-color:#86efac}} .tile.bad{{background:#fee2e2;border-color:#fca5a5}}
table.bars{{border-collapse:collapse;width:100%}} table.bars th{{text-align:left;font-size:12px;color:#6b7280;padding:2px 6px}}
.bn{{width:150px;font-size:12.5px;padding:2px 6px;white-space:nowrap}} .bc{{padding:2px 6px;white-space:nowrap}} .bc span{{font-size:11.5px;color:#475569;margin-left:6px;vertical-align:middle}}
.bar{{display:inline-block;height:12px;border-radius:3px;vertical-align:middle}} .bar.ok{{background:#22c55e}} .bar.bad{{background:#ef4444}} .bar.cache{{background:#93c5fd;border-radius:3px 0 0 3px}} .bar.fresh{{background:#1d4ed8;border-radius:0 3px 3px 0}}
table.det{{border-collapse:collapse}} table.det td{{padding:4px 12px 4px 0;vertical-align:top;border-bottom:1px solid #f1f5f9}} table.det td:first-child{{color:#6b7280;white-space:nowrap}}
.pill{{display:inline-block;padding:1px 10px;border-radius:10px;font-size:12px;font-weight:700;vertical-align:middle}} .pill.ok{{background:#dcfce7;color:#166534}} .pill.bad{{background:#fee2e2;color:#991b1b}} .pill.warn{{background:#fef3c7;color:#92400e}}
.note{{background:#fffbeb;border-left:4px solid #f59e0b;border-radius:6px;padding:8px 12px;margin:8px 0}}
.num{{display:inline-flex;width:22px;height:22px;border-radius:50%;background:#0f172a;color:#fff;font-size:12px;align-items:center;justify-content:center;margin-right:8px}}
.strip{{display:flex;flex-wrap:wrap;gap:2px;margin:4px 0 6px}} .strip i{{width:13px;height:20px;border-radius:3px;display:block}} .strip i.fail{{outline:2px solid #0f172a;outline-offset:-2px}}
.lg{{margin-right:12px;white-space:nowrap}} .lg i{{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:4px}}
.say{{background:#f1f5f9;border-left:4px solid #94a3b8;border-radius:6px;padding:8px 12px;white-space:pre-wrap;margin:6px 0}}
pre.issue{{white-space:pre-wrap;font:12px/1.45 ui-monospace,Menlo,monospace;background:#f1f5f9;border-radius:8px;padding:10px;max-height:340px;overflow:auto}}
summary{{cursor:pointer;color:#2563eb}} .file{{margin:8px 0 12px}} .fname{{font:12.5px ui-monospace,Menlo,monospace;padding:6px 10px;background:#0f172a;color:#e2e8f0;border-radius:8px 8px 0 0}} .fname .m{{color:#94a3b8}}
.sbs{{max-height:560px;overflow:auto;border:1px solid #e5e7eb;border-top:0;border-radius:0 0 8px 8px}}
.sbs table{{border-collapse:collapse;width:100%;table-layout:fixed;font:12px/1.45 ui-monospace,Menlo,monospace}}
.sbs th{{position:sticky;top:0;background:#e2e8f0;text-align:left;padding:5px 8px;font:600 12px -apple-system,Segoe UI,sans-serif;z-index:1}}
.sbs td{{padding:1px 8px;white-space:pre-wrap;word-break:break-word;vertical-align:top}} .sbs td.n{{width:44px;color:#94a3b8;text-align:right;user-select:none;background:#f8fafc}}
.sbs td.del{{background:#fee2e2}} .sbs td.add{{background:#dcfce7}} .sbs td.none{{background:repeating-linear-gradient(45deg,#f1f5f9,#f1f5f9 6px,#e9eef5 6px,#e9eef5 12px)}}
.sbs tr.hunk td{{background:#eff6ff;color:#1d4ed8;font-size:11.5px;padding:3px 8px;border-top:1px solid #dbeafe}}
.plus{{color:#16a34a;font-weight:700}} .minus{{color:#dc2626;font-weight:700}} .okt{{color:#166534}} .badt{{color:#991b1b}}
ul.tests{{list-style:none;padding:0;margin:4px 0;font:12px ui-monospace,Menlo,monospace}} ul.tests li.ok{{color:#166534}} ul.tests li.bad{{color:#991b1b}}
.flow{{display:flex;gap:8px;align-items:stretch;flex-wrap:wrap}} .flow div{{flex:1;min-width:150px;background:#f1f5f9;border-radius:10px;padding:8px 10px;font-size:12.5px}} .flow b{{display:block;font-size:13px}}
</style></head><body>
<h1>{e(title.split(", run ")[0])}</h1>
<div class="m">{e(label)}{"" if a.summary_only else " · run " + e(rd.name)} · OpenAI Codex CLI {e(str(summ.get('codex_version', '')))} with the model under test · tasks from
<a href="{e(tasks['source'])}">SWE-bench Verified</a></div>
<div class="kpis">{kpi_html}</div>
<div class="card"><h2>The {n} bugs at a glance</h2><div class="m" style="margin-bottom:8px">Green: the hidden tests passed. Red: they did not. {tile_hint}</div><div class="tiles">{tiles}</div></div>
<div class="card"><h2>Time and tokens per bug</h2>
<table class="bars"><tr><th></th><th>Agent time, all attempts (green resolved, red not; ×2 = two attempts)</th><th>Input tokens, all attempts (light: served from the prefix cache, dark: computed)</th></tr>{bars}</table></div>
<div class="card"><h2>How one bug runs</h2><div class="flow">
<div><b>1 · The bug</b>a real GitHub issue; the repository at the commit before the fix</div>
<div><b>2 · The agent works</b>Codex asks the model what to do, runs the commands it asks for, repeats</div>
<div><b>3 · Before and after</b>the difference between the starting code and what the agent left is saved as a patch</div>
<div><b>4 · Summary</b>the agent says what it changed</div>
<div><b>5 · The grade</b>a clean pod applies the patch and runs the issue's hidden tests</div></div>
<h3>Run details</h3><table class="det">{det_html}</table></div>
{''.join(cards)}
<p class="m">{e(foot, quote=False)}</p>
</body></html>"""
    page = re.sub(r"\b\d{12}(?=\.dkr\.ecr)", "<account-id>", page)
    out = Path(a.out).expanduser() if a.out else Path(str(rd) + "-visual.html")
    out.write_text(page, encoding="utf-8")
    print(f"wrote {out}: {nres} resolved of {n}, {len(page) // 1024} KB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
