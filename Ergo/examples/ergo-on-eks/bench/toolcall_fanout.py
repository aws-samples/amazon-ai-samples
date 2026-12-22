#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""
High-volume tool-call test (A2A fan-out).

A synthetic orchestration agent works through a list of small items. Each item needs exactly one tool call with specific
arguments; the driver checks the call, returns a canned tool result, and gives the next item in the same conversation.
One "task" is a fan-out of --calls items (default 40). Several tasks run at the same time (--concurrency 1,8,32).

Checked on every call: HTTP 200, finish_reason tool_calls, exactly one call, the expected tool, arguments that parse as
JSON, required keys present, ids and enums correct. Measured: latency per call (p50/p90/p99), calls per second, time for
one fan-out, tokens, and the server's waiting queue if --metrics-url is given.

    python3 bench/toolcall_fanout.py --endpoint http://127.0.0.1:8000 --model ergo --label "Ergo direct" \\
        --metrics-url http://127.0.0.1:8000/metrics --node-hourly-usd 113.67

Writes reports/s9-<UTC>.json, .md and .html. Stdlib only. The pass rule in the scenario doc has two targets nobody has
set yet (calls per second, p99), so the report shows three checks: broken JSON, fan-outs finished, and right tool and values.
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import random
import statistics
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

TEAMS, PRIOS, CHANNELS = ["billing", "shipping", "technical", "accounts"], ["low", "normal", "high"], ["email", "sms"]
TOOLS = [
    {"type": "function", "function": {"name": "lookup_order", "description": "Get the status of one order.",
        "parameters": {"type": "object", "properties": {"order_id": {"type": "string"}}, "required": ["order_id"]}}},
    {"type": "function", "function": {"name": "create_refund", "description": "Refund an amount in US dollars to an order.",
        "parameters": {"type": "object", "properties": {"order_id": {"type": "string"}, "amount": {"type": "number"}, "reason": {"type": "string"}},
                       "required": ["order_id", "amount", "reason"]}}},
    {"type": "function", "function": {"name": "check_inventory", "description": "Units in stock for a SKU in one warehouse.",
        "parameters": {"type": "object", "properties": {"sku": {"type": "string"}, "warehouse": {"type": "string"}}, "required": ["sku", "warehouse"]}}},
    {"type": "function", "function": {"name": "route_ticket", "description": "Send a support ticket to a team.",
        "parameters": {"type": "object", "properties": {"ticket_id": {"type": "string"}, "team": {"type": "string", "enum": TEAMS},
                                                        "priority": {"type": "string", "enum": PRIOS}}, "required": ["ticket_id", "team", "priority"]}}},
    {"type": "function", "function": {"name": "send_notification", "description": "Send a short message to a customer.",
        "parameters": {"type": "object", "properties": {"customer_id": {"type": "string"}, "channel": {"type": "string", "enum": CHANNELS},
                                                        "message": {"type": "string"}}, "required": ["customer_id", "channel", "message"]}}},
]
SYSTEM = ("You are an operations router. You receive one work item at a time. For each item call exactly one tool with the "
          "arguments taken from the item. Do not answer in text and do not ask questions.")


def make_item(rng: random.Random):
    """(text, expected tool, expected arguments to check)."""
    k = rng.randrange(5)
    if k == 0:
        o = f"O-{rng.randrange(10000, 99999)}"
        return f"Customer C-{rng.randrange(1000, 9999)} asks where order {o} is.", "lookup_order", {"order_id": o}
    if k == 1:
        o, amt = f"O-{rng.randrange(10000, 99999)}", round(rng.uniform(5, 400), 2)
        return f"Refund ${amt:.2f} to order {o}. Reason: arrived damaged.", "create_refund", {"order_id": o, "amount": amt}
    if k == 2:
        sku, w = f"{rng.choice(['KB', 'MS', 'HD', 'CB'])}-{rng.randrange(100, 999)}", f"W{rng.randrange(1, 9)}"
        return f"How many units of SKU {sku} are in warehouse {w}?", "check_inventory", {"sku": sku, "warehouse": w}
    if k == 3:
        tid, team, pr = f"T-{rng.randrange(1000, 9999)}", rng.choice(TEAMS), rng.choice(PRIOS)
        return f"Send ticket {tid} to the {team} team with {pr} priority.", "route_ticket", {"ticket_id": tid, "team": team, "priority": pr}
    c, ch = f"C-{rng.randrange(1000, 9999)}", rng.choice(CHANNELS)
    return f"Tell customer {c} by {ch} that their order has shipped.", "send_notification", {"customer_id": c, "channel": ch}


