#!/usr/bin/env python3
"""Turns the agent's review.json into a GitHub "create a review" request body.

Inline comments are kept only on lines that appear in the diff (GitHub rejects the whole review otherwise). Other
findings go in the review body. The review event is always COMMENT: the bot never approves or requests changes.

The agent's text is untrusted, so it's cleaned before it's posted: images and HTML are removed (they can load
external URLs), @mentions are broken so nobody is notified, and lengths are capped.

usage: post-review.py --review review.json --diff pr.diff --meta meta.json --commit SHA --run-url URL
                      --out payload.json --fallback payload-body-only.json [--max-comments 15]
"""

from __future__ import annotations

import argparse
import json
import re
import sys

SEVERITIES = ["critical", "major", "minor", "nit"]
MAX_BODY = 3000
MAX_SUMMARY = 3000
MAX_SUGGESTION = 4000


def commentable_lines(diff: str) -> dict[str, set[int]]:
    """Map each file in a unified diff to the new-file line numbers GitHub accepts comments on (RIGHT side)."""
    lines: dict[str, set[int]] = {}
    path = None
    new_line = 0
    in_hunk = False
    for raw in diff.splitlines():
        if raw.startswith("diff --git "):
            path, in_hunk = None, False
        elif raw.startswith("+++ ") and not in_hunk:
            target = raw[4:].strip()
            path = None if target == "/dev/null" else re.sub(r"^b/", "", target)
            if path is not None:
                lines.setdefault(path, set())
        elif raw.startswith("@@"):
            m = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@", raw)
            in_hunk = bool(m) and path is not None
            if m:
                new_line = int(m.group(1))
        elif in_hunk:
            if raw.startswith("+") or raw.startswith(" "):
                lines[path].add(new_line)
                new_line += 1
            elif raw.startswith("-") or raw.startswith("\\"):
                pass  # deleted line or "\ No newline at end of file": no new-file line
            else:
                in_hunk = False
    return lines


def clean(text: object, limit: int) -> str:
    text = str(text or "")
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "[image removed]", text)   # Markdown images
    text = re.sub(r"<[^>]+>", "", text)                                 # HTML tags, including <img>
    # Break @mentions so nobody is notified. An @ inside a word, as in an email address, is left alone.
    text = re.sub(r"(?<![A-Za-z0-9._%+-])@(?=[A-Za-z0-9])", "@\u200b", text)
    text = text.strip()
    if len(text) > limit:
        text = text[:limit].rstrip() + " …"
    return text


def as_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def finding_text(f: dict, with_location: bool) -> str:
    sev = f["severity"]
    head = f"**{sev.capitalize()}: {f['title']}**" if f["title"] else f"**{sev.capitalize()}**"
    if with_location and f["path"]:
        loc = f["path"] + (f":{f['line']}" if f["line"] else "")
        head = f"{head} (`{loc}`)"
    parts = [head]
    if f["body"]:
        parts.append(f["body"])
    if f["suggestion"] is not None and not with_location:
        parts.append("```suggestion\n" + f["suggestion"] + "\n```")
    return "\n\n".join(parts)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--review", required=True)
    ap.add_argument("--diff", required=True)
    ap.add_argument("--meta", required=True)
    ap.add_argument("--commit", required=True)
    ap.add_argument("--run-url", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--fallback", required=True)
    ap.add_argument("--max-comments", type=int, default=15)
    args = ap.parse_args()

    review = json.load(open(args.review, encoding="utf-8"))
    meta = json.load(open(args.meta, encoding="utf-8"))
    valid = commentable_lines(open(args.diff, encoding="utf-8", errors="replace").read())

    findings = []
    for raw in review.get("findings") or []:
        if not isinstance(raw, dict):
            continue
        sev = str(raw.get("severity", "")).lower()
        path = str(raw.get("path") or "").strip().removeprefix("./").removeprefix("b/")
        suggestion = raw.get("suggestion")
        findings.append({
            "severity": sev if sev in SEVERITIES else "minor",
            "path": path,
            "line": as_int(raw.get("line")),
            "start_line": as_int(raw.get("start_line")),
            "title": clean(raw.get("title"), 200).replace("\n", " "),
            "body": clean(raw.get("body"), MAX_BODY),
            "suggestion": None if suggestion is None else str(suggestion)[:MAX_SUGGESTION],
        })
    findings.sort(key=lambda f: SEVERITIES.index(f["severity"]))
    dropped = max(0, len(findings) - args.max_comments)
    findings = findings[: args.max_comments]

    inline, general = [], []
    for f in findings:
        lines = valid.get(f["path"], set())
        if f["line"] is not None and f["line"] in lines:
            comment = {"path": f["path"], "line": f["line"], "side": "RIGHT", "body": finding_text(f, False)}
            start = f["start_line"]
            if start is not None and start < f["line"] and all(n in lines for n in range(start, f["line"] + 1)):
                comment["start_line"] = start
                comment["start_side"] = "RIGHT"
            elif f["suggestion"] is not None and start is not None and start != f["line"]:
                # The suggestion was written for a range we can't anchor, so it would replace the wrong lines.
                comment["body"] = finding_text({**f, "suggestion": None}, False)
            inline.append(comment)
        else:
            general.append(f)

    counts = {s: sum(1 for f in findings if f["severity"] == s) for s in SEVERITIES}
    tally = ", ".join(f"{n} {s}" for s, n in counts.items() if n) or "no findings"

    def body(general_findings: list[dict]) -> str:
        out = ["### Ergo review", "", clean(review.get("summary"), MAX_SUMMARY) or "(no summary)", ""]
        if general_findings:
            out += ["#### Findings not attached to a line", ""]
            out += [finding_text(f, True) + "\n" for f in general_findings]
        if dropped:
            what = "1 lower-severity finding was" if dropped == 1 else f"{dropped} lower-severity findings were"
            out += [f"_{what} left out (limit {args.max_comments}, ERGO_MAX_COMMENTS)._", ""]
        out += [
            "---",
            f"Reviewed commit `{args.commit[:12]}` · {tally} · Harness: `{meta.get('harness')}` · "
            f"Model: `{meta.get('model')}` · Reasoning effort: `{meta.get('reasoning_effort')}` · "
            f"Agent time: {meta.get('duration_seconds')}s · [Workflow run]({args.run_url})",
            "",
            "> [!NOTE]",
            "> Automated review by Amazon Ergo 1.0. It can miss problems or be wrong. A person still decides whether to merge.",
        ]
        return "\n".join(out)

    payload = {"commit_id": args.commit, "event": "COMMENT", "body": body(general), "comments": inline}
    fallback = {"commit_id": args.commit, "event": "COMMENT", "body": body(findings), "comments": []}
    json.dump(payload, open(args.out, "w", encoding="utf-8"), ensure_ascii=False)
    json.dump(fallback, open(args.fallback, "w", encoding="utf-8"), ensure_ascii=False)
    print(f"{len(inline)} inline comments, {len(general)} in the review body, {dropped} dropped ({tally}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
