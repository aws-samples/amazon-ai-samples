# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Report helpers for bench/scenarios.py (stdlib only): document model, markdown + HTML output, inline SVG charts,
verdict rules, findings, cost view, plain-language errors and run comparison."""
import html, json, re, statistics as st

RUNNER_VERSION = "2.0"
NO_TARGET = "no target set"
COLORS = ["#1f77b4", "#d62728", "#2ca02c"]


# ---------------------------------------------------------------- small helpers
def num(x, d=1):
    return "n/a" if x is None else ("%.*f" % (d, x))


def med(v):
    v = [x for x in v if x is not None]
    return st.median(v) if v else None


def spread(v):
    """min / median / max and spread (max-min, and as % of the median)."""
    v = [x for x in v if x is not None]
    if not v: return None
    m = st.median(v)
    return dict(n=len(v), min=min(v), median=m, max=max(v), spread=max(v) - min(v), spread_pct=((max(v) - min(v)) / m * 100) if m else None)


def plain(raw):
    """Short plain reason for a raw error string. The raw text goes to the Raw detail appendix."""
    r = (raw or "").lower()
    if not r: return "Unknown error."
    if "with stream" in r: return "This server version cannot stream tool calls."
    if "jinja" in r or ("tools" in r and "http 5" in r) or "tool" in r and ("http 400" in r or "http 500" in r):
        return "The server was not started with tool-call support (--jinja)."
    if "connection refused" in r or "connectionrefused" in r: return "The server could not be reached."
    if "timed out" in r or "timeout" in r: return "The server took too long to answer."
    if "context" in r and ("exceed" in r or "larger" in r or "too" in r): return "The prompt was longer than the server's context size."
    if "http 404" in r or "not found" in r: return "The server does not offer this feature."
    if "http 501" in r or "not_supported" in r or "not support" in r: return "The server does not support this feature."
    if "http 5" in r or "500" in r: return "The server hit an internal error."
    if "http 4" in r or "400" in r: return "The server rejected the request."
    if "remotedisconnected" in r or "reset" in r or "broken pipe" in r: return "The server closed the connection."
    return "The request failed."


# ---------------------------------------------------------------- document model
class Doc:
    def __init__(s): s.b = []
    def h(s, l, t): s.b.append(("h", l, t))
    def p(s, t): s.b.append(("p", t))
    def quote(s, t): s.b.append(("quote", t))
    def ul(s, items): s.b.append(("ul", list(items)))
    def table(s, head, rows): s.b.append(("table", head, [list(map(str, r)) for r in rows]))
    def code(s, t): s.b.append(("code", t))
    def svg(s, fname, title, text): s.b.append(("svg", fname, title, text))
    def details(s, title, t): s.b.append(("details", title, t))
    def box(s, title, items): s.b.append(("box", title, list(items)))


def _cell(t): return str(t).replace("|", "\\|").replace("\n", "<br>")


def to_md(d, drop=()):
    L = []
    for b in d.b:
        k = b[0]
        if k == "h": L += ["", "#" * b[1] + " " + b[2], ""]
        elif k == "p": L += [b[1], ""]
        elif k == "quote": L += ["> " + b[1], ""]
        elif k == "ul": L += ["- " + x for x in b[1]] + [""]
        elif k == "box": L += ["> **%s**" % b[1], ">"] + ["> - " + x for x in b[2]] + [""]
        elif k == "code": L += ["```", b[1], "```", ""]
        elif k == "svg": L += ["![%s](%s)" % (b[2], b[1]), ""]
        elif k == "details": L += ["<details><summary>%s</summary>" % html.escape(b[1]), "", "```", b[2], "```", "", "</details>", ""]
        elif k == "table":
            L.append("| " + " | ".join(_cell(x) for x in b[1]) + " |"); L.append("|" + "---|" * len(b[1]))
            for r in b[2]: L.append("| " + " | ".join(_cell(x) for x in r) + " |")
            L.append("")
    return re.sub(r"\n{3,}", "\n\n", "\n".join(L)).strip() + "\n"


def _inl(t):
    t = html.escape(str(t))
    t = re.sub(r"`([^`]+)`", r"<code>\1</code>", t)
    return re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", t)


def _vcls(t):
    m = re.match(r"\s*(PASS|WARN|FAIL|SKIPPED|NO TARGET)", str(t))
    return {"PASS": "pass", "WARN": "warn", "FAIL": "fail", "SKIPPED": "skip", "NO TARGET": "skip"}[m.group(1)] if m else ""


CSS = """body{font:15px/1.5 system-ui,sans-serif;max-width:1100px;margin:2em auto;padding:0 1em;color:#1c1c1c}
h1,h2,h3{line-height:1.2}h2{border-bottom:1px solid #ddd;padding-bottom:.2em;margin-top:2em}
table{border-collapse:collapse;margin:1em 0;font-size:13px;display:block;overflow-x:auto}
td,th{border:1px solid #ccc;padding:4px 8px;text-align:left;vertical-align:top}th{background:#f2f2f2}
code,pre{background:#f5f5f5;font-size:13px}pre{padding:.7em;overflow-x:auto}code{padding:0 3px}
blockquote{border-left:4px solid #c9a227;background:#fff8e1;margin:1em 0;padding:.4em 1em}
.box{border:2px solid #1f77b4;background:#eef5fb;padding:.6em 1.2em;border-radius:6px;margin:1em 0}
.pass{background:#d9f2d9;font-weight:600}.warn{background:#fff0c2;font-weight:600}.fail{background:#f8d0d0;font-weight:600}.skip{background:#eee;color:#555}
figure{margin:1em 0}details{margin:.5em 0}summary{cursor:pointer}"""


def to_html(d, title):
    o = ["<!doctype html><html lang=en><meta charset=utf-8><title>%s</title><style>%s</style><body>" % (html.escape(title), CSS)]
    for b in d.b:
        k = b[0]
        if k == "h": o.append("<h%d>%s</h%d>" % (b[1], _inl(b[2]), b[1]))
        elif k == "p": o.append("<p>%s</p>" % _inl(b[1]))
        elif k == "quote": o.append("<blockquote>%s</blockquote>" % _inl(b[1]))
        elif k == "ul": o.append("<ul>%s</ul>" % "".join("<li>%s</li>" % _inl(x) for x in b[1]))
        elif k == "box": o.append("<div class=box><strong>%s</strong><ul>%s</ul></div>" % (_inl(b[1]), "".join("<li>%s</li>" % _inl(x) for x in b[2])))
        elif k == "code": o.append("<pre>%s</pre>" % html.escape(b[1]))
        elif k == "svg": o.append("<figure>%s</figure>" % b[3])
        elif k == "details": o.append("<details><summary>%s</summary><pre>%s</pre></details>" % (html.escape(b[1]), html.escape(b[2])))
        elif k == "table":
            o.append("<table><tr>%s</tr>" % "".join("<th>%s</th>" % _inl(x) for x in b[1]))
            for r in b[2]: o.append("<tr>%s</tr>" % "".join("<td class='%s'>%s</td>" % (_vcls(x), _inl(x).replace("\n", "<br>")) for x in r))
            o.append("</table>")
    return "\n".join(o) + "\n</body></html>\n"


# ---------------------------------------------------------------- SVG charts
def nice_ticks(lo, hi, n=5):
    if hi <= lo: hi = lo + 1
    raw = (hi - lo) / n; mag = 10 ** (len(str(int(raw))) - 1) if raw >= 1 else 10 ** (-(len(str(int(1 / raw))) if raw > 0 else 1))
    step = min((m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw), default=raw)
    t, v = [], (int(lo / step)) * step
    while v <= hi + step * 0.999:
        t.append(round(v, 10)); v += step
        if len(t) > 12: break
    return t


def line_chart(title, xlabel, ylabel, series, xcat=False, w=640, h=360):
    """series: [dict(name, pts=[(x, y)])]. xcat: evenly spaced x positions (for 1,2,4,8). Returns an SVG string or None."""
    pts = [p for s in series for p in s["pts"] if p[0] is not None and p[1] is not None]
    if not pts: return None
    L, R_, T, B = 62, 20, 44, 52; pw, ph = w - L - R_, h - T - B
    xs = sorted({p[0] for p in pts})
    ymax = nice_ticks(0, max(p[1] for p in pts) * 1.08 or 1)[-1]; yt = nice_ticks(0, ymax)
    ymax = yt[-1] or 1
    if xcat: X = lambda x: L + (pw * xs.index(x) / (len(xs) - 1) if len(xs) > 1 else pw / 2)
    else:
        lo, hi = xs[0], xs[-1] if xs[-1] > xs[0] else xs[0] + 1
        X = lambda x: L + pw * (x - lo) / (hi - lo)
    Y = lambda y: T + ph * (1 - y / ymax)
    o = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" width="%d" height="%d" role="img" aria-label="%s" font-family="sans-serif" font-size="12">' % (w, h, w, h, html.escape(title)),
         '<rect width="100%%" height="100%%" fill="#fff"/><title>%s</title>' % html.escape(title),
         '<text x="%d" y="22" font-size="15" font-weight="bold">%s</text>' % (L, html.escape(title))]
    for v in yt:
        o.append('<line x1="%d" x2="%d" y1="%.1f" y2="%.1f" stroke="#e3e3e3"/><text x="%d" y="%.1f" text-anchor="end">%s</text>' % (L, w - R_, Y(v), Y(v), L - 6, Y(v) + 4, ("%g" % v)))
    xt = xs if (xcat or len(xs) <= 7) else nice_ticks(xs[0], xs[-1])
    for v in xt: o.append('<line x1="%.1f" x2="%.1f" y1="%d" y2="%d" stroke="#999"/><text x="%.1f" y="%d" text-anchor="middle">%s</text>' % (X(v), X(v), T + ph, T + ph + 4, X(v), T + ph + 18, ("%g" % v)))
    o.append('<line x1="%d" x2="%d" y1="%d" y2="%d" stroke="#333"/><line x1="%d" x2="%d" y1="%d" y2="%d" stroke="#333"/>' % (L, L, T, T + ph, L, w - R_, T + ph, T + ph))
    o.append('<text x="%d" y="%d" text-anchor="middle">%s</text>' % (L + pw // 2, h - 8, html.escape(xlabel)))
    o.append('<text transform="translate(14 %d) rotate(-90)" text-anchor="middle">%s</text>' % (T + ph // 2, html.escape(ylabel)))
    for i, s in enumerate(series):
        c = COLORS[i % len(COLORS)]; sp = sorted(p for p in s["pts"] if p[1] is not None)
        if not sp: continue
        o.append('<polyline fill="none" stroke="%s" stroke-width="2" points="%s"/>' % (c, " ".join("%.1f,%.1f" % (X(x), Y(y)) for x, y in sp)))
        for x, y in sp:
            mk = '<circle cx="%.1f" cy="%.1f" r="4" fill="%s"/>' if i % 2 == 0 else '<rect x="%.1f" y="%.1f" width="8" height="8" fill="%s" transform="translate(-4 -4)"/>'
            o.append(mk % (X(x), Y(y), c))
            o.append('<text x="%.1f" y="%.1f" text-anchor="middle" font-size="10" fill="%s">%s</text>' % (X(x), Y(y) - (9 if i % 2 == 0 else -17), c, "%.3g" % y))
        o.append('<text x="%d" y="%d" fill="%s">%s %s</text>' % (L + 8 + i * 190, T + 14, c, "●" if i % 2 == 0 else "■", html.escape(s["name"])))
    o.append("</svg>")
    return "".join(o)


def make_charts(R):
    """Returns [(slug, title, svg)] for the four standard charts, skipping any without data."""
    out = []; s6, s7, s8 = R.get("s6"), R.get("s7"), R.get("s8")
    if s6:
        out.append(("tokens-vs-concurrency", "Tokens per second vs concurrency", line_chart(
            "Tokens per second vs concurrency", "concurrent streams", "tokens/s",
            [dict(name="aggregate", pts=[(x["conc"], x["agg_tok_s"]) for x in s6]),
             dict(name="per request", pts=[(x["conc"], x["per_req_tok_s"]) for x in s6])], xcat=True)))
        out.append(("ttft-vs-concurrency", "TTFT vs concurrency", line_chart(
            "Time to first token vs concurrency", "concurrent streams", "seconds",
            [dict(name="TTFT p50", pts=[(x["conc"], x["ttft"]["p50"]) for x in s6]),
             dict(name="TTFT p90", pts=[(x["conc"], x["ttft"]["p90"]) for x in s6])], xcat=True)))
    pp, src = [], None
    if s7:
        pp = [(x["prompt_tokens"], x["ttft_p50"]) for x in s7 if x.get("status") == "done" and x.get("prompt_tokens")]; src = "S7 context ladder"
    if not pp and s8:
        pp = [(x["prompt_tokens"], x["ttft_cold"]) for x in s8 if x.get("prompt_tokens") and x.get("ttft_cold") is not None]; src = "S8 cold turns"
    if pp: out.append(("ttft-vs-prompt-size", "TTFT vs prompt size", line_chart(
        "Time to first token vs prompt size (%s)" % src, "prompt tokens", "seconds", [dict(name="TTFT, no cache", pts=pp)])))
    if s8: out.append(("cache-warm-vs-cold", "Warm vs cold cache TTFT", line_chart(
        "Warm vs cold cache: time to first token", "conversation turn", "seconds",
        [dict(name="warm (prefix cached)", pts=[(x["turn"], x["ttft_warm"]) for x in s8]),
         dict(name="cold (no prefix match)", pts=[(x["turn"], x["ttft_cold"]) for x in s8])], xcat=True)))
    return [(a, b, c) for a, b, c in out if c]


# ---------------------------------------------------------------- per-run metrics, repeats, verdicts
def run_metrics(k, r):
    """Numeric metrics of one run of scenario k (s1, s2, s4, s5, s6, s7, s8, s18), used by verdict rules and compare."""
    m = {}
    if not r or (isinstance(r, dict) and r.get("status") in ("skipped", "error")): return m
    if k == "s1":
        m = dict(ready_s=r.get("pod_created_to_ready_s"), restarts=r.get("restarts"))
    elif k == "s2":
        m = dict(stream_ok_ratio=r["stream_ok"] / r["stream_n"] if r["stream_n"] else 0, nonstream_ok=1 if r["nonstream"]["http"] == 200 else 0,
                 ttft_p50_s=r["ttft"]["p50"], decode_tok_s_p50=r["decode_tok_s"]["p50"])
    elif k == "s4": m = dict(valid_ratio=r["valid"] / r["n"] if r.get("n") else None)
    elif k == "s5": m = dict(ok=1 if r.get("ok") else 0)
    elif k == "s6":
        best = max(r, key=lambda x: x["agg_tok_s"]); c1 = r[0]
        m = dict(fail_count=sum(x["fail"] for x in r), peak_tok_s=best["agg_tok_s"], scaling=best["agg_tok_s"] / c1["agg_tok_s"] if c1["agg_tok_s"] else None,
                 ttft_p50_first_level_s=c1["ttft"]["p50"])
    elif k == "s7":
        d = [x for x in r if x.get("status") == "done"]
        m = dict(fail_count=sum(x["fail"] for x in d), ttft_p50_largest_rung_s=d[-1]["ttft_p50"] if d else None)
    elif k == "s8":
        x = r[-1]
        m = dict(cache_speedup=(x["ttft_cold"] / x["ttft_warm"]) if x["ttft_warm"] and x["ttft_cold"] else None)
    elif k == "s18":
        ch = [c for c in r["checks"] if c["status"] != "skipped"]
        m = dict(pass_ratio=sum(c["status"] == "pass" for c in ch) / len(ch) if ch else None)
    return {a: b for a, b in m.items() if b is not None}


def evaluate(cfg, key_by_n, R):
    """Returns {n: dict(verdict, cell, rules=[...])} for every scenario in R['status_by_n'] with data."""
    out = {}
    for n, info in R["status_by_n"].items():
        k = key_by_n.get(n)
        if info["status"] in ("skipped",) or not k:
            out[n] = dict(verdict="SKIPPED", cell="SKIPPED", rules=[]); continue
        runs = [run_metrics(k, r) for r in R["runs"].get(k, [])]
        rules, worst, untargeted = [], 0, 0
        order = {"PASS": 0, "WARN": 1, "FAIL": 2}
        for rule in cfg.get("rules", {}).get("S%d" % n, []):
            vals = [r[rule["metric"]] for r in runs if rule["metric"] in r]
            agg = rule.get("agg", "median")
            v = None if not vals else {"min": min, "max": max}.get(agg, med)(vals) if agg != "median" else med(vals)
            lim = {x: rule.get(x) for x in ("pass_min", "warn_min", "pass_max", "warn_max")}
            if all(x is None for x in lim.values()): res = NO_TARGET; untargeted += 1
            elif v is None: res = "n/a"
            else:
                if lim["pass_min"] is not None: res = "PASS" if v >= lim["pass_min"] else ("WARN" if lim["warn_min"] is not None and v >= lim["warn_min"] else "FAIL")
                else: res = "PASS" if v <= lim["pass_max"] else ("WARN" if lim["warn_max"] is not None and v <= lim["warn_max"] else "FAIL")
                worst = max(worst, order[res])
            rules.append(dict(label=rule["label"], metric=rule["metric"], agg=agg, value=v, limits={a: b for a, b in lim.items() if b is not None},
                              result=res, provisional=bool(rule.get("provisional"))))
        if info["status"] == "error": verdict = "FAIL"
        elif untargeted == len(rules) or not rules: verdict = "NO TARGET"
        else: verdict = ["PASS", "WARN", "FAIL"][worst]
        cell = NO_TARGET if verdict == "NO TARGET" else verdict + (" (speed: %s)" % NO_TARGET if untargeted else "")
        if verdict == "NO TARGET": cell = "NO TARGET: " + NO_TARGET
        out[n] = dict(verdict=verdict, cell=cell, rules=rules)
    return out


def headline(k, r):
    """The number repeats are compared on, per scenario."""
    m = run_metrics(k, r)
    key = dict(s1="ready_s", s2="decode_tok_s_p50", s4="valid_ratio", s5="ok", s6="peak_tok_s", s7="ttft_p50_largest_rung_s", s8="cache_speedup", s18="pass_ratio").get(k)
    return key, m.get(key)


# ---------------------------------------------------------------- cost
def cost_per_m(hourly, tps):
    """contract.json formula: node_hourly_usd / (tokens_per_sec * 3600) * 1e6."""
    return hourly / (tps * 3600) * 1e6 if hourly and tps else None


# ---------------------------------------------------------------- findings
def findings(R):
    L = []; s6, s7, s8, s18 = R.get("s6"), R.get("s7"), R.get("s8"), R.get("s18")
    if s6 and len(s6) > 1:
        sat = None
        for a, b in zip(s6, s6[1:]):
            if a["agg_tok_s"] and b["agg_tok_s"] < a["agg_tok_s"] * 1.1: sat = a; break
        peak = max(s6, key=lambda x: x["agg_tok_s"])
        if sat: L.append("Throughput stops growing at about %d stream(s): %s tokens/s in total, and more streams add under 10%% (peak %s tokens/s at %d)." % (sat["conc"], num(sat["agg_tok_s"]), num(peak["agg_tok_s"]), peak["conc"]))
        else: L.append("Throughput was still growing at %d streams (%s tokens/s), so the saturation point is above the tested range." % (s6[-1]["conc"], num(s6[-1]["agg_tok_s"])))
        a, b = s6[0], s6[-1]
        if a["ttft"]["p50"] and b["ttft"]["p50"]:
            L.append("Time to first token (median) goes from %s s at %d stream(s) to %s s at %d (%.1fx): extra streams wait in the server queue." % (num(a["ttft"]["p50"], 2), a["conc"], num(b["ttft"]["p50"], 2), b["conc"], b["ttft"]["p50"] / a["ttft"]["p50"]))
    pts = []
    if s7: pts = [(x["prompt_tokens"], x["ttft_p50"]) for x in s7 if x.get("status") == "done" and x.get("prompt_tokens")]
    src = "context ladder"
    if len(pts) < 2 and s8: pts = [(x["prompt_tokens"], x["ttft_cold"]) for x in s8 if x.get("prompt_tokens") and x.get("ttft_cold")]; src = "uncached multi-turn prompts"
    if len(pts) >= 2:
        (x0, y0), (x1, y1) = pts[0], pts[-1]
        if x1 > x0: L.append("Time to first token grows with prompt size (%s): %s s at %d tokens, %s s at %d tokens, about %.0f ms per 1,000 tokens." % (src, num(y0, 2), x0, num(y1, 2), x1, (y1 - y0) / (x1 - x0) * 1e6))
    if s8:
        x = s8[-1]
        if x["ttft_warm"] and x["ttft_cold"]:
            if x["warm_max"] < x["cold_min"]: L.append("The prefix cache works: on turn %d the first token takes %s s warm vs %s s cold (medians, %.1fx faster; the ranges do not overlap)." % (x["turn"], num(x["ttft_warm"], 2), num(x["ttft_cold"], 2), x["ttft_cold"] / x["ttft_warm"]))
            else: L.append("The prefix-cache test shows no effect on turn %d: first token %s s warm vs %s s cold (medians), and the min-max ranges overlap, so the difference is not evidence." % (x["turn"], num(x["ttft_warm"], 2), num(x["ttft_cold"], 2)))
    bad = []
    for k, lab in (("s2", "chat"), ("s6", "sweep")):
        r = R.get(k)
        if k == "s2" and r and r["stream_ok"] < r["stream_n"]: bad.append("chat streams %d/%d ok" % (r["stream_ok"], r["stream_n"]))
        if k == "s6" and r and sum(x["fail"] for x in r): bad.append("%d sweep requests failed" % sum(x["fail"] for x in r))
    chk = [c for c in (s18 or {}).get("checks", [])]
    done = [c for c in chk if c["status"] != "skipped"]; sk = [c for c in chk if c["status"] == "skipped"]
    if chk:
        L.append("Accuracy spot checks: %d of %d passed%s%s." % (sum(c["status"] == "pass" for c in done), len(done), ("; skipped: " + ", ".join(c["name"] for c in sk)) if sk else "", "; failed: " + ", ".join(c["name"] for c in done if c["status"] == "fail") if any(c["status"] == "fail" for c in done) else ""))
    if bad: L.append("Problems: " + "; ".join(bad) + ".")
    elif not L: L.append("Not enough data for findings.")
    return L[:5]


# ---------------------------------------------------------------- compare
def flat_metrics(R):
    """Ordered {name: value} of the numbers worth comparing, from one results dict (new or old schema)."""
    m = {}
    def put(n, v):
        if v is not None: m[n] = v
    s1 = R.get("s1")
    if s1 and s1.get("status") == "done": put("S1 pod created to Ready (s)", s1.get("pod_created_to_ready_s"))
    s2 = R.get("s2")
    if s2:
        put("S2 TTFT p50 (s)", s2["ttft"]["p50"]); put("S2 e2e p50 (s)", s2["e2e"]["p50"]); put("S2 decode tok/s p50", s2["decode_tok_s"]["p50"])
    s4 = R.get("s4")
    if s4 and s4.get("status") == "done": put("S4 tool-call valid ratio", s4["valid"] / s4["n"])
    s6 = R.get("s6")
    for x in (s6 or []):
        c = x["conc"]; put("S6 c=%d aggregate tok/s" % c, x["agg_tok_s"]); put("S6 c=%d TTFT p50 (s)" % c, x["ttft"]["p50"]); put("S6 c=%d TTFT p90 (s)" % c, x["ttft"]["p90"])
    s7 = R.get("s7")
    for x in (s7 or []):
        if x.get("status") == "done": put("S7 ~%s tokens TTFT p50 (s)" % x["target"], x["ttft_p50"])
    s8 = R.get("s8")
    for x in (s8 or []):
        put("S8 turn %d warm TTFT (s)" % x["turn"], x["ttft_warm"]); put("S8 turn %d cold TTFT (s)" % x["turn"], x["ttft_cold"])
    for c in (R.get("s18") or {}).get("checks", []):
        if c["status"] != "skipped": put("S18 %s (1=pass)" % c["name"], 1 if c["status"] == "pass" else 0)
    return m


def higher_is_better(name): return any(w in name for w in ("tok/s", "ratio", "pass)"))


def compare_md(old, new, oname, nname):
    a, b = flat_metrics(old), flat_metrics(new)
    d = Doc(); d.h(1, "Scenario comparison")
    d.ul(["Old: `%s` (run %s)" % (oname, old.get("ts")), "New: `%s` (run %s)" % (nname, new.get("ts")),
          "Change % = (new - old) / old. Moves under 5% are marked `same`; run-to-run noise on a shared CPU node is often that large."])
    rows = []
    for n in list(a) + [x for x in b if x not in a]:
        o, w = a.get(n), b.get(n)
        if o is None or w is None: rows.append((n, num(o, 3), num(w, 3), "-", "-", "only in " + ("new" if o is None else "old"))); continue
        dl = w - o; pc = (dl / o * 100) if o else None
        verdict = "same" if pc is None or abs(pc) < 5 else ("better" if (dl > 0) == higher_is_better(n) else "worse")
        rows.append((n, num(o, 3), num(w, 3), "%+.3f" % dl, "n/a" if pc is None else "%+.1f%%" % pc, verdict))
    d.table(["Metric", "Old", "New", "Change", "Change %", "Direction"], rows)
    return d