def check(msg, finish, tool, want):
    """Return '' when the call is right, else a short reason."""
    calls = msg.get("tool_calls") or []
    if not calls:
        return "no tool call"
    if len(calls) > 1:
        return "more than one tool call"
    fn = calls[0].get("function") or {}
    if fn.get("name") != tool:
        return f"wrong tool ({fn.get('name')})"
    try:
        args = json.loads(fn.get("arguments") or "")
    except Exception:  # noqa: BLE001
        return "arguments are not JSON"
    if not isinstance(args, dict):
        return "arguments are not an object"
    spec = next(t["function"]["parameters"] for t in TOOLS if t["function"]["name"] == tool)
    for key in spec["required"]:
        if key not in args:
            return f"missing argument {key}"
    for key, val in want.items():
        got = args.get(key)
        if isinstance(val, float):
            try:
                if abs(float(got) - val) > 0.005:
                    return f"wrong {key}"
            except Exception:  # noqa: BLE001
                return f"wrong {key}"
        elif str(got).strip().lower() != str(val).lower():
            return f"wrong {key}"
    for key, p in spec["properties"].items():
        if "enum" in p and str(args.get(key)).lower() not in p["enum"]:
            return f"{key} not in the allowed values"
    return "" if finish == "tool_calls" else f"finish_reason {finish}"


def post(a, body):
    req = urllib.request.Request(a.endpoint.rstrip("/") + "/v1/chat/completions", json.dumps(body).encode(),
                                 {"Content-Type": "application/json", "Authorization": f"Bearer {a.api_key}"})
    t0 = time.time()
    try:
        # http(s) only: the scheme of --endpoint is checked in main().
        # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
        with urllib.request.urlopen(req, timeout=a.timeout) as r:  # nosec B310 - scheme checked in main()
            return json.load(r), time.time() - t0, ""
    except urllib.error.HTTPError as ex:
        return None, time.time() - t0, f"HTTP {ex.code}: {ex.read()[:200].decode('utf-8', 'replace')}"
    except Exception as ex:  # noqa: BLE001
        return None, time.time() - t0, f"{type(ex).__name__}: {ex}"


def run_task(a, seed):
    rng, msgs, calls, t0 = random.Random(seed), [{"role": "system", "content": SYSTEM}], [], time.time()
    for i in range(a.calls):
        text, tool, want = make_item(rng)
        msgs.append({"role": "user", "content": f"Item {i + 1} of {a.calls}: {text}"})
        d, secs, err = post(a, {"model": a.model, "messages": msgs, "tools": TOOLS, "tool_choice": "auto", "max_tokens": a.max_tokens, "temperature": 0})
        rec = {"s": secs, "err": err, "why": "", "in": 0, "out": 0, "cached": 0}
        if d is None:
            rec["why"] = "request failed"
            calls.append(rec)
            msgs.pop()          # leave the conversation as it was and go on with the next item
            continue
        ch, u = d["choices"][0], d.get("usage") or {}
        m = ch["message"]
        rec.update({"in": u.get("prompt_tokens") or 0, "out": u.get("completion_tokens") or 0,
                    "cached": (u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0, "why": check(m, ch.get("finish_reason"), tool, want)})
        if rec["why"]:   # keep what came back, so an invalid call can be explained afterwards
            rec["detail"] = {"item": text, "finish_reason": ch.get("finish_reason"), "content": (m.get("content") or "")[:400],
                             "tool_calls": json.dumps(m.get("tool_calls"))[:400], "reasoning_tail": (m.get("reasoning") or "")[-300:]}
        calls.append(rec)
        tc = (m.get("tool_calls") or [])[:1]
        if tc:
            msgs.append({"role": "assistant", "content": m.get("content") or "", "tool_calls": tc})
            msgs.append({"role": "tool", "tool_call_id": tc[0].get("id", "call"), "content": json.dumps({"ok": True, "tool": tool})})
        else:
            msgs.append({"role": "assistant", "content": m.get("content") or "(no tool call)"})
    return {"seed": seed, "wall_s": time.time() - t0, "calls": calls}


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))] if xs else 0.0


