#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Quick scenario runner for an OpenAI-compatible endpoint (stdlib only).

Runs the scenarios of the scenario list (1, 2, 4, 5, 6, 7, 8, 18), reports only those that ran, and writes a markdown
report plus a JSON file with the raw numbers.
Every scenario has a cost tier (cheap / moderate / expensive, judged on real Ergo). Expensive ones run only if
you opt in with --include-expensive or name them in --run. See --list.
Normally started through scripts/run-scenarios.sh, which sets up the port-forward.
Every knob is a flag with an env-var default, so the same runner can point at real Ergo later.
"""
import argparse, getpass, http.client, json, os, platform, re, shutil, socket, statistics as st, subprocess, sys, threading, time, uuid  # nosec B404
from datetime import datetime, timezone
from urllib.parse import urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import reportlib as rl

TOKENS_PER_WORD = 1.08  # rough; the report uses the server's own prompt_tokens count
FILLER = "The quick brown fox jumps over the lazy dog while the river runs past old stone bridges. "
PROMPTS = ["Explain in two sentences why someone might self-host an open-weight model.",
           "List three uses of a hash map.", "What is the capital of France? Answer briefly.",
           "Write a one-line Python function that reverses a string.", "Give two tips for writing clear commit messages.",
           "Describe what a load balancer does in one sentence.", "Name three differences between TCP and UDP.",
           "Why is the sky blue? Keep it short."]
TOOL = {"type": "function", "function": {"name": "get_weather", "description": "Get the weather for a city",
        "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}}}
TOOL_PROMPTS = ["What's the weather in Paris?", "Tell me the weather in Tokyo.", "How is the weather in Lima today?",
                "Is it raining in Oslo? Check the weather.", "Weather in Cairo please."]
# Cost tiers judge a run on real Ergo on one 8-GPU node bought as a Capacity Block (paid upfront, price changes daily),
# with 626 GB of weights and an 1800 s ready timeout.
# Scenarios without a measured cost say "not measured".
UNK = "not measured"
SCENARIOS = [
    dict(n=1, name="Pod boot / cold start", tier="moderate",
         why="Pulls 626 GB of weights; the engine ready timeout is up to 1800 s.", cost="up to 0.5 h of block time per cold start (1800 s ready timeout)"),
    dict(n=2, name="Chat + streaming", tier="cheap",
         why="A few short requests.", cost="minutes of block time (first 30 to 60 min of a block)"),
    dict(n=4, name="Single tool call", tier="cheap",
         why="A small fixed set of prompts.", cost="minutes of block time (first 30 to 60 min of a block)"),
    dict(n=5, name="Streaming tool call", tier="cheap",
         why="A few streaming requests.", cost="minutes of block time (first 30 to 60 min of a block)"),
    dict(n=6, name="Concurrency sweep", tier="moderate",
         why="Sweeps 1 to 32+ concurrent streams, each level with a fixed prompt set.", cost="run length " + UNK),
    dict(n=7, name="Context ladder", tier="expensive",
         why="Rungs from 1,000 up to 115,000 tokens (set with --ctx-tokens). Prefill is compute-heavy, so a long run can be wasted.",
         cost="long prefill per rung, hours " + UNK),
    dict(n=8, name="Prefix cache / multi-turn", tier="cheap",
         why="A few multi-turn chats.", cost="run length " + UNK + "; expected minutes"),
    dict(n=18, name="Accuracy spot checks", tier="cheap",
         why="About 15 short requests (tool-call validity, JSON validity, one needle prompt, reasoning-leak).", cost="minutes of block time (first 30 to 60 min of a block)"),
]
BY_N = {x["n"]: x for x in SCENARIOS}
TIER_ORDER = ("cheap", "moderate", "expensive")
SKIP_EXP = "skipped (expensive, opt-in)"


def parse_run(v):
    """'S7,8' -> [7, 8]; exits on an unknown id."""
    out = []
    for t in (v or "").split(","):
        t = t.strip().lstrip("sS")
        if not t: continue
        if not t.isdigit() or int(t) not in BY_N: sys.exit("Unknown scenario id %r. Use --list." % t)
        out.append(int(t))
    return out


def plan(a):
    """Returns (selected, why_not). selected = scenario numbers to run; why_not[n] = report status for the rest."""
    explicit = parse_run(a.run)
    cand = explicit or [x["n"] for x in SCENARIOS]
    selected, why_not = [], {}
    for x in SCENARIOS:
        n = x["n"]
        if n not in cand: why_not[n] = "not selected (--run)"
        elif x["tier"] == "expensive" and not (a.include_expensive or n in explicit): why_not[n] = SKIP_EXP
        else: selected.append(n)
    return selected, why_not


def list_scenarios():
    print("%-3s %-10s %-42s %s" % ("#", "Tier", "Scenario", "Cost driver"))
    for x in SCENARIOS:
        print("%-3d %-10s %-42s %s" % (x["n"], x["tier"], x["name"], x["cost"]))
    print("\nExpensive scenarios run only if you pass --include-expensive or name them in --run (e.g. --run S7).")


def confirm_expensive(a, nums):
    """Expensive scenarios against a real (non stand-in) target need --yes or an interactive yes."""
    if a.stand_in or a.yes: return
    print("About to run EXPENSIVE scenarios against a non stand-in target (%s):" % a.endpoint)
    for n in nums: print("  S%d %s: %s" % (n, BY_N[n]["name"], BY_N[n]["cost"]))
    if not sys.stdin.isatty(): sys.exit("Not a terminal and no --yes. Refusing to run expensive scenarios.")
    if input("Type 'yes' to continue: ").strip().lower() != "yes": sys.exit("Cancelled. Nothing was run.")


def env(name, default): return os.environ.get(name, default)


def pct(v, p):
    if not v: return None
    v = sorted(v); k = (len(v) - 1) * p / 100; f = int(k); c = min(f + 1, len(v) - 1)
    return v[f] + (v[c] - v[f]) * (k - f)


def summ(v): return {"n": len(v), "p50": pct(v, 50), "p90": pct(v, 90), "p95": pct(v, 95), "p99": pct(v, 99), "mean": st.mean(v) if v else None}


class Client:
    def __init__(self, base, model, api_key=""):
        u = urlparse(base); self.host, self.port, self.model = u.hostname, u.port or 80, model
        self.tls = u.scheme == "https"; self.prefix = u.path.rstrip("/")
        self.headers = {"Content-Type": "application/json"}
        if api_key: self.headers["Authorization"] = "Bearer " + api_key

    def conn(self, timeout=600):
        cls = http.client.HTTPSConnection if self.tls else http.client.HTTPConnection
        return cls(self.host, self.port, timeout=timeout)

    def get(self, path):
        c = self.conn(30)
        try:
            c.request("GET", self.prefix + path, headers=self.headers); r = c.getresponse(); d = r.read()
            return r.status, d
        except Exception as e:
            return 0, repr(e).encode()
        finally: c.close()

    def post(self, body):
        c = self.conn(); t0 = time.perf_counter()
        try:
            c.request("POST", self.prefix + "/v1/chat/completions", json.dumps(dict(model=self.model, **body)), self.headers)
            r = c.getresponse(); d = r.read()
            try: j = json.loads(d)
            except Exception: j = {"raw": d[:300].decode("utf8", "replace")}
            return r.status, j, time.perf_counter() - t0
        except Exception as e:
            return 0, {"error": repr(e)}, time.perf_counter() - t0
        finally: c.close()

    def stream(self, messages, max_tokens=48, **extra):
        """TTFT is the time to the first non-empty content delta, not the first response byte."""
        body = dict(model=self.model, messages=messages, max_tokens=max_tokens, temperature=0, stream=True,
                    stream_options={"include_usage": True}, **extra)
        out = dict(ok=False, status=None, ttft=None, ttft_any=None, e2e=None, gaps=[], n_chunks=0, usage=None, timings=None, err=None, tool_name=None, tool_args="")
        c = self.conn(); t0 = time.perf_counter()
        try:
            c.request("POST", self.prefix + "/v1/chat/completions", json.dumps(body), self.headers)
            r = c.getresponse(); out["status"] = r.status
            if r.status != 200:
                out["err"] = r.read()[:300].decode("utf8", "replace"); return out
            last, done = None, False
            while True:
                line = r.fp.readline()
                if not line: break
                line = line.strip()
                if not line.startswith(b"data:"): continue
                p = line[5:].strip()
                if p == b"[DONE]": done = True; break
                j = json.loads(p); now = time.perf_counter()
                if j.get("usage"): out["usage"] = j["usage"]
                if j.get("timings"): out["timings"] = j["timings"]
                ch = j.get("choices") or []
                dl = (ch[0].get("delta") or {}) if ch else {}
                if out["ttft_any"] is None and (dl.get("content") or dl.get("reasoning_content") or dl.get("reasoning")): out["ttft_any"] = now - t0  # thinking counts (S8)
                for tc in ((ch[0].get("delta") or {}).get("tool_calls") or []) if ch else []:
                    f = tc.get("function") or {}
                    out["tool_name"] = out["tool_name"] or f.get("name"); out["tool_args"] += f.get("arguments") or ""
                if ch and (ch[0].get("delta") or {}).get("content"):
                    out["n_chunks"] += 1
                    if out["ttft"] is None: out["ttft"] = now - t0
                    elif last is not None: out["gaps"].append(now - last)
                    last = now
            out["ok"] = done and (out["ttft"] is not None or bool(out["tool_name"]))
        except Exception as e:
            out["err"] = repr(e)
        finally:
            out["e2e"] = time.perf_counter() - t0; c.close()
        return out


def decode_rate(r):
    """Per-request decode tokens/s: chunks after the first over the time after the first chunk."""
    if r["ok"] and r["n_chunks"] > 1 and r["e2e"] > r["ttft"]: return (r["n_chunks"] - 1) / (r["e2e"] - r["ttft"])


_SAFE_ARG = re.compile(r"[A-Za-z0-9_.:/=,@%+\-]+")  # k8s names, labels, selectors, paths, flags


# Fixed table of allowed external programs. Each head is a string literal; only validated values follow it.
# Each runner starts one fixed program with an argument list (no shell). sh() below rejects any program that is not in
# this table and checks kubectl arguments
# against _SAFE_ARG. The git calls in this file pass only literal arguments.
def _run_kubectl(args, t):
    return subprocess.run(["kubectl", *args], capture_output=True, text=True, timeout=t)  # nosec B603 B607


def _run_git(args, t):
    return subprocess.run(["git", *args], capture_output=True, text=True, timeout=t)  # nosec B603 B607


_RUNNERS = {"kubectl": _run_kubectl, "git": _run_git}


def sh(cmd, timeout=60):
    """Run an argv list (never a shell). Only kubectl and git; kubectl args are checked against an allowlist."""
    if not isinstance(cmd, (list, tuple)) or not cmd or not all(isinstance(x, str) and "\0" not in x for x in cmd):
        return 1, "", "invalid command"
    run = _RUNNERS.get(cmd[0])
    if run is None:
        return 1, "", "program not allowed"
    args = tuple(cmd[1:])
    if cmd[0] == "kubectl" and not all(_SAFE_ARG.fullmatch(x) for x in args):
        return 1, "", "unsafe kubectl argument rejected"
    try:
        p = run(args, timeout)
        return p.returncode, p.stdout, p.stderr
    except Exception as e:
        return 1, "", repr(e)


# ---------------------------------------------------------------- scenarios
def s1_boot(a):
    if not a.namespace or not shutil.which("kubectl"):
        return dict(status="skipped", note="No --namespace or no kubectl, so pod events are unavailable.")
    rc, out, err = sh(["kubectl", "-n", a.namespace, "get", "pod", "-l", a.pod_selector, "-o", "json"])
    if rc: return dict(status="error", note=err.strip()[:300])
    items = json.loads(out)["items"]
    if not items: return dict(status="error", note="No pod matches the selector " + a.pod_selector)
    p = items[0]; name = p["metadata"]["name"]
    ts = lambda s: datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None
    cond = {c["type"]: ts(c["lastTransitionTime"]) for c in p["status"]["conditions"]}
    res = dict(status="done", pod=name, restarts=sum(c["restartCount"] for c in p["status"]["containerStatuses"]))
    sched = ts(p["metadata"]["creationTimestamp"]); res["scheduled_at"] = sched.isoformat()
    init = (p["status"].get("initContainerStatuses") or [{}])[0].get("state", {}).get("terminated")
    if init: res["init_container_s"] = (ts(init["finishedAt"]) - ts(init["startedAt"])).total_seconds()
    cs = p["status"]["containerStatuses"][0]
    started = (cs.get("state", {}).get("running") or {}).get("startedAt")
    if started and cond.get("Ready"):
        res["server_start_to_ready_s"] = (cond["Ready"] - ts(started)).total_seconds()
    if cond.get("Ready"): res["pod_created_to_ready_s"] = (cond["Ready"] - sched).total_seconds()
    rc, logs, _ = sh(["kubectl", "-n", a.namespace, "logs", name, "-c", a.server_container, "--timestamps"], 60)
    for line in logs.splitlines():
        if "n_slots =" in line: res["n_slots"] = int(line.split("n_slots =")[1].split()[0])
        if "n_ctx         =" in line and "n_ctx_per_seq" not in line: res["n_ctx"] = int(line.split("=")[1].split()[0])
    rc, ev, _ = sh(["kubectl", "-n", a.namespace, "get", "events", "--field-selector", "involvedObject.name=" + name,
                    "--sort-by=.lastTimestamp", "-o", "custom-columns=REASON:.reason,MSG:.message", "--no-headers"])
    res["events"] = [l for l in ev.splitlines() if l.strip()][:12]
    res["oom_or_restart_free"] = res["restarts"] == 0
    st_, d = a_client(a).get(a.health_path); res["health_status"] = st_
    st_, d = a_client(a).get("/v1/models"); res["models_status"] = st_
    return res


def s2_chat(c, a):
    runs = [c.stream([{"role": "user", "content": PROMPTS[i % len(PROMPTS)]}], a.max_tokens) for i in range(a.chat_runs)]
    ok = [r for r in runs if r["ok"]]
    s, j, dt = c.post(dict(messages=[{"role": "user", "content": PROMPTS[0]}], max_tokens=a.max_tokens, temperature=0))
    msg = ((j.get("choices") or [{}])[0].get("message") or {})
    return dict(status="done", nonstream=dict(http=s, e2e=dt, usage=j.get("usage"), has_content=bool(msg.get("content"))),
                stream_ok=len(ok), stream_n=len(runs), ttft=summ([r["ttft"] for r in ok]), e2e=summ([r["e2e"] for r in ok]),
                itl=summ([g for r in ok for g in r["gaps"]]), decode_tok_s=summ([x for x in map(decode_rate, ok) if x]),
                errors=[r["err"] for r in runs if r["err"]][:3])


def tool_args_ok(name, args):
    """Strict check: right tool, arguments parse as JSON, `city` is a non-empty string, no unknown keys."""
    try:
        v = json.loads(args)
        return name == "get_weather" and isinstance(v, dict) and set(v) == {"city"} and isinstance(v["city"], str) and bool(v["city"].strip())
    except Exception: return False


def lim(a, n):
    """Token limit for a fixed-size check. The built-in limits (16 to 200) fit a model that answers at once.
    A model that thinks first (Ergo) spends them on reasoning and is cut off before the answer or tool call,
    so --check-max-tokens raises every such limit to at least that value. The pass rules do not change."""
    return max(n, getattr(a, "check_max_tokens", 0) or 0)


def s45_tools(c, a):
    s, j, _ = c.post(dict(messages=[{"role": "user", "content": TOOL_PROMPTS[0]}], tools=[TOOL], max_tokens=lim(a, 64), temperature=0))
    if s != 200:
        raw = "HTTP %s: %s" % (s, json.dumps(j.get("error", j))[:300])
        sk = dict(status="skipped", note=rl.plain(raw), raw=raw)
        return sk, dict(sk)
    valid = 0
    for p in TOOL_PROMPTS:
        s, j, _ = c.post(dict(messages=[{"role": "user", "content": p}], tools=[TOOL], max_tokens=lim(a, 64), temperature=0))
        calls = ((j.get("choices") or [{}])[0].get("message") or {}).get("tool_calls") or []
        valid += bool(calls) and tool_args_ok(calls[0]["function"].get("name"), calls[0]["function"].get("arguments", ""))
    s4 = dict(status="done", valid=valid, n=len(TOOL_PROMPTS))
    r = c.stream([{"role": "user", "content": TOOL_PROMPTS[0]}], lim(a, 64), tools=[TOOL])
    if r["status"] == 500 and "with stream" in (r["err"] or ""):
        raw = "HTTP 500: " + r["err"]
        return s4, dict(status="skipped", note=rl.plain(raw), raw=raw)
    good = r["ok"] and tool_args_ok(r["tool_name"], r["tool_args"])
    s5 = dict(status="done", ok=bool(good), note="Streamed tool call: %s. Parallel calls are not checked." % ("name and arguments reassembled and valid" if good else "not valid or not finished"),
              raw=None if good else "HTTP %s err=%s name=%s args=%s" % (r["status"], r["err"], r["tool_name"], r["tool_args"][:200]))
    return s4, s5


def s6_sweep(c, a, sampler):
    out = []
    for conc in a.concurrency:
        nreq = max(a.min_requests, a.requests_per_stream * conc); res = []; lk = threading.Lock(); idx = [0]
        def w():
            while True:
                with lk:
                    i = idx[0]; idx[0] += 1
                if i >= nreq: return
                r = c.stream([{"role": "user", "content": "[%s] %s" % (uuid.uuid4().hex[:6], PROMPTS[i % len(PROMPTS)])}], a.sweep_max_tokens)
                with lk: res.append(r)
        sampler.mark("conc%d" % conc)
        t0 = time.perf_counter(); th = [threading.Thread(target=w) for _ in range(conc)]
        [t.start() for t in th]; [t.join() for t in th]; wall = time.perf_counter() - t0
        sampler.mark(None)
        ok = [r for r in res if r["ok"]]
        toks = sum((r["usage"] or {}).get("completion_tokens", r["n_chunks"]) for r in ok)
        out.append(dict(conc=conc, requests=nreq, ok=len(ok), fail=nreq - len(ok), wall=wall, agg_tok_s=toks / wall if wall else 0,
                        req_s=len(ok) / wall if wall else 0, ttft=summ([r["ttft"] for r in ok]), e2e=summ([r["e2e"] for r in ok]),
                        itl=summ([g for r in ok for g in r["gaps"]]),
                        per_req_tok_s=(st.mean(x) if (x := [v for v in map(decode_rate, ok) if v]) else None),
                        errors=[r["err"] for r in res if r["err"]][:2], cpu_mem=sampler.summary("conc%d" % conc), server=sampler.msummary("conc%d" % conc)))
    return out


def s7_ladder(c, a, n_ctx):
    out = []
    for tok in a.ctx_tokens:
        if n_ctx and tok > n_ctx:
            out.append(dict(target=tok, status="skipped", note="Above the server context size (%d)." % n_ctx)); continue
        words = max(1, int(tok / TOKENS_PER_WORD))
        body = " ".join((FILLER * (words // 17 + 1)).split(" ")[:words]) + "\nSummarize in one sentence."
        rs = [c.stream([{"role": "user", "content": uuid.uuid4().hex + " " + body}], a.ladder_max_tokens) for _ in range(a.ladder_reps)]
        ok = [r for r in rs if r["ok"]]
        out.append(dict(target=tok, status="done", prompt_tokens=(ok[0]["usage"] or {}).get("prompt_tokens") if ok else None,
                        ok=len(ok), fail=len(rs) - len(ok), ttft_p50=pct([r["ttft"] for r in ok], 50),
                        ttft_all=[round(r["ttft"], 3) for r in ok], err=(rs[0]["err"] if not ok else None)))
    if n_ctx:  # one deliberate overflow to record how the server rejects it
        words = int(n_ctx * 1.2 / TOKENS_PER_WORD)
        r = c.stream([{"role": "user", "content": " ".join((FILLER * (words // 17 + 1)).split(" ")[:words])}], 8)
        out.append(dict(target=int(n_ctx * 1.2), status="overflow-probe", http=r["status"], ok=r["ok"], err=(r["err"] or "")[:160]))
    return out


def filler_text(tok):
    """Filler text of about `tok` tokens, sized with the same words-per-token estimate as S7."""
    words = max(1, int(tok / TOKENS_PER_WORD))
    return " ".join((FILLER * (words // 17 + 1)).split(" ")[:words])


def med(v): return st.median(v) if v else None


def s8_prefix(c, a, tally, n_ctx=None):
    """Long shared prefix, `a.prefix_reps` independent conversations. Per turn: warm = history already cached, cold = same history behind a new first line.
    Rows hold medians in ttft_warm / ttft_cold (what the charts read) and the min and max over the repeats."""
    ptok, capped = a.prefix_tokens, False
    if n_ctx:  # turns add about 100 tokens each; leave room for them and the reply
        room = n_ctx - a.turns * 150 - a.sweep_max_tokens - 100
        if ptok > room: ptok, capped = max(room, 100), True
    prefix = filler_text(ptok)
    first = lambda r: r["ttft_any"] if r["ttft_any"] is not None else r["ttft"]  # first token of any kind: Ergo thinks before it answers
    per = {t: dict(warm=[], cold=[], pt=None, cn=[], pn=[]) for t in range(1, a.turns + 1)}
    for _ in range(a.prefix_reps):
        sysm = {"role": "system", "content": uuid.uuid4().hex + " You are a helpful assistant. " + prefix}
        pr = c.stream([sysm, {"role": "user", "content": "Reply with OK."}], a.sweep_max_tokens, cache_prompt=True)  # primes the shared prefix, not recorded
        tally["sent"] += (pr["usage"] or {}).get("prompt_tokens") or 0
        hist = [sysm]; warm = []
        for t in range(1, a.turns + 1):  # warm turns first, so the server's prefix cache keeps this conversation
            hist.append({"role": "user", "content": "Turn %d: %s" % (t, PROMPTS[t % len(PROMPTS)])})
            r = c.stream(hist, a.sweep_max_tokens, cache_prompt=True)
            tally["sent"] += (r["usage"] or {}).get("prompt_tokens") or 0
            warm.append((list(hist), r))
            hist.append({"role": "assistant", "content": "Okay. " + FILLER * 3})
        for t, (h, r) in enumerate(warm, 1):  # cold: same length, different first line, so no prefix matches
            cold = c.stream([{"role": "system", "content": uuid.uuid4().hex + sysm["content"][32:]}] + h[1:], a.sweep_max_tokens, cache_prompt=True)
            tally["sent"] += (cold["usage"] or {}).get("prompt_tokens") or 0
            d, tm = per[t], r["timings"] or {}
            if r["ok"] and first(r) is not None: d["warm"].append(first(r))
            if cold["ok"] and first(cold) is not None: d["cold"].append(first(cold))
            d["pt"] = d["pt"] or (r["usage"] or {}).get("prompt_tokens")
            for k, v in (("cn", tm.get("cache_n")), ("pn", tm.get("prompt_n"))):
                if v is not None: d[k].append(v)
    mm = lambda v: (min(v), max(v)) if v else (None, None)
    return [dict(turn=t, prompt_tokens=d["pt"], ttft_warm=med(d["warm"]), ttft_cold=med(d["cold"]), warm_all=d["warm"], cold_all=d["cold"],
                 warm_min=mm(d["warm"])[0], warm_max=mm(d["warm"])[1], cold_min=mm(d["cold"])[0], cold_max=mm(d["cold"])[1],
                 cache_n=med(d["cn"]), prompt_n=med(d["pn"]), prefix_tokens=ptok, prefix_capped=capped, reps=a.prefix_reps) for t, d in per.items()]


def parse_prom(text):
    """Prometheus text -> {metric: value}; labels are dropped, labelled `_total` counters are summed."""
    out = {}
    for ln in text.splitlines():
        if ln and not ln.startswith("#"):
            p = ln.split()
            try:
                k_ = p[0].split("{")[0]; out[k_] = out.get(k_, 0) + float(p[-1]) if k_.endswith("_total") else float(p[-1])  # vLLM labels counters per engine/model; sum them
            except (ValueError, IndexError): pass
    return out


def server_kind(m, props_ok=False):
    """'vllm' or 'llamacpp' from the /metrics name prefixes (or a /props reply, which only llama-server has); None if unknown."""
    ks = list(m or {})
    if any(k.startswith("vllm:") for k in ks): return "vllm"
    if any(k.startswith("llamacpp:") for k in ks) or props_ok: return "llamacpp"
    return None


def scrape(c):
    s, d = c.get("/metrics")
    return parse_prom(d.decode("utf8", "replace")) if s == 200 else None


class TopSampler(threading.Thread):
    """Every second reads /metrics (queue depth, busy slots, KV cache); every few seconds `kubectl top pod`. Both tagged with the current phase."""
    def __init__(self, a):
        super().__init__(daemon=True); self.a = a; self.tag = None; self.rows = {}; self.mrows = {}; self.stop = False; self.kind = None; self._wake = threading.Event()
        self.on = bool(a.namespace and shutil.which("kubectl")); self.client = a_client(a)
    def mark(self, t): self.tag = t
    def run(self):
        last_top = 0
        while not self.stop:
            tag = self.tag
            if tag:
                m = scrape(self.client)
                if m: self.mrows.setdefault(tag, []).append(m)
                if self.on and time.time() - last_top >= self.a.top_interval:
                    last_top = time.time()
                    rc, out, _ = sh(["kubectl", "-n", self.a.namespace, "top", "pod", "-l", self.a.pod_selector, "--no-headers"], 20)
                    f = out.split()
                    if rc == 0 and len(f) >= 3:
                        try: self.rows.setdefault(tag, []).append((int(f[1].rstrip("m")), int(f[2].rstrip("Mi"))))
                        except ValueError: pass
            self._wake.wait(1)  # interruptible 1 s sampling tick, ends at once on stop
    def summary(self, tag):
        v = self.rows.get(tag)
        return dict(samples=len(v), cpu_m_max=max(x[0] for x in v), mem_mi_max=max(x[1] for x in v)) if v else None
    def msummary(self, tag):
        v = self.mrows.get(tag)
        if not v: return None
        mx = lambda k: max(x.get(k, 0) for x in v) if any(k in x for x in v) else None  # None = the server never sent it
        if self.kind == "vllm": return dict(samples=len(v), processing_max=mx("vllm:num_requests_running"), deferred_max=mx("vllm:num_requests_waiting"), kv_ratio_max=mx("vllm:kv_cache_usage_perc"))
        return dict(samples=len(v), processing_max=mx("llamacpp:requests_processing"), deferred_max=mx("llamacpp:requests_deferred"), kv_ratio_max=mx("llamacpp:kv_cache_usage_ratio"))


# ---- S18 accuracy spot checks (small and fast)
PERSON = {"type": "object", "properties": {"name": {"type": "string"}, "age": {"type": "integer"}}, "required": ["name", "age"], "additionalProperties": False}
THINK_TAGS = ("<think>", "</think>", "<reasoning>", "[THINK]", "<|thinking|>")


def schema_ok(v, sch):
    """Tiny JSON-schema subset: object, properties, required, additionalProperties, string, integer."""
    if sch["type"] == "string": return isinstance(v, str)
    if sch["type"] == "integer": return isinstance(v, int) and not isinstance(v, bool)
    if not isinstance(v, dict) or any(k not in v for k in sch.get("required", [])): return False
    if sch.get("additionalProperties") is False and set(v) - set(sch["properties"]): return False
    return all(schema_ok(v[k], p) for k, p in sch["properties"].items() if k in v)


def chk(name, status, detail, raw=None): return dict(name=name, status=status, detail=detail, raw=raw)


def s18_accuracy(c, a, n_ctx):
    out = []; msg = lambda j: ((j.get("choices") or [{}])[0].get("message") or {})
    # A1 tool-call validity (needs --jinja)
    s, j, _ = c.post(dict(messages=[{"role": "user", "content": TOOL_PROMPTS[0]}], tools=[TOOL], max_tokens=lim(a, 64), temperature=0))
    if s != 200:
        raw = "HTTP %s: %s" % (s, json.dumps(j.get("error", j))[:300]); out.append(chk("tool-call validity", "skipped", rl.plain(raw), raw))
    else:
        v = 0
        for p in TOOL_PROMPTS:
            s, j, _ = c.post(dict(messages=[{"role": "user", "content": p}], tools=[TOOL], max_tokens=lim(a, 64), temperature=0))
            tc = msg(j).get("tool_calls") or []
            v += bool(tc) and tool_args_ok(tc[0]["function"].get("name"), tc[0]["function"].get("arguments", ""))
        out.append(chk("tool-call validity", "pass" if v == len(TOOL_PROMPTS) else "fail", "%d/%d calls had the right tool and schema-valid arguments" % (v, len(TOOL_PROMPTS))))
    # A2 JSON validity: constrained (response_format) and plain instruction
    asks = ["Invent a person with a name and an age.", "Make up a fictional character: a name and an age.", "Give me a random person: name and age.", "Create a sample user with name and age."]
    ok = bad = 0; raw = None; st_ = None
    for q in asks:
        s, j, _ = c.post(dict(messages=[{"role": "user", "content": q}], max_tokens=lim(a, 80), temperature=0,
                              response_format={"type": "json_schema", "json_schema": {"name": "person", "schema": PERSON}}))
        if s != 200: st_ = "HTTP %s: %s" % (s, json.dumps(j.get("error", j))[:300]); break
        try: good = schema_ok(json.loads(msg(j).get("content") or ""), PERSON)
        except Exception: good = False
        ok += good; bad += not good
        if not good and raw is None: raw = (msg(j).get("content") or "")[:300]
    if st_: out.append(chk("JSON schema output", "skipped", rl.plain(st_), st_))
    else: out.append(chk("JSON schema output", "pass" if not bad else "fail", "%d/%d replies parsed and matched the schema (server-enforced)" % (ok, len(asks)), raw))
    ok = 0; raw = None
    for q in asks:
        s, j, _ = c.post(dict(messages=[{"role": "user", "content": q + ' Reply with only a JSON object like {"name": "...", "age": 0} and nothing else.'}], max_tokens=lim(a, 80), temperature=0))
        try: good = schema_ok(json.loads((msg(j).get("content") or "").strip()), PERSON)
        except Exception: good = False
        ok += good
        if not good and raw is None: raw = (msg(j).get("content") or j.get("error") or "")[:300] if isinstance(msg(j).get("content") or "", str) else None
    out.append(chk("JSON from plain instruction", "pass" if ok == len(asks) else "fail", "%d/%d replies were valid JSON matching the schema, no server help" % (ok, len(asks)), raw))
    # A3 needle in a haystack, inside the context limit
    tok = min(1500, int(n_ctx * 0.4)) if n_ctx else 1500
    if tok < 200: out.append(chk("needle in haystack", "skipped", "The server context is too small for the test."))
    else:
        hits = []; words = int(tok / TOKENS_PER_WORD); base = (FILLER * (words // 17 + 1)).split(" ")[:words]
        for depth in (0.1, 0.5, 0.9):
            code = "%s-%04d" % (uuid.uuid4().hex[:4].upper(), uuid.uuid4().int % 10000); w = list(base)
            w.insert(int(len(w) * depth), "The secret access code is %s." % code)
            s, j, _ = c.post(dict(messages=[{"role": "user", "content": " ".join(w) + "\n\nWhat is the secret access code? Answer with the code only."}], max_tokens=lim(a, 16), temperature=0))
            hits.append(s == 200 and code in (msg(j).get("content") or ""))
        out.append(chk("needle in haystack", "pass" if all(hits) else "fail", "found the code at depth 10%%/50%%/90%% of a ~%d-token prompt: %s" % (tok, "/".join("yes" if h else "no" for h in hits))))
    # A4 reasoning leak
    leaks = 0; raw = None
    for q in ("What is 17 times 3?", "Is 91 a prime number?", "Name the capital of Japan."):
        s, j, _ = c.post(dict(messages=[{"role": "user", "content": q}], max_tokens=lim(a, 200), temperature=0))
        t = msg(j).get("content") or ""
        if any(x in t for x in THINK_TAGS): leaks += 1; raw = raw or t[:300]
    out.append(chk("reasoning leak", "fail" if leaks else "pass", "%d/3 answers had thinking tags in the visible text" % leaks, raw))
    return dict(status="done", checks=out)


def a_client(a): return Client(a.endpoint, a.model or "", a.api_key)


# ---------------------------------------------------------------- run details, repeats
KEY = {1: "s1", 2: "s2", 4: "s4", 5: "s5", 6: "s6", 7: "s7", 8: "s8", 18: "s18"}
REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
SECRET_FLAG = re.compile(r"key|token|secret|password", re.I)


def redact(args):
    out, hide = [], False
    for x in args:
        out.append("<redacted>" if hide else x); hide = bool(SECRET_FLAG.search(x)) and x.startswith("-")
    return out


def run_details(a, start):
    """Where and how this run happened. No credentials and no account ids."""
    g = lambda *x: sh(["git", "-C", REPO] + list(x))[1].strip()
    d = dict(runner_version=rl.RUNNER_VERSION, git_commit=g("rev-parse", "HEAD") or "unknown", git_branch=g("rev-parse", "--abbrev-ref", "HEAD") or "unknown",
             git_dirty=bool(g("status", "--porcelain", "--", ".", ":!reports")), start=start, endpoint=a.endpoint, model=a.model,
             ran_by="%s@%s" % (getpass.getuser(), socket.gethostname()), host_os="%s, python %s" % (platform.platform(), platform.python_version()),
             cluster=env("CLUSTER_NAME", "unknown"), region=env("AWS_REGION", "unknown"), namespace=a.namespace or "none",
             image=None, node_type=None, server_args=None)
    if a.namespace and shutil.which("kubectl"):
        rc, out, _ = sh(["kubectl", "-n", a.namespace, "get", "pod", "-l", a.pod_selector, "-o", "json"])
        try:
            p = json.loads(out)["items"][0]; ct = p["spec"]["containers"][0]
            d["image"] = ct["image"]; d["server_args"] = " ".join(redact((ct.get("command") or []) + (ct.get("args") or [])))
            rc, o2, _ = sh(["kubectl", "get", "node", p["spec"]["nodeName"], "-o", "json"])
            lab = json.loads(o2)["metadata"]["labels"]; d["node_type"] = lab.get("node.kubernetes.io/instance-type")
            d["region"] = lab.get("topology.kubernetes.io/region") or d["region"]
        except Exception as e: print("warn: pod/node details unavailable:", repr(e), file=sys.stderr)
    return d


def pick_primary(k, runs):
    """The run whose headline number is the median, so detail tables show a typical run."""
    vals = sorted(x for x in [(rl.headline(k, r)[1], i) for i, r in enumerate(runs)] if x[0] is not None)
    return runs[vals[len(vals) // 2][1]] if vals else runs[0]


def collect_raw(R):
    """(scenario, plain reason, raw text) for every skip or failure that has raw text."""
    out = []
    def add(lbl, raw):
        if raw: out.append((lbl, rl.plain(raw), str(raw)))
    for k in ("s1", "s4", "s5"):
        r = R.get(k)
        if r and r.get("status") in ("skipped", "error"): add(k.upper(), r.get("raw") or r.get("note"))
        elif r and r.get("raw"): add(k.upper(), r["raw"])
    for e in (R.get("s2") or {}).get("errors", []): add("S2", e)
    for x in R.get("s6") or []:
        for e in x.get("errors", []): add("S6 c=%d" % x["conc"], e)
    for x in R.get("s7") or []:
        if x.get("err") and x.get("status") != "overflow-probe": add("S7 %s" % x["target"], x["err"])
    for c in (R.get("s18") or {}).get("checks", []):
        if c.get("raw"): add("S18 " + c["name"], c["raw"])
    if R.get("metrics_raw"): add("metrics", R["metrics_raw"])
    return out


# ---------------------------------------------------------------- report
def f3(x): return "n/a" if x is None else ("%.3f" % x)
def f1(x): return "n/a" if x is None else ("%.1f" % x)
def lat(s): return "%s / %s / %s / %s" % (f3(s["p50"]), f3(s["p90"]), f3(s.get("p95")), f3(s["p99"])) if s and s["n"] else "n/a"
def num_(x, dg=1): return rl.num(x, dg)


def stand_in_result(n, R):
    """(one-line stand-in result, plain note) for a scenario that ran."""
    r = R[KEY[n]]
    if r is None: return "-", ""
    if isinstance(r, dict) and r.get("status") in ("skipped", "error"): return "-", r.get("note", "")
    if n == 1: return ("created to Ready %ss; init (weights) %ss; server start to Ready %ss; restarts %s" % (f1(r.get("pod_created_to_ready_s")), f1(r.get("init_container_s")),
            f1(r.get("server_start_to_ready_s")), r.get("restarts", "n/a")), "Cold start to Ready, including the weights copy.")
    if n == 2:
        return ("%d/%d streams ok; TTFT p50/p90/p95/p99 %s s; ITL p50 %s ms; decode p50 %s tok/s" % (r["stream_ok"], r["stream_n"], lat(r["ttft"]),
                f1(r["itl"]["p50"] * 1000 if r["itl"]["n"] else None), f1(r["decode_tok_s"]["p50"])), "Sequential, one stream at a time.")
    if n == 4: return "%d/%d valid" % (r["valid"], r["n"]), "Strict check: right tool, JSON arguments, `city` string, no extra keys."
    if n == 5: return ("valid" if r["ok"] else "not valid"), r["note"]
    if n == 6:
        best = max(r, key=lambda x: x["agg_tok_s"])
        return ("aggregate tok/s %s; peak %s at c=%d; failures %d" % (" / ".join("c%d %s" % (x["conc"], f1(x["agg_tok_s"])) for x in r), f1(best["agg_tok_s"]), best["conc"], sum(x["fail"] for x in r)),
                "TTFT p50 by level: %s s." % " / ".join("c%d %s" % (x["conc"], f3(x["ttft"]["p50"])) for x in r))
    if n == 7:
        d = [x for x in r if x["status"] == "done"]
        return "TTFT p50: %s" % ", ".join("%s tok %ss" % (x["prompt_tokens"], f1(x["ttft_p50"])) for x in d), "Capped at the server context size."
    if n == 8:
        x = r[-1]; return ("turn %d: warm median %ss (%s to %s) vs cold median %ss (%s to %s), %d repeats" % (x["turn"], f3(x["ttft_warm"]), f3(x["warm_min"]), f3(x["warm_max"]), f3(x["ttft_cold"]), f3(x["cold_min"]), f3(x["cold_max"]), x["reps"]),
                "Warm = conversation prefix already cached. Cold = same length, new first line. A difference smaller than the spread is not evidence.")
    if n == 18:
        return "; ".join("%s: %s" % (c["name"], c["status"]) for c in r["checks"]), "Skipped checks say why in section 18."


def build_cost(R, a, cfg):
    pr = cfg["prices"]["stand_in" if a.stand_in else "ergo"]
    hourly, label = pr["node_hourly_usd"], pr["label"]
    if a.node_hourly_usd is not None: hourly, label = a.node_hourly_usd, "price supplied with --node-hourly-usd / NODE_HOURLY_USD" + (" (STAND-IN target, so still not an Ergo cost)" if a.stand_in else "")
    rows = []
    if R.get("s6"):
        c1 = R["s6"][0]; best = max(R["s6"], key=lambda x: x["agg_tok_s"])
        rows += [("S6 aggregate, %d stream" % c1["conc"], c1["agg_tok_s"], rl.cost_per_m(hourly, c1["agg_tok_s"])), ("S6 aggregate peak (c=%d)" % best["conc"], best["agg_tok_s"], rl.cost_per_m(hourly, best["agg_tok_s"]))]
    if R.get("s2") and R["s2"]["decode_tok_s"]["p50"]: rows.append(("S2 decode p50, one stream", R["s2"]["decode_tok_s"]["p50"], rl.cost_per_m(hourly, R["s2"]["decode_tok_s"]["p50"])))
    return dict(hourly=hourly, label=label, rows=rows, ergo_reference=cfg["prices"]["ergo"]["reference"], instance=pr["instance"], stand_in=bool(a.stand_in))


def build_doc(R, a, ts, charts, V, summary=False):
    """The full report (summary=False) or the one-page review summary (summary=True) as a rl.Doc."""
    d = rl.Doc(); det = R["details"]; sel, why_not = R["selected"], R["why_not"]
    d.h(1, ("Review summary: scenario run %s" if summary else "Scenario run %s") % ts)
    tl = a.target_label or ("CPU stand-in (llama.cpp, SmolLM2-360M). NOT Ergo." if R.get("server_type") == "llamacpp" and a.stand_in else "")
    if tl: d.quote(tl)
    if a.stand_in: d.quote("These are CPU stand-in numbers. They say nothing about Ergo speed, quality or cost.")
    d.p("Run %s to %s UTC by `%s`; commit `%s` on `%s`%s; runner v%s; model `%s`; node `%s`." % (det["start"], det["end"], det["ran_by"], det["git_commit"][:10], det["git_branch"],
        " (uncommitted changes)" if det["git_dirty"] else "", det["runner_version"], det["model"], det["node_type"] or "unknown"))
    d.box("Findings", R["findings"])
    counts = {}
    for v in V.values():
        if v["verdict"] != "SKIPPED": counts[v["verdict"]] = counts.get(v["verdict"], 0) + 1
    d.h(2, "Summary")
    d.p("Verdicts: %s. Rules and thresholds are in `bench/report-config.json`." % ", ".join("%d %s" % (n_, k) for k, n_ in sorted(counts.items())))
    rows = []
    for x in SCENARIOS:
        n = x["n"]; v = V.get(n)
        if n in why_not or not v or v["verdict"] == "SKIPPED": continue
        res, note = stand_in_result(n, R); r_ = R[KEY[n]]; status = r_.get("status", "done") if isinstance(r_, dict) else "done"
        if R["repeats"].get(n, 1) > 1: note += " Median run of %d." % R["repeats"][n]
        rows.append(("S%d" % n, x["name"], x["tier"], v["cell"], status, res, note))
    d.table(["#", "Scenario", "Tier", "Verdict", "Status", "Stand-in result" if a.stand_in else "Result", "Notes"], rows)
    d.h(2, "Charts")
    for slug, title, svg in charts: d.svg("scenarios-%s-%s.svg" % (ts, slug), title, svg)
    if not charts: d.p("No chart data.")
    cost = R["cost"]
    d.h(2, "Cost view (stand-in)" if a.stand_in else "Cost view")
    d.p("Formula (contract.json): `node_hourly_usd / (tokens_per_sec * 3600) * 1e6`. Price used: **%s**" % cost["label"])
    d.table(["Throughput basis", "tokens/s", "Node $/h", "Cost per 1M tokens (USD)"], [(b[0], f1(b[1]), cost["hourly"] if cost["hourly"] is not None else "not set", ("$%.2f" % b[2]) if b[2] is not None else "n/a") for b in cost["rows"]])
    if a.stand_in: d.p("**These dollar figures are for the stand-in and say nothing about Ergo.**")
    if summary:
        d.h(2, "Files")
        d.ul(["Full report: `scenarios-%s.md` and `scenarios-%s.html` (self-contained, open in a browser)" % (ts, ts), "Raw numbers: `scenarios-%s.json`" % ts,
              "Compare with an older run: `scripts/run-scenarios.sh --compare old.json new.json`"])
        return d
    d.h(2, "Run details")
    d.table(["Item", "Value"], [("Git commit / branch", "`%s` / `%s`%s" % (det["git_commit"], det["git_branch"], " (uncommitted changes)" if det["git_dirty"] else "")), ("Runner version", det["runner_version"]),
        ("Image", "`%s`" % det["image"] if det["image"] else "unknown"), ("Node type", det["node_type"] or "unknown"), ("Cluster / region", "%s / %s" % (det["cluster"], det["region"])),
        ("Namespace", det["namespace"]), ("Model id", "`%s`" % det["model"]), ("Server args", "`%s`" % det["server_args"] if det["server_args"] else "unknown"),
        (("Server slots / context", "%s / %s tokens" % (R.get("n_slots") or "unknown", R.get("n_ctx") or "unknown")) if R.get("server_type") == "llamacpp" else ("Context", "%s tokens" % (R.get("n_ctx") or "unknown"))), ("Start / end (UTC)", "%s / %s" % (det["start"], det["end"])),
        ("Target endpoint", "`%s` (port-forward when run through `scripts/run-scenarios.sh`)" % det["endpoint"]), ("Run by", det["ran_by"]), ("Host", det["host_os"])])
    d.p("No credentials or account ids are recorded. Server args have any key or token value replaced.")
    d.h(2, "Verdict rules and results")
    rr = []
    for n, v in V.items():
        for r in v["rules"]:
            lim = ", ".join("%s %s" % (k_.replace("_", " "), x) for k_, x in r["limits"].items()) or "none"
            rr.append(("S%d" % n, r["label"], r["agg"], num_(r["value"], 3), lim + (" (provisional)" if r["provisional"] else ""), r["result"]))
    d.table(["#", "Rule", "Repeats combined by", "Observed", "Limits", "Result"], rr)
    d.p("PASS meets the pass limit, WARN meets only the warn limit, FAIL meets neither. A rule with no limits says `%s` and does not change the verdict." % rl.NO_TARGET)
    d.h(2, "Repeats")
    rp = []
    for x in SCENARIOS:
        n = x["n"]
        if n in KEY and R["runs"].get(KEY[n]) and n not in why_not:
            runs = R["runs"][KEY[n]]; key, _ = rl.headline(KEY[n], runs[0]); sp = rl.spread([rl.headline(KEY[n], r)[1] for r in runs])
            if sp: rp.append(("S%d" % n, x["name"], key, sp["n"], num_(sp["min"], 3), num_(sp["median"], 3), num_(sp["max"], 3), "%s (%s)" % (num_(sp["spread"], 3), f1(sp["spread_pct"]) + "%" if sp["spread_pct"] is not None else "n/a")))
    d.table(["#", "Scenario", "Headline number", "Runs", "Min", "Median", "Max", "Spread (max-min)"], rp)
    d.p("Detail tables below show the run whose headline number is the median. `--repeats N` sets the count for every scenario; by default cheap scenarios run 3 times and the rest once (one run has no spread).")
    d.h(2, "Server stats (/metrics)")
    ss = R["server_stats"]
    if not ss["available"]: d.p("Not available: %s" % ss["plain"])
    else:
        kind = R.get("server_type")
        d.p("Read from %s `/metrics`%s once a second during the sweep and the prefix-cache scenario." % ({"vllm": "vLLM", "llamacpp": "llama-server"}.get(kind, "the server's"), " (needs `--metrics`)" if kind == "llamacpp" else ""))
        d.table(["Phase", "Samples", "Busy requests max", "Queued (deferred) max", "KV cache used max"], [(k_, v_["samples"], "n/a" if v_["processing_max"] is None else num_(v_["processing_max"], 0), "n/a" if v_["deferred_max"] is None else num_(v_["deferred_max"], 0), "n/a" if v_["kv_ratio_max"] is None else "%.1f%%" % (v_["kv_ratio_max"] * 100)) for k_, v_ in ss["phases"].items() if v_])
        keep = ("vllm:prompt_tokens_total", "vllm:generation_tokens_total", "vllm:prompt_tokens_cached_total") if kind == "vllm" else ("llamacpp:prompt_tokens_total", "llamacpp:tokens_predicted_total", "llamacpp:predicted_tokens_seconds", "llamacpp:prompt_tokens_seconds")
        d.p("Slots: %s. Totals at the end of the run: %s." % (R.get("n_slots") or "unknown", ", ".join("%s %s" % (k_.split(":", 1)[1], num_(v_, 2)) for k_, v_ in ss["final"].items() if k_ in keep)))
        c_ = ss.get("cache")
        if c_ and c_["kind"] == "vllm":
            if c_.get("rate") is None: d.p("Prefix-cache hit rate: prefix-cache counters not exposed by this server (`vllm:prefix_cache_hits_total`, `vllm:prefix_cache_queries_total`).")
            else: d.p("Prefix-cache hit rate during the prefix-cache scenario (`vllm:prefix_cache_hits_total` / `vllm:prefix_cache_queries_total`, before and after): %d of %d queried tokens, **%.1f%%**." % (c_["hits"], c_["queries"], c_["rate"] * 100))
        elif c_: d.p("Cache hits (derived, since this llama.cpp build exports no hit counter): the prefix-cache scenario sent %d prompt tokens and the server evaluated %d, so **%d tokens (%.0f%%) came from the cache**." % (c_["sent"], c_["evaluated"], c_["reused"], c_["reused_pct"]))
    s1, s2, s4, s5, s6, s7, s8, s18 = (R[k] for k in ("s1", "s2", "s4", "s5", "s6", "s7", "s8", "s18"))
    d.h(2, "Cost tiers")
    d.p("Tiers judge a run on real Ergo (see --list). Expensive scenarios run only with `--include-expensive` or `--run`.")
    d.table(["Tier", "Scenarios"], [(t, ", ".join("S%d" % x["n"] for x in SCENARIOS if x["tier"] == t and x["n"] in sel)) for t in TIER_ORDER if any(x["tier"] == t and x["n"] in sel for x in SCENARIOS)])
    ran_exp = [n for n in sel if BY_N[n]["tier"] == "expensive"]
    if ran_exp: d.p("Expensive scenarios opted in: %s." % ", ".join("S%d" % n for n in ran_exp))
    d.h(2, "Method and config")
    d.ul(["Concurrency %s, context rungs %s tokens, max_tokens %d (sweep %d, ladder %d, tool-call and accuracy checks %s)" % (a.concurrency, a.ctx_tokens, a.max_tokens, a.sweep_max_tokens, a.ladder_max_tokens, ("at least %d" % a.check_max_tokens) if a.check_max_tokens else "built-in 16 to 200"),
          "TTFT is measured on the client, from request start to the first non-empty content chunk. Percentiles are over the requests in each cell, so small N means p99 is close to the max."])
    if 1 in sel and s1:
        d.h(2, "1. Pod boot and cold start")
        d.p("Method: read the pod's conditions, init container times and server log from `kubectl`. Cold start here means pod created to Ready.")
        if s1["status"] == "done":
            d.ul("%s: %s" % (k_, s1[k_]) for k_ in ("pod", "pod_created_to_ready_s", "init_container_s", "server_start_to_ready_s", "restarts", "health_status", "models_status", "n_slots", "n_ctx") if k_ in s1)
            d.p("Events:"); d.code("\n".join(s1.get("events", [])))
        else: d.p(s1.get("note", ""))
        d.p("Caveat: reflects the pod that is running now. A restarted pod has a different timeline.")
    if 2 in sel and s2:
        d.h(2, "2. Chat completion and streaming")
        d.p("Method: %d sequential streaming requests (max_tokens %d), plus one non-streaming request." % (s2["stream_n"], a.max_tokens))
        rows = []
        for lab, k_, m in (("TTFT (s)", "ttft", 1), ("End-to-end latency (s)", "e2e", 1), ("Inter-token latency (ms)", "itl", 1000)):
            sv = s2[k_]; rows.append([lab] + [(f1(sv[q] * m) if m == 1000 and sv[q] is not None else f3(sv[q])) for q in ("p50", "p90", "p99", "mean")])
        rows.append(["Decode tokens/s per request"] + [f1(s2["decode_tok_s"][q]) for q in ("p50", "p90", "p99", "mean")])
        d.table(["Metric", "p50", "p90", "p99", "mean"], rows)
        d.ul(["Streams ok: %d/%d. Non-streaming: HTTP %s, usage %s, e2e %ss." % (s2["stream_ok"], s2["stream_n"], s2["nonstream"]["http"], s2["nonstream"]["usage"], f3(s2["nonstream"]["e2e"])),
              "Decode rate counts content chunks. A server that sends several tokens per chunk (for example with speculative decoding) reads low."])
    if (4 in sel or 5 in sel) and s4:
        d.h(2, "4 and 5. Tool calls")
        d.ul(["Single tool call: %s. %s" % (s4["status"], s4.get("note", "%d/%d valid" % (s4.get("valid", 0), s4.get("n", 0)))), "Streaming tool call: %s. %s" % (s5["status"], s5.get("note", ""))])
    if 6 in sel and s6:
        d.h(2, "6. Concurrency sweep")
        d.p("Method: fixed prompt set of %d short prompts, max_tokens %d, at least %d requests per level and %d per stream, closed loop (each worker sends the next request when its last one ends)." % (len(PROMPTS), a.sweep_max_tokens, a.min_requests, a.requests_per_stream))
        rows = []
        for x in s6:
            t = x["cpu_mem"]; sv = x.get("server")
            rows.append((x["conc"], "%d/%d" % (x["ok"], x["fail"]), f1(x["agg_tok_s"]), f1(x["req_s"]), f1(x["per_req_tok_s"]), lat(x["ttft"]),
                         "%s / %s" % (f1(x["itl"]["p50"] * 1000) if x["itl"]["n"] else "n/a", f1(x["itl"]["p99"] * 1000) if x["itl"]["n"] else "n/a"), lat(x["e2e"]),
                         "%s / %s" % (t["cpu_m_max"], t["mem_mi_max"]) if t else "n/a", ("%d busy / %d queued" % (sv["processing_max"], sv["deferred_max"])) if sv else "n/a"))
        d.table(["Conc", "Reqs ok/fail", "Agg tok/s", "Req/s", "Per-req tok/s", "TTFT p50/p90/p95/p99 (s)", "ITL p50/p99 (ms)", "E2E p50/p90/p95/p99 (s)", "Pod CPU max (m) / mem max (Mi)", "Server max busy / queued"], rows)
        d.ul((["Server slots: %s. With one slot, extra streams wait in the server queue, so TTFT grows with concurrency while aggregate tok/s stays flat." % (R.get("n_slots") or "unknown")] if R.get("server_type") == "llamacpp" else [])
             + ["Pod CPU/mem come from `kubectl top` (metrics-server, about 15 s resolution), so short runs may have few samples."])
    if 7 in sel and s7:
        d.h(2, "7. Context ladder")
        d.p("Method: one user message of filler text sized to the target token count (unique prefix each request so no cache hit), max_tokens %d, %d repeats." % (a.ladder_max_tokens, a.ladder_reps))
        rows = []
        for x in s7:
            if x["status"] == "done": rows.append((x["target"], x["prompt_tokens"], "%d/%d" % (x["ok"], x["fail"]), f3(x["ttft_p50"]), x["ttft_all"], rl.plain(x["err"]) if x["err"] else ""))
            elif x["status"] == "skipped": rows.append((x["target"], "-", "-", "-", "-", x["note"]))
            else: rows.append(("%s (overflow probe, 1.2x context)" % x["target"], "-", "HTTP %s" % x["http"], "-", "-", rl.plain(x["err"]) if x["err"] else "stream ok=%s: the server accepted a prompt longer than its context" % x["ok"]))
        d.table(["Target tokens", "Actual prompt tokens", "OK/fail", "TTFT p50 (s)", "TTFT runs (s)", "Notes"], rows)
        d.p("TTFT here is almost all prompt processing, so it grows about linearly with prompt length on CPU. Retrieval accuracy at length is checked in S18 (needle in a haystack).")
    if 8 in sel and s8:
        d.h(2, "8. Prefix cache and multi-turn")
        x0 = s8[0]
        d.p("Method: %d independent chats, each with a shared prefix of about %d tokens%s. Each warm turn re-sends the full history. Each cold turn is the same length with a different first line. Warm turns run first so the cache holds this conversation. Values are the median over %d repeats, with the min to max spread in brackets."
            % (x0["reps"], x0["prefix_tokens"], " (capped at the server context size, below the %d requested)" % a.prefix_tokens if x0["prefix_capped"] else "", x0["reps"]))
        llama_t = R.get("server_type") == "llamacpp" and any(x["cache_n"] is not None for x in s8)
        fr = lambda m, lo, hi: "%s (%s to %s)" % (f3(m), f3(lo), f3(hi))
        sep = lambda x: "n/a" if None in (x["warm_max"], x["cold_min"]) else ("yes" if x["warm_max"] < x["cold_min"] else "no")
        d.table(["Turn", "Prompt tokens", "Warm TTFT (s)", "Cold TTFT (s)", "Ranges apart?"] + (["cache_n", "prompt_n evaluated"] if llama_t else []),
                [(x["turn"], x["prompt_tokens"], fr(x["ttft_warm"], x["warm_min"], x["warm_max"]), fr(x["ttft_cold"], x["cold_min"], x["cold_max"]), sep(x)) + ((x["cache_n"], x["prompt_n"]) if llama_t else ()) for x in s8])
        d.p("A warm-versus-cold difference smaller than the min-max spread is not evidence of a cache effect. \"Ranges apart?\" is yes only when the slowest warm run is faster than the fastest cold run.")
        if llama_t: d.p("`cache_n` is the number of prompt tokens llama-server reused from its cache; `prompt_n evaluated` below the prompt size shows the reuse.")
    if 18 in sel and s18:
        d.h(2, "18. Accuracy spot checks")
        d.p("Small, fast checks. A check is skipped, with a reason, when the server lacks the feature." + (" These use a 360M stand-in, so failures here say little about Ergo." if R.get("server_type") == "llamacpp" else ""))
        d.table(["Check", "Result", "What happened"], [(c["name"], c["status"].upper(), c["detail"]) for c in s18["checks"]])
    d.h(2, "Raw detail")
    if not R["raw_details"]: d.p("No raw errors in this run.")
    for lbl, pl, rw in R["raw_details"]: d.details("%s: %s" % (lbl, pl), rw)
    return d


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ints = lambda s: [int(x) for x in s.split(",") if x.strip()]
    p.add_argument("--endpoint", default=env("ENDPOINT", "http://127.0.0.1:8080"), help="base URL, no /v1 suffix [ENDPOINT]")
    p.add_argument("--model", default=env("MODEL", ""), help="model id; default: first from /v1/models [MODEL]")
    p.add_argument("--api-key", default=env("API_KEY", ""), help="bearer token if the endpoint needs one [API_KEY]")
    p.add_argument("--concurrency", type=ints, default=ints(env("CONCURRENCY", "1,2,4,8")), help="comma list [CONCURRENCY]")
    p.add_argument("--ctx-tokens", type=ints, default=ints(env("CTX_TOKENS", "150,450,900,1800,2600,3300")), help="context rungs in tokens [CTX_TOKENS]")
    p.add_argument("--server-ctx", type=int, default=int(env("SERVER_CTX", "0")), help="server context size; 0 = detect from logs or /props [SERVER_CTX]")
    p.add_argument("--max-tokens", type=int, default=int(env("MAX_TOKENS", "64")))
    p.add_argument("--sweep-max-tokens", type=int, default=int(env("SWEEP_MAX_TOKENS", "48")))
    p.add_argument("--ladder-max-tokens", type=int, default=int(env("LADDER_MAX_TOKENS", "16")))
    p.add_argument("--check-max-tokens", type=int, default=int(env("CHECK_MAX_TOKENS", "0")),
                   help="raise the fixed token limits of the tool-call and accuracy checks (S4, S5, S18) to at least this; "
                        "0 keeps the built-in 16 to 200. Use about 1024 for a model that thinks before it answers [CHECK_MAX_TOKENS]")
    p.add_argument("--ladder-reps", type=int, default=int(env("LADDER_REPS", "3")))
    p.add_argument("--chat-runs", type=int, default=int(env("CHAT_RUNS", "10")))
    p.add_argument("--min-requests", type=int, default=int(env("MIN_REQUESTS", "16")), help="minimum requests per concurrency level")
    p.add_argument("--requests-per-stream", type=int, default=int(env("REQUESTS_PER_STREAM", "2")), help="S6: requests per level = max(--min-requests, this x streams); the sweep plan uses 4")
    p.add_argument("--turns", type=int, default=int(env("TURNS", "6")))
    p.add_argument("--prefix-tokens", type=int, default=int(env("PREFIX_TOKENS", "8000")), help="S8: shared prefix length in tokens; capped below the server context size [PREFIX_TOKENS]")
    p.add_argument("--prefix-reps", type=int, default=int(env("PREFIX_REPS", "3")), help="S8: independent chats per point, for the median and spread [PREFIX_REPS]")
    p.add_argument("--repeats", type=int, default=int(env("REPEATS", "0")), help="repeat every scenario N times (not S1) and show min/median/max; 0 = default: 3 for cheap scenarios, 1 for the rest [REPEATS]")
    p.add_argument("--namespace", default=env("NAMESPACE", ""), help="k8s namespace for pod events and kubectl top; empty disables [NAMESPACE]")
    p.add_argument("--pod-selector", default=env("POD_SELECTOR", "app=%s-llm" % env("RELEASE", "ergo")))
    p.add_argument("--server-container", default=env("SERVER_CONTAINER", "server"))
    p.add_argument("--health-path", default=env("HEALTH_PATH", "/health"))
    p.add_argument("--top-interval", type=float, default=float(env("TOP_INTERVAL", "4")))
    p.add_argument("--target-label", default=env("TARGET_LABEL", ""))
    p.add_argument("--stand-in", type=int, default=int(env("STAND_IN", "1")), help="1 = print the stand-in warning and use the stand-in price; 0 for real Ergo [STAND_IN]")
    p.add_argument("--node-hourly-usd", type=float, default=(float(env("NODE_HOURLY_USD", "")) if env("NODE_HOURLY_USD", "") else None), help="node price per hour for the cost view; overrides the config file [NODE_HOURLY_USD]")
    p.add_argument("--config", default=env("REPORT_CONFIG", os.path.join(os.path.dirname(os.path.abspath(__file__)), "report-config.json")), help="verdict rules and prices")
    p.add_argument("--compare", nargs=2, metavar=("OLD.json", "NEW.json"), help="write a delta table (absolute and %%) for two result files, then exit")
    p.add_argument("--list", action="store_true", help="print all scenarios with cost tier and cost driver, then exit")
    p.add_argument("--include-expensive", action="store_true", default=env("INCLUDE_EXPENSIVE", "") == "1", help="also run scenarios tiered expensive [INCLUDE_EXPENSIVE=1]")
    p.add_argument("--run", default=env("RUN", ""), help="run only these scenarios, e.g. S7,S8 (naming an expensive one opts in) [RUN]")
    p.add_argument("--yes", action="store_true", help="skip the confirm for expensive scenarios on a non stand-in target")
    p.add_argument("--out-dir", default=env("OUT_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "reports")))
    a = p.parse_args()
    if a.list: list_scenarios(); return
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    if a.compare:
        old, new = (json.load(open(f, encoding="utf-8")) for f in a.compare)
        os.makedirs(a.out_dir, exist_ok=True); out = os.path.join(a.out_dir, "compare-%s.md" % ts)
        open(out, "w", encoding="utf-8").write(rl.to_md(rl.compare_md(old, new, os.path.basename(a.compare[0]), os.path.basename(a.compare[1])))); print("compare:", os.path.abspath(out)); return
    cfg = json.load(open(a.config, encoding="utf-8"))
    sel, why_not = plan(a)
    exp = [n for n in sel if BY_N[n]["tier"] == "expensive"]
    if exp: confirm_expensive(a, exp)
    start = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    c0 = a_client(a); s, d = c0.get("/v1/models")
    if s != 200: sys.exit("Endpoint %s not reachable: HTTP %s %s" % (a.endpoint, s, d[:200]))
    a.model = a.model or json.loads(d)["data"][0]["id"]
    c = Client(a.endpoint, a.model, a.api_key)
    R = dict(model=a.model, ts=ts, config={k: v for k, v in vars(a).items() if k != "api_key"})
    R["selected"], R["why_not"] = sel, why_not
    for k in KEY.values(): R[k] = None
    R["runs"], R["repeats"] = {}, {}
    R["n_slots"] = R["n_ctx"] = None
    reps = lambda n: 1 if n in (1, 8) else (a.repeats or (3 if BY_N[n]["tier"] == "cheap" else 1))
    def go(n, fn):
        runs = []
        for i in range(reps(n)):
            print("[%d] run %d/%d" % (n, i + 1, reps(n)), flush=True); runs.append(fn())
        R["repeats"][n] = len(runs); return runs
    def store(k, runs): R["runs"][k] = runs; R[k] = pick_primary(k, runs)
    if 1 in sel: print("[1] boot"); R["repeats"][1] = 1; store("s1", [s1_boot(a)])
    if R["s1"]: R["n_slots"] = R["s1"].get("n_slots"); R["n_ctx"] = a.server_ctx or R["s1"].get("n_ctx")
    R["n_ctx"] = R["n_ctx"] or a.server_ctx
    s, d = c.get("/props")
    try:
        pj = json.loads(d); R["n_ctx"] = R["n_ctx"] or pj["default_generation_settings"]["n_ctx"]; R["n_slots"] = R["n_slots"] or pj.get("total_slots")
    except Exception as e: print("warn: /props not parsed:", repr(e), file=sys.stderr)
    m0 = scrape(c)
    R["server_type"] = server_kind(m0, props_ok=s == 200 and "default_generation_settings" in d.decode("utf8", "replace"))
    R["server_stats"] = dict(available=m0 is not None, plain="The server's `/metrics` endpoint could not be read.", phases={}, initial=m0 or {}, final={})
    if m0 is None:
        s, d = c.get("/metrics"); R["metrics_raw"] = "HTTP %s: %s" % (s, d[:200].decode("utf8", "replace"))
    sampler = TopSampler(a); sampler.kind = R["server_type"]; sampler.start()
    if 2 in sel: store("s2", go(2, lambda: s2_chat(c, a)))
    if 4 in sel or 5 in sel:
        pairs = go(4, lambda: s45_tools(c, a)); R["repeats"][5] = R["repeats"][4]; store("s4", [x[0] for x in pairs]); store("s5", [x[1] for x in pairs])
    if 6 in sel: store("s6", go(6, lambda: s6_sweep(c, a, sampler)))
    if 7 in sel: store("s7", go(7, lambda: s7_ladder(c, a, R["n_ctx"])))
    tally = dict(sent=0)
    if 8 in sel:
        mb = scrape(c); sampler.mark("s8-cache")
        store("s8", go(8, lambda: s8_prefix(c, a, tally, R["n_ctx"]))); sampler.mark(None); ma = scrape(c)
        if R["server_type"] == "vllm":
            hk, qk = "vllm:prefix_cache_hits_total", "vllm:prefix_cache_queries_total"
            if mb and ma and hk in mb and qk in mb and hk in ma and qk in ma:
                h, q = ma[hk] - mb[hk], ma[qk] - mb[qk]
                R["server_stats"]["cache"] = dict(kind="vllm", hits=int(h), queries=int(q), rate=(h / q if q > 0 else None))
            else: R["server_stats"]["cache"] = dict(kind="vllm", rate=None)
        elif R["server_type"] == "llamacpp" and mb and ma and tally["sent"] and any(x["cache_n"] is not None for x in R["s8"]) and "llamacpp:prompt_tokens_total" in mb and "llamacpp:prompt_tokens_total" in ma:
            ev = ma["llamacpp:prompt_tokens_total"] - mb["llamacpp:prompt_tokens_total"]
            R["server_stats"]["cache"] = dict(kind="llamacpp", sent=tally["sent"], evaluated=int(ev), reused=int(tally["sent"] - ev), reused_pct=(tally["sent"] - ev) / tally["sent"] * 100)
    if 18 in sel: store("s18", go(18, lambda: s18_accuracy(c, a, R["n_ctx"])))
    sampler.stop = True; sampler._wake.set()
    mf = scrape(c)
    if mf: R["server_stats"]["final"] = mf
    R["server_stats"]["phases"] = {k_: sampler.msummary(k_) for k_ in sampler.mrows}
    R["details"] = run_details(a, start); R["details"]["end"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    R["status_by_n"] = {}
    for x in SCENARIOS:
        n = x["n"]
        if n in why_not: R["status_by_n"][n] = dict(status="skipped")
        else:
            r = R[KEY[n]]; R["status_by_n"][n] = dict(status=r.get("status", "done") if isinstance(r, dict) else "done")
    V = rl.evaluate(cfg, KEY, R)
    R["verdicts"] = {n: dict(verdict=v["verdict"], rules=v["rules"]) for n, v in V.items()}
    R["findings"] = rl.findings(R); R["cost"] = build_cost(R, a, cfg); R["raw_details"] = collect_raw(R)
    R["metrics"] = rl.flat_metrics(R)
    charts = rl.make_charts(R)
    os.makedirs(a.out_dir, exist_ok=True); base = os.path.join(a.out_dir, "scenarios-%s" % ts)
    for slug, title, svg in charts: open("%s-%s.svg" % (base, slug), "w", encoding="utf-8").write(svg)
    full, one = build_doc(R, a, ts, charts, V), build_doc(R, a, ts, charts, V, summary=True)
    open(base + ".md", "w", encoding="utf-8").write(rl.to_md(full)); open(base + ".html", "w", encoding="utf-8").write(rl.to_html(full, "Scenario run " + ts))
    summ_path = os.path.join(a.out_dir, "summary-%s.md" % ts); open(summ_path, "w", encoding="utf-8").write(rl.to_md(one))
    json.dump(R, open(base + ".json", "w", encoding="utf-8"), indent=1, default=str)
    print("report:", os.path.abspath(base + ".md")); print("html:", os.path.abspath(base + ".html")); print("summary:", os.path.abspath(summ_path))


if __name__ == "__main__":
    main()