def waiting_sampler(url, stop, out):
    while not stop.is_set():
        try:
            # http(s) only: the scheme of --metrics-url is checked in main().
            # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
            txt = urllib.request.urlopen(url, timeout=5).read().decode()  # nosec B310 - scheme checked in main()
            w = [float(ln.rsplit(" ", 1)[1]) for ln in txt.splitlines() if ln.startswith("vllm:num_requests_waiting{")]
            r = [float(ln.rsplit(" ", 1)[1]) for ln in txt.splitlines() if ln.startswith("vllm:num_requests_running{")]
            out.append((sum(w), sum(r)))
        except Exception:  # noqa: BLE001
            pass
        stop.wait(2)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--endpoint", required=True, help="base URL without /v1")
    ap.add_argument("--model", default="ergo")
    ap.add_argument("--api-key", default="none")
    ap.add_argument("--calls", type=int, default=40, help="tool calls per task (the fan-out)")
    ap.add_argument("--concurrency", default="1,8,32", help="tasks at the same time, one level after another")
    ap.add_argument("--max-tokens", type=int, default=1024, help="per call; leaves room for a model that thinks first")
    ap.add_argument("--timeout", type=float, default=180)
    ap.add_argument("--metrics-url", default="", help="vLLM /metrics, to record the waiting queue")
    ap.add_argument("--node-hourly-usd", type=float, default=0.0)
    ap.add_argument("--label", default="")
    ap.add_argument("--out-dir", default=str(Path(__file__).resolve().parents[1] / "reports"))
    a = ap.parse_args()
    for u in (a.endpoint, a.metrics_url):
        if u and not u.startswith(("http://", "https://")):
            ap.error(f"only http:// and https:// URLs are accepted, got {u!r}")

    ts = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    levels = []
    for conc in [int(x) for x in a.concurrency.split(",") if x.strip()]:
        stop, samples = threading.Event(), []
        if a.metrics_url:
            threading.Thread(target=waiting_sampler, args=(a.metrics_url, stop, samples), daemon=True).start()
        t0 = time.time()
        with ThreadPoolExecutor(max_workers=conc) as ex:
            tasks = list(ex.map(lambda s: run_task(a, s), [conc * 1000 + i for i in range(conc)]))
        wall = time.time() - t0
        stop.set()
        calls = [c for t in tasks for c in t["calls"]]
        ok_lat = [c["s"] for c in calls if not c["err"]]
        bad = [c for c in calls if c["why"]]
        reasons = {}
        for c in bad:
            reasons[c["why"]] = reasons.get(c["why"], 0) + 1
        lv = {"concurrency": conc, "tasks": conc, "calls": len(calls), "wall_s": wall, "calls_per_s": len(calls) / wall if wall else 0,
              "valid": len(calls) - len(bad), "invalid": len(bad), "reasons": reasons, "http_errors": sum(1 for c in calls if c["err"]),
              "lat_p50": pct(ok_lat, 50), "lat_p90": pct(ok_lat, 90), "lat_p99": pct(ok_lat, 99), "lat_mean": statistics.fmean(ok_lat) if ok_lat else 0,
              "fanout_p50_s": pct([t["wall_s"] for t in tasks], 50), "fanout_max_s": max(t["wall_s"] for t in tasks),
              "tokens_in": sum(c["in"] for c in calls), "tokens_cached": sum(c["cached"] for c in calls), "tokens_out": sum(c["out"] for c in calls),
              "out_tokens_per_s": sum(c["out"] for c in calls) / wall if wall else 0,
              "waiting_max": max((s[0] for s in samples), default=None), "running_max": max((s[1] for s in samples), default=None),
              "broken_json": sum(v for k, v in reasons.items() if k.startswith("arguments are not")),
              "fanouts": len(tasks), "fanouts_finished": sum(1 for t in tasks if not any(c["err"] for c in t["calls"])),
              "first_error": next((c["err"] for c in calls if c["err"]), ""), "invalid_samples": [c["detail"] for c in calls if c.get("detail")][:20]}
        if a.node_hourly_usd and lv["valid"]:
            lv["usd_per_1000_calls"] = a.node_hourly_usd * wall / 3600 / lv["valid"] * 1000
        levels.append(lv)
        print(f"[tool calls] {conc} tasks x {a.calls} calls: {lv['valid']}/{lv['calls']} valid, {lv['calls_per_s']:.1f} calls/s, "
              f"p50 {lv['lat_p50']:.2f}s p99 {lv['lat_p99']:.2f}s, fan-out p50 {lv['fanout_p50_s']:.0f}s, waiting max {lv['waiting_max']}", flush=True)

    total, invalid = sum(lv["calls"] for lv in levels), sum(lv["invalid"] for lv in levels)
    verdict = "PASS" if invalid == 0 else "FAIL"   # kept in the JSON for older readers; the pages show per-check results
    broken = sum(lv["broken_json"] for lv in levels)
    fan_n, fan_ok = sum(lv["fanouts"] for lv in levels), sum(lv["fanouts_finished"] for lv in levels)
    missed = {}
    for lv in levels:
        for k, v in lv["reasons"].items():
            missed[k] = missed.get(k, 0) + v
    checks = [("Broken JSON", str(broken), "PASS" if broken == 0 else "FAIL"),
              ("Fan-outs finished", "all (%d of %d)" % (fan_ok, fan_n) if fan_ok == fan_n else "%d of %d" % (fan_ok, fan_n), "PASS" if fan_ok == fan_n else "FAIL"),
              ("Right tool and values", f"{total - invalid:,} of {total:,}" + (f" ({invalid} missed: " + ", ".join(f"{v} {k}" for k, v in missed.items()) + ")" if invalid else ""),
               "PASS" if invalid == 0 else "FAIL")]
    summary = (f"{total - invalid:,} of {total:,} calls valid ({100 * (total - invalid) / total:.1f}%), {broken} broken JSON, "
               + ("every fan-out finished" if fan_ok == fan_n else f"{fan_n - fan_ok} of {fan_n} fan-outs did not finish")
               + ", at " + ", ".join(str(lv["concurrency"]) for lv in levels) + " parallel tasks.")
    cached = any(lv["tokens_cached"] for lv in levels)
    R = {"scenario": "S9", "checks": [{"check": c, "result": r, "status": v} for c, r, v in checks], "ts": ts, "label": a.label, "config": {k: v for k, v in vars(a).items() if k != "api_key"}, "levels": levels,
         "total_calls": total, "invalid_calls": invalid, "verdict": verdict,
         "verdict_note": "covers 'zero malformed tool calls' and 'every fan-out finished'; no targets are set yet for calls per second and p99"}
    out = Path(a.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"s9-{ts}.json").write_text(json.dumps(R, indent=1))

    head = ["Tasks at once", "Calls", "Valid", "Calls/s", "Latency p50 / p90 / p99 (s)", f"One fan-out of {a.calls}: median / slowest (s)",
            "Output tokens/s", "Input tokens (cached)" if cached else "Input tokens", "Waiting queue, max"] + (["$ per 1,000 calls"] if a.node_hourly_usd else [])
    rows = [[lv["concurrency"], lv["calls"], f"{lv['valid']} of {lv['calls']}", f"{lv['calls_per_s']:.1f}",
             f"{lv['lat_p50']:.2f} / {lv['lat_p90']:.2f} / {lv['lat_p99']:.2f}", f"{lv['fanout_p50_s']:.0f} / {lv['fanout_max_s']:.0f}",
             f"{lv['out_tokens_per_s']:.0f}", f"{lv['tokens_in']:,}" + (f" ({lv['tokens_cached']:,})" if cached else ""),
             "not sampled" if lv["waiting_max"] is None else f"{lv['waiting_max']:.0f}"] + ([f"{lv.get('usd_per_1000_calls', 0):.2f}"] if a.node_hourly_usd else [])
            for lv in levels]
    md = ["# High-volume tool calls (A2A fan-out)", "", f"> {a.label}" if a.label else "", "", summary, "",
          "| Check | Result | |", "|---|---|---|"] + [f"| {c} | {r} | {v} |" for c, r, v in checks] + ["",
          f"Each task is one conversation of {a.calls} items; each item needs exactly one tool call out of {len(TOOLS)} tools, checked for tool, JSON, "
          + "required arguments, ids and allowed values. " + "No targets are set yet for calls per second and p99.", "",
          "| " + " | ".join(head) + " |", "|" + "---|" * len(head)] + ["| " + " | ".join(str(c) for c in r) + " |" for r in rows] + [
          "", f"Model `{a.model}`, max_tokens {a.max_tokens} per call, temperature 0."]
    (out / f"s9-{ts}.md").write_text("\n".join(md) + "\n")

    e = html.escape
    mx = max(lv["calls_per_s"] for lv in levels) or 1
    bars = "".join(f"<tr><td>{lv['concurrency']} tasks</td><td class='bc'><div class='bar' style='width:{70 * lv['calls_per_s'] / mx:.1f}%'></div> {lv['calls_per_s']:.1f} calls/s</td>"
                   + f"<td class='bc'><div class='bar b2' style='width:{70 * lv['lat_p50'] / (max(x['lat_p99'] for x in levels) or 1):.1f}%'></div><div class='bar b3' style='width:{70 * (lv['lat_p99'] - lv['lat_p50']) / (max(x['lat_p99'] for x in levels) or 1):.1f}%'></div> p50 {lv['lat_p50']:.2f} s · p99 {lv['lat_p99']:.2f} s</td></tr>" for lv in levels)
    checks_html = "".join(f"<tr><td>{e(c)}</td><td>{e(r)}</td><td class='{v}'>{v}</td></tr>" for c, r, v in checks)
    page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>High-volume tool calls: {total:,} calls at {e(", ".join(str(lv["concurrency"]) for lv in levels))} parallel tasks</title><style>
body{{font:14px/1.5 -apple-system,Segoe UI,Helvetica,Arial,sans-serif;margin:24px auto;max-width:1100px;padding:0 16px;color:#1f2937;background:#f8fafc}}
h1{{font-size:22px;margin:0 0 4px}} .m{{color:#6b7280;font-size:12.5px}} .card{{background:#fff;border:1px solid #e5e7eb;border-radius:12px;padding:14px 18px;margin:14px 0}}
table{{border-collapse:collapse;width:100%}} th,td{{text-align:left;padding:5px 8px;border-bottom:1px solid #f1f5f9;font-size:13px}} th{{color:#6b7280;font-size:12px}}
td.PASS{{background:#dcfce7;color:#166534;font-weight:700}} td.FAIL{{background:#fee2e2;color:#991b1b;font-weight:700}}
.bc{{white-space:nowrap}} .bar{{display:inline-block;height:12px;border-radius:3px;background:#22c55e;vertical-align:middle}} .bar.b2{{background:#60a5fa;border-radius:3px 0 0 3px}} .bar.b3{{background:#1d4ed8;border-radius:0 3px 3px 0}}
</style></head><body><h1>High-volume tool calls (A2A fan-out)</h1>
<div class="m">{e(a.label)} · model {e(a.model)}</div>
<div class="card"><b>{e(summary)}</b><br>
<table style="width:auto;margin-top:8px"><tr><th>Check</th><th>Result</th><th></th></tr>{checks_html}</table>
<span class="m">Each task is one conversation of {a.calls} items. Each item needs exactly one tool call out of {len(TOOLS)} tools; the driver checks the tool, the JSON,
the required arguments, ids and allowed values, returns a canned result and gives the next item. No targets are set yet for calls per second and p99.</span></div>
<div class="card"><table><tr><th>Load</th><th>Throughput</th><th>Latency per call (light: median, dark: up to p99)</th></tr>{bars}</table></div>
<div class="card"><table><tr>{''.join(f'<th>{e(h)}</th>' for h in head)}</tr>{''.join('<tr>' + ''.join(f'<td>{e(str(c))}</td>' for c in r) + '</tr>' for r in rows)}</table></div>
</body></html>"""
    (out / f"s9-{ts}.html").write_text(page)
    print(f"tool calls: {total - invalid}/{total} valid; broken JSON {broken}; fan-outs finished {fan_ok}/{fan_n}. Reports: {out}/s9-{ts}.md, .html, .json")
    return 0 if verdict == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
