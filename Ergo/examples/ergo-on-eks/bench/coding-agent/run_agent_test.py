#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""S12 coding-agent harness: Codex CLI fixes SWE-bench Verified tasks against an OpenAI-compatible model endpoint.

Each task attempt runs as one Kubernetes Job on the sandbox node group, in the task's own SWE-bench image
(repo at /testbed). The agent edits the repo, the job runs the task's hidden tests with the dataset's eval
script, and this driver grades the log with the swebench package (same rules as the official harness).

"Done" rule: a task is resolved when every FAIL_TO_PASS test passes and every PASS_TO_PASS test still passes.
Attempt 2 runs only if attempt 1 is not resolved, so the report shows a first-try and a with-retry pass rate.

Run through scripts/run-coding-agent.sh. Every knob is a flag with an env-var default, so the same driver can point at any
OpenAI-compatible endpoint the pods can reach. The default is the in-cluster vLLM service that serves Ergo.
"""
import argparse, base64, json, os, re, subprocess, sys, tempfile, threading, time, zlib  # nosec B404
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import reportlib as rl  # noqa: E402  (report helpers shared with bench/scenarios.py)

from urllib.parse import urlparse
from swebench.harness.grading import get_eval_report  # noqa: E402
from swebench.harness.utils import make_test_spec  # noqa: E402

CODEX_VERSION = "0.175.0"
CODEX_URL = "https://github.com/openai/codex/releases/download/rust-v%s/codex-x86_64-unknown-linux-musl.tar.gz" % CODEX_VERSION
CODEX_SHA256 = "9ed2110b4f0a2792faa7ee5a6bec2c56c14204470affbdef0f03c4c184299c42"  # from the GitHub release asset digest
# Codex's own model list for the same release (Apache-2.0, openai/codex). It is downloaded once, not stored in this repository.
# Keep the tag in this URL and the checksum in step with CODEX_VERSION.
CODEX_MODELS_URL = "https://raw.githubusercontent.com/openai/codex/rust-v0.175.0/codex-rs/models-manager/models.json"
CODEX_MODELS_SHA256 = "d50b6749506d97e5f334dbabcb666eb1689f423cf3e88cfabdcf3c536b873068"
CODEX_BASE_MODEL = "gpt-5.5"   # the entry the model under test starts from
MARK = ">>>>> S12 "
ARTIFACT_FILES = ("agent.jsonl", "agent.stderr", "model.patch", "tokens.json")   # the only files agent-run.sh sends back in the pod log
ARTIFACT_MAX_BYTES = 64 << 20                                      # per file, after decompression
_TASK_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-]*")             # task ids become directory names
_SAFE = re.compile(r"[A-Za-z0-9_.:/=,@%+\-]+")
_lock = threading.Lock()


def env(name, default): return os.environ.get(name, default)


def log(*a):
    with _lock: print(*a, flush=True)


def kubectl(args, stdin=None, timeout=120):
    """kubectl only, argv list, values checked against an allowlist (no shell)."""
    if not all(isinstance(x, str) and _SAFE.fullmatch(x) for x in args):
        return 1, "", "unsafe kubectl argument rejected: %r" % (args,)
    try:
        # Fixed program name and an argument list (no shell); every argument was matched against _SAFE above.
        p = subprocess.run(["kubectl", *args], input=stdin, capture_output=True, text=True, timeout=timeout)  # nosec B603 B607
        return p.returncode, p.stdout, p.stderr
    except Exception as e:
        return 1, "", repr(e)


def k8s_name(iid, attempt, ts):
    s = re.sub(r"[^a-z0-9-]", "-", iid.lower())
    return ("s12-%s-%s-a%d" % (ts[-7:-1].lower(), s, attempt))[:63].rstrip("-")


PROMPT = """You are working in a Python repository checked out at /testbed. Fix the issue described below by editing the source code.

Rules:
- Make the smallest correct change to the library code. Do not edit or add test files; hidden tests will check your fix.
- Python is in a conda environment. Run Python like this: `source /opt/miniconda3/bin/activate && conda activate testbed && python ...`
- You may write a small throwaway script to reproduce the issue, but delete it before you finish.
- Before you stop, run the existing test files for the code you changed (the whole test file or directory, not one test) and fix any test that your change broke.
- When the fix is in place and those tests pass, stop. Do not commit.
{net_rule}
<issue>
{problem}
</issue>
"""


NET_RULE = ("- The sandbox has no internet access. Do not try to download code or packages or to look up the project's "
            "history, issues or later versions. Work only from the repository in /testbed.\n")
# Commands that reach for the internet (the upstream repo, package indexes, any URL). Counted per attempt for the report.
NET_CMD = re.compile(r"\b(curl|wget)\b|https?://|urllib\.request|requests\.get\(|\bpip3? (install|download)\b|\bgit (fetch|clone|pull)\b", re.I)


def service_ip(namespace, name):
    rc, out, err = kubectl(["-n", namespace, "get", "svc", name, "-o", "json"])
    if rc: raise RuntimeError("cannot read Service %s/%s: %s" % (namespace, name, err.strip()[:200]))
    return json.loads(out)["spec"]["clusterIP"]


def egress_rules(a):
    """iptables ACCEPT rules for the locked agent pod. Default (--allow-cidrs auto): only the model endpoint's Service and
    cluster DNS, so the agent cannot reach any other in-cluster service either. A CIDR list allows those networks instead."""
    if a.allow_cidrs != "auto":
        return ["-d %s" % c.strip() for c in a.allow_cidrs.split(",") if c.strip()]
    u = urlparse(a.endpoint); host = u.hostname or ""; port = u.port or (443 if u.scheme == "https" else 80)
    if re.fullmatch(r"[0-9.]+", host): ip = host
    else:
        parts = host.split(".")
        if len(parts) < 2: raise RuntimeError("--allow-cidrs auto needs an endpoint like http://<service>.<namespace>.svc...; got %r" % a.endpoint)
        ip = service_ip(parts[1], parts[0])
    dns = service_ip("kube-system", "kube-dns")
    return ["-p tcp -d %s --dport %d" % (ip, port), "-p udp -d %s --dport 53" % dns, "-p tcp -d %s --dport 53" % dns]


def lockdown_container(a):
    """Init container that runs after the Codex download and leaves the pod able to reach only what egress_rules allows
    (by default the model endpoint and cluster DNS). The agent container has no NET_ADMIN and cannot undo it."""
    rules = "; ".join("iptables -A OUTPUT %s -j ACCEPT" % r for r in a.egress_rules)
    sh = ("set -e; apk add --no-cache iptables ip6tables >/dev/null; "
          "iptables -A OUTPUT -o lo -j ACCEPT; iptables -A OUTPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT; "
          "%s; iptables -A OUTPUT -j REJECT; "
          "ip6tables -A OUTPUT -o lo -j ACCEPT 2>/dev/null || true; ip6tables -A OUTPUT -j REJECT 2>/dev/null || true; "
          "iptables -S OUTPUT; echo LOCKED" % rules)
    return dict(name="lockdown", image=a.lockdown_image, command=["sh", "-c", sh],
                securityContext=dict(runAsUser=0, capabilities=dict(drop=["ALL"], add=["NET_ADMIN", "NET_RAW"])))


def job_manifest(a, t, name, cm):
    envs = [dict(name=k, value=str(v)) for k, v in (
        ("S12_ENDPOINT", a.endpoint), ("S12_MODEL", a.model), ("S12_CTX", a.ctx), ("S12_MAX_OUT", a.max_out),
        ("S12_AGENT_TIMEOUT", a.agent_timeout), ("S12_WIRE_API", a.wire_api), ("S12_REASONING", a.reasoning))]
    envs.append(dict(name="S12_API_KEY", valueFrom=dict(secretKeyRef=dict(name=a.key_secret, key="key", optional=True))))
    locked = a.egress == "locked"
    if locked: envs.append(dict(name="S12_SKIP_EVAL", value="1"))  # graded afterwards in a clean pod, see eval_manifest
    tools = ("set -e; curl -fsSL --retry 5 -o /tools/codex.tgz %s; echo '%s  /tools/codex.tgz' | sha256sum -c -; "
             "tar -xzf /tools/codex.tgz -C /tools; mv /tools/codex-x86_64-unknown-linux-musl /tools/codex; chmod +x /tools/codex; rm /tools/codex.tgz"
             % (CODEX_URL, CODEX_SHA256))
    return dict(apiVersion="batch/v1", kind="Job", metadata=dict(name=name, namespace=a.namespace, labels=dict(app="s12-task")),
        spec=dict(backoffLimit=0, activeDeadlineSeconds=a.agent_timeout + a.eval_timeout + 900, ttlSecondsAfterFinished=3600,
            template=dict(metadata=dict(labels=dict(app="s12-task")), spec=dict(
                restartPolicy="Never", automountServiceAccountToken=False, enableServiceLinks=False,
                nodeSelector={"workload": "s12-sandbox"},
                tolerations=[dict(key="s12-sandbox", operator="Equal", value="true", effect="NoSchedule")],
                initContainers=[dict(name="tools", image="curlimages/curl:8.11.1", command=["sh", "-c", tools],
                                     volumeMounts=[dict(name="tools", mountPath="/tools")])] + ([lockdown_container(a)] if locked else []),
                containers=[dict(name="agent", image=t["image"], command=["bash", "/task/agent-run.sh"], env=envs,
                                 resources=dict(requests=dict(cpu=a.cpu, memory="4Gi"), limits=dict(memory="12Gi")),
                                 volumeMounts=[dict(name="task", mountPath="/task"), dict(name="tools", mountPath="/tools")])],
                volumes=[dict(name="task", configMap=dict(name=cm)), dict(name="tools", emptyDir={})]))))


def codex_model_catalog():
    """Codex only exposes its tools for models it knows, so the model under test gets an entry: Codex's own entry for
    CODEX_BASE_MODEL with the fields in codex-model-overrides.json changed. The list is downloaded once into a local,
    git-ignored file and checked against a pinned SHA-256."""
    cache = os.path.join(HERE, ".codex-models-%s.json" % CODEX_VERSION)
    if not os.path.exists(cache):
        import hashlib, urllib.request
        with urllib.request.urlopen(CODEX_MODELS_URL, timeout=60) as r:  # nosec B310 - fixed https URL
            data = r.read()
        if hashlib.sha256(data).hexdigest() != CODEX_MODELS_SHA256:
            sys.exit("Codex model list: checksum mismatch for %s" % CODEX_MODELS_URL)
        with open(cache, "wb") as f:
            f.write(data)
    with open(cache, encoding="utf-8") as f:
        entry = next(m for m in json.load(f)["models"] if m["slug"] == CODEX_BASE_MODEL)
    with open(os.path.join(HERE, "codex-model-overrides.json"), encoding="utf-8") as f:
        entry.update(json.load(f)["overrides"])
    return {"models": [entry]}


def configmap(a, t, name):
    run_sh = open(os.path.join(HERE, "agent-run.sh"), encoding="utf-8").read()
    cat = codex_model_catalog()
    m = cat["models"][0]; m.update(slug=a.model, display_name="S12 model (%s)" % a.model, context_window=a.ctx, max_context_window=a.ctx)
    # "freeform" sends apply_patch as a custom tool with a grammar. vLLM's /v1/responses rejects it
    # (HTTP 400 "Custom tools with a grammar format are not supported"). "none" drops the tool; Codex still runs apply_patch
    # when the model calls it through the shell.
    m["apply_patch_tool_type"] = None if a.apply_patch_tool == "none" else a.apply_patch_tool
    return dict(apiVersion="v1", kind="ConfigMap", metadata=dict(name=name, namespace=a.namespace, labels=dict(app="s12-task")),
                data={"prompt.txt": PROMPT.format(problem=t["problem_statement"], net_rule=NET_RULE if a.egress == "locked" else ""),
                      "eval.sh": t["eval_script"], "agent-run.sh": run_sh,
                      "models.json": json.dumps(cat)})


def eval_objects(a, t, name, patch):
    """Grading pod for egress=locked: a fresh container of the task image (so nothing the agent left behind counts), the
    agent's patch applied to the clean checkout, then the dataset's eval script. It has normal network access because the
    eval scripts run `pip install -e .`. This is how the official SWE-bench harness grades: patch in, clean container."""
    sh = ("cd /testbed && git config --global --add safe.directory /testbed && "
          "git apply --whitespace=nowarn /task/model.patch && echo '%sEVAL patch applied' || { echo '%sEVAL patch did not apply'; exit 3; }; "
          "echo \"%sphase: eval $(date -u +%%s)\"; echo '%sEVAL LOG BEGIN'; bash /task/eval.sh 2>&1; echo '%sEVAL LOG END'; "
          "echo \"%sphase: done $(date -u +%%s)\"" % ((MARK,) * 6))
    cm = dict(apiVersion="v1", kind="ConfigMap", metadata=dict(name=name, namespace=a.namespace, labels=dict(app="s12-eval")),
              data={"model.patch": patch, "eval.sh": t["eval_script"]})
    job = dict(apiVersion="batch/v1", kind="Job", metadata=dict(name=name, namespace=a.namespace, labels=dict(app="s12-eval")),
        spec=dict(backoffLimit=0, activeDeadlineSeconds=a.eval_timeout + 600, ttlSecondsAfterFinished=3600,
            template=dict(metadata=dict(labels=dict(app="s12-eval")), spec=dict(
                restartPolicy="Never", automountServiceAccountToken=False, enableServiceLinks=False,
                nodeSelector={"workload": "s12-sandbox"},
                tolerations=[dict(key="s12-sandbox", operator="Equal", value="true", effect="NoSchedule")],
                containers=[dict(name="eval", image=t["image"], command=["bash", "-c", sh],
                                 resources=dict(requests=dict(cpu="1", memory="4Gi"), limits=dict(memory="12Gi")),
                                 volumeMounts=[dict(name="task", mountPath="/task")])],
                volumes=[dict(name="task", configMap=dict(name=name))]))))
    return cm, job


def apply(obj):
    rc, out, err = kubectl(["apply", "-f", "-"], stdin=json.dumps(obj))
    if rc: raise RuntimeError("kubectl apply failed: " + err.strip()[:300])


def wait_job(a, name, deadline):
    while time.time() < deadline:
        rc, out, _ = kubectl(["-n", a.namespace, "get", "job", name, "-o", "json"])
        if rc == 0:
            st = json.loads(out).get("status", {})
            if st.get("succeeded"): return "succeeded"
            if st.get("failed"): return "failed"
        time.sleep(a.poll_seconds)   # pause between Job status checks; the loop ends at `deadline`
    return "timeout"


def parse_codex(jsonl):
    """Turns, tool calls and token usage from `codex exec --json` events. Unknown events are counted, not fatal."""
    turns = cmds = net = 0; use = dict(input=0, cached=0, output=0, reasoning=0); errors = []; failed = False
    for line in jsonl.splitlines():
        try: e = json.loads(line)
        except Exception: continue
        ty = e.get("type", "")
        if ty == "turn.completed":
            turns += 1; u = e.get("usage") or {}
            use["input"] += u.get("input_tokens", 0); use["cached"] += u.get("cached_input_tokens", 0)
            use["output"] += u.get("output_tokens", 0); use["reasoning"] += u.get("reasoning_output_tokens", 0)
        elif ty in ("item.completed", "item.started") and (e.get("item") or {}).get("type") == "command_execution" and ty == "item.completed":
            cmds += 1; net += bool(NET_CMD.search((e.get("item") or {}).get("command") or ""))
        elif ty in ("error", "turn.failed"):
            errors.append(json.dumps(e)[:300]); failed = failed or ty == "turn.failed"
    return dict(turns=turns, commands=cmds, network_commands=net, tokens=use, errors=errors[:5], failed=failed)


def parse_rollout_tokens(line):
    """Codex prints usage only when a turn completes, so a turn cut off by the time limit or a failure records none.
    agent-run.sh saves the last `token_count` line of Codex's own session log (tokens.json); this reads it.
    Line format follows Codex CLI's session log; returns None if a line does not match."""
    try:
        u = json.loads(line)["payload"]["info"]["total_token_usage"]
        return dict(input=u.get("input_tokens", 0), cached=u.get("cached_input_tokens", 0), output=u.get("output_tokens", 0), reasoning=u.get("reasoning_output_tokens", 0))
    except Exception:
        return None


def read_artifacts(logs):
    """Files that agent-run.sh printed into the pod log, as {name: text}.

    The pod log is untrusted input: the pod runs commands chosen by the model and the tests of the repository under
    test, and either can print a line that looks like a file marker. Only the expected file names are accepted, so a
    name from the log can never point outside the attempt directory, and the decompressed size is capped."""
    files = {}
    for line in logs.splitlines():
        if not line.startswith(MARK + "FILE "): continue
        parts = line.split(" ", 4)
        if len(parts) != 5 or parts[3] not in ARTIFACT_FILES: continue
        fn, blob = parts[3], parts[4]
        try:
            d = zlib.decompressobj(16 + zlib.MAX_WBITS)   # gzip container
            raw = d.decompress(base64.b64decode(blob), ARTIFACT_MAX_BYTES)
            if d.unconsumed_tail: raise ValueError("larger than %d bytes" % ARTIFACT_MAX_BYTES)
            files[fn] = raw.decode("utf-8", "replace")
        except Exception as e: files[fn] = "decode error: %r" % e
    return files


def attempt_path(adir, name):
    """Path of a file inside the attempt directory. Refuses a name that would resolve to somewhere else."""
    root = os.path.realpath(adir); path = os.path.realpath(os.path.join(root, name))
    if os.path.dirname(path) != root: raise ValueError("refusing to write outside %s: %r" % (adir, name))
    return path


def run_attempt(a, t, attempt, ts, outdir):
    iid = t["instance_id"]; name = k8s_name(iid, attempt, ts); adir = os.path.join(outdir, iid, "attempt-%d" % attempt)
    os.makedirs(adir, exist_ok=True); t0 = time.time()
    res = dict(instance_id=iid, attempt=attempt, job=name, resolved=False, status="error")
    try:
        apply(configmap(a, t, name)); apply(job_manifest(a, t, name, name))
        log("[S12] %s attempt %d: started job %s" % (iid, attempt, name))
        res["job_status"] = wait_job(a, name, t0 + a.agent_timeout + a.eval_timeout + 1200)
        rc, logs, err = kubectl(["-n", a.namespace, "logs", "job/" + name, "-c", "agent"], timeout=300)
        if rc: logs = ""; res["note"] = "no logs: " + err.strip()[:200]
        files = read_artifacts(logs)
        evlog = logs.split(MARK + "EVAL LOG BEGIN", 1)[-1].split(MARK + "EVAL LOG END", 1)[0] if MARK + "EVAL LOG BEGIN" in logs else ""
        for fn, body in files.items(): open(attempt_path(adir, fn), "w", encoding="utf-8").write(body)
        open(os.path.join(adir, "eval.log"), "w", encoding="utf-8").write(evlog)
        open(os.path.join(adir, "job.log"), "w", encoding="utf-8").write(re.sub(r"^>>>>> S12 FILE .*$", "[file omitted]", logs, flags=re.M))
        phases = {m.group(1): int(m.group(2)) for m in re.finditer(r"^>>>>> S12 phase: (\w+) (\d+)$", logs, re.M)}
        agent_rc = re.search(r"^>>>>> S12 agent_exit: (\d+)$", logs, re.M)
        res.update(agent_exit=int(agent_rc.group(1)) if agent_rc else None,
                   patch_bytes=len(files.get("model.patch", "")), codex=parse_codex(files.get("agent.jsonl", "")),
                   agent_s=(phases["patch"] - phases["agent"]) if {"agent", "patch"} <= phases.keys() else None,
                   eval_s=(phases["done"] - phases["eval"]) if {"eval", "done"} <= phases.keys() else None)
        cx = res["codex"]
        if not cx["tokens"]["input"]:  # no completed turn: take the usage from Codex's session log, else say so
            tk = parse_rollout_tokens(files.get("tokens.json", "").strip().splitlines()[-1]) if files.get("tokens.json", "").strip() else None
            if tk: cx["tokens"] = tk; cx["tokens_from"] = "session log"
            else: cx["tokens_missing"] = True
        if res["agent_exit"] == 124: res["note"] = "agent hit the %d s time limit" % a.agent_timeout
        elif cx["failed"] and not res.get("note"): res["note"] = "the agent's turn failed: " + (cx["errors"][-1] if cx["errors"] else "unknown")[:160]
        patch = files.get("model.patch", "")
        if a.egress == "locked" and patch.strip():
            en = name[:61].rstrip("-") + "-e"; t1 = time.time()
            try:
                cm, job = eval_objects(a, t, en, patch); apply(cm); apply(job)
                res["eval_job_status"] = wait_job(a, en, t1 + a.eval_timeout + 900)
                rc, elogs, err = kubectl(["-n", a.namespace, "logs", "job/" + en, "-c", "eval"], timeout=300)
                if rc: elogs = ""; res["note"] = "no eval logs: " + err.strip()[:200]
                open(os.path.join(adir, "eval-job.log"), "w", encoding="utf-8").write(elogs)
                evlog = elogs.split(MARK + "EVAL LOG BEGIN", 1)[-1].split(MARK + "EVAL LOG END", 1)[0] if MARK + "EVAL LOG BEGIN" in elogs else ""
                open(os.path.join(adir, "eval.log"), "w", encoding="utf-8").write(evlog)
                ph = {m.group(1): int(m.group(2)) for m in re.finditer(r"^>>>>> S12 phase: (\w+) (\d+)$", elogs, re.M)}
                res["eval_s"] = (ph["done"] - ph["eval"]) if {"eval", "done"} <= ph.keys() else None
                if MARK + "EVAL patch did not apply" in elogs: res["note"] = "the patch did not apply to a clean checkout"
            finally:
                if not a.keep_jobs: kubectl(["-n", a.namespace, "delete", "job,configmap", en, "--ignore-not-found", "--wait=false"])
        if evlog and patch.strip():
            ts_ = make_test_spec(t); lp = os.path.join(adir, "eval.log")
            rep = get_eval_report(ts_, dict(instance_id=iid, model_name_or_path=a.model, model_patch=patch), lp, include_tests_status=True)[iid]
            res["resolved"] = bool(rep.get("resolved")); res["grading"] = rep; res["status"] = "graded"
        elif not patch.strip():
            res["status"] = "no patch"; res.setdefault("note", "the agent made no change")
        else:
            res["status"] = "no eval log"
    except Exception as e:
        res["note"] = repr(e)[:300]
    finally:
        res["wall_s"] = round(time.time() - t0, 1)
        json.dump(res, open(os.path.join(adir, "result.json"), "w", encoding="utf-8"), indent=1, default=str)
        if not a.keep_jobs:
            kubectl(["-n", a.namespace, "delete", "job,configmap", name, "--ignore-not-found", "--wait=false"])
    log("[S12] %s attempt %d: %s%s (%.0f s, %s tokens out)" % (iid, attempt, "RESOLVED" if res["resolved"] else res["status"].upper(),
        "" if res["resolved"] else (" - " + res.get("note", "")) if res.get("note") else "", res["wall_s"], (res.get("codex") or {}).get("tokens", {}).get("output", "?")))
    return res


def run_task(a, t, ts, outdir):
    attempts = []
    for n in range(1, a.attempts + 1):
        r = run_attempt(a, t, n, ts, outdir); attempts.append(r)
        if r["resolved"]: break
    return dict(instance_id=t["instance_id"], repo=t["repo"], difficulty=t["difficulty"], attempts=attempts,
                pass_first=attempts[0]["resolved"], pass_any=any(x["resolved"] for x in attempts))


def tok(res, k): return sum(((x.get("codex") or {}).get("tokens") or {}).get(k, 0) for r in res for x in r["attempts"])


def build_report(a, R, ts):
    d = rl.Doc(); res = R["tasks"]; n = len(res)
    p1 = sum(r["pass_first"] for r in res); pa = sum(r["pass_any"] for r in res)
    allx = [x for r in res for x in r["attempts"]]; nat = len(allx)
    lim = sum(x.get("agent_exit") == 124 for x in allx); limp = sum(x.get("agent_exit") == 124 and x.get("patch_bytes", 0) > 0 for x in allx)
    nomiss = sum(bool((x.get("codex") or {}).get("tokens_missing")) for x in allx)
    d.h(1, "S12 coding-agent harness: run %s" % ts)
    d.quote(a.target_label)
    if a.stand_in: d.quote("Stand-in model, NOT Ergo. These pass rates say nothing about Ergo's quality.")
    d.box("Findings", [
        "Resolved on the first try: %d of %d (%.0f%%)." % (p1, n, 100.0 * p1 / n if n else 0),
        "Resolved within %d attempts: %d of %d (%.0f%%)." % (a.attempts, pa, n, 100.0 * pa / n if n else 0),
        "Tokens: %s input (%s cached), %s output, over %d attempts." % (f"{tok(res,'input'):,}", f"{tok(res,'cached'):,}", f"{tok(res,'output'):,}", sum(len(r["attempts"]) for r in res)),
        "Wall time: %.1f min with %d tasks in parallel." % (R["wall_s"] / 60, a.parallel)]
        + (["WARNING: %d of %d attempts stopped at the %d s agent time limit (%d of them had made a patch). Their commands are counted, but a time-limited run may not have finished its work."
            % (lim, nat, a.agent_timeout, limp)] if lim else [])
        + (["%d attempts have no token count (turn cut off, no usage in the session log); the token totals above are low by that much." % nomiss] if nomiss else []))
    d.h(2, "Run details")
    d.table(["Setting", "Value"], [("Model", a.model), ("Endpoint (from the pods)", a.endpoint), ("Coding tool", "Codex CLI %s (`codex exec --json`, wire API %s, reasoning %s)" % (CODEX_VERSION, a.wire_api, a.reasoning)),
        ("Context / max output", "%s / %s tokens" % (f"{a.ctx:,}", f"{a.max_out:,}")), ("Agent time limit", "%d s per attempt" % a.agent_timeout),
        ("Attempts", "up to %d (retry only if not resolved)" % a.attempts), ("Tasks", "%d from SWE-bench Verified @ %s" % (n, R["dataset_revision"][:12])),
        ("Internet access for the agent", "blocked except: %s; graded in a separate clean pod" % ("; ".join(a.egress_rules)) if a.egress == "locked"
            else "OPEN: the agent could look up the upstream fix. Not a valid benchmark score."),
        ("Commands that tried to use the internet", "%d in %d of %d attempts" % (
            sum((x.get("codex") or {}).get("network_commands", 0) for r in res for x in r["attempts"]),
            sum(1 for r in res for x in r["attempts"] if (x.get("codex") or {}).get("network_commands", 0)), sum(len(r["attempts"]) for r in res))),
        ("Done rule", "all FAIL_TO_PASS pass and all PASS_TO_PASS still pass (swebench grader)"), ("Start / end (UTC)", "%s / %s" % (R["start"], R["end"]))])
    d.h(2, "Results by task")
    rows = []
    for r in res:
        last = r["attempts"][-1]; c = last.get("codex") or {}; tk = c.get("tokens") or {}
        rows.append((r["instance_id"], r["difficulty"], "PASS" if r["pass_first"] else ("PASS (retry)" if r["pass_any"] else "FAIL"),
                     len(r["attempts"]), c.get("turns", "-"), c.get("commands", "-"), f"{tk.get('input', 0):,}", f"{tk.get('output', 0):,}",
                     last.get("agent_s", "-"), last.get("note", "") if not r["pass_any"] else ""))
    d.table(["Task", "Difficulty", "Verdict", "Attempts", "Turns", "Commands", "Tokens in", "Tokens out", "Agent s", "Why not"], rows)
    by = {}
    for r in res: by.setdefault(r["difficulty"], []).append(r)
    d.h(2, "By difficulty")
    d.table(["Difficulty", "Tasks", "First try", "With retry"], [(k, len(v), sum(x["pass_first"] for x in v), sum(x["pass_any"] for x in v)) for k, v in sorted(by.items())])
    d.h(2, "Files")
    d.ul(["Per-attempt artifacts (agent transcript, patch, eval log, grading): `reports/s12-%s/<task>/attempt-N/`" % ts, "Raw numbers: `reports/s12-%s.json`" % ts])
    return d


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--endpoint", default=env("S12_ENDPOINT", "http://ergo-gpu-llm.ergo-demo.svc.cluster.local"), help="model base URL as the pods see it, no /v1 [S12_ENDPOINT]")
    p.add_argument("--model", default=env("S12_MODEL", "ergo"), help="[S12_MODEL]")
    p.add_argument("--key-secret", default=env("S12_KEY_SECRET", "none"), help="Secret (key 'key') with the endpoint's bearer token; missing = no token [S12_KEY_SECRET]")
    p.add_argument("--namespace", default=env("S12_NAMESPACE", "s12"))
    p.add_argument("--tasks", default=env("S12_TASKS", os.path.join(HERE, "tasks.json")))
    p.add_argument("--only", default=env("S12_ONLY", ""), help="comma list of instance ids")
    p.add_argument("--limit", type=int, default=int(env("S12_LIMIT", "0")), help="first N tasks; 0 = all")
    p.add_argument("--attempts", type=int, default=int(env("S12_ATTEMPTS", "2")))
    p.add_argument("--parallel", type=int, default=int(env("S12_PARALLEL", "3")))
    p.add_argument("--ctx", type=int, default=int(env("S12_CTX", "131072")), help="must match the server's max context [S12_CTX]")
    p.add_argument("--max-out", type=int, default=int(env("S12_MAX_OUT", "32768")))
    p.add_argument("--agent-timeout", type=int, default=int(env("S12_AGENT_TIMEOUT", "1800")))
    p.add_argument("--poll-seconds", type=float, default=float(env("S12_POLL_SECONDS", "10")), help="pause between Job status checks [S12_POLL_SECONDS]")
    p.add_argument("--eval-timeout", type=int, default=int(env("S12_EVAL_TIMEOUT", "1800")))
    p.add_argument("--wire-api", default=env("S12_WIRE_API", "responses"), choices=("responses", "chat"))
    p.add_argument("--apply-patch-tool", default=env("S12_APPLY_PATCH_TOOL", "none"), choices=("freeform", "none"),
                   help="none (direct to vLLM) or freeform (only for endpoints that accept grammar-format tools) [S12_APPLY_PATCH_TOOL]")
    p.add_argument("--reasoning", default=env("S12_REASONING", "medium"), choices=("low", "medium", "high"))
    p.add_argument("--cpu", default=env("S12_CPU", "1500m"), help="CPU request per task pod")
    p.add_argument("--target-label", default=env("TARGET_LABEL", "Ergo on vLLM"))
    p.add_argument("--stand-in", type=int, default=int(env("STAND_IN", "0")))
    p.add_argument("--egress", default=env("S12_EGRESS", "locked"), choices=("locked", "open"),
                   help="locked (default): the agent pod reaches private networks only, so it cannot look up the upstream fix, and the "
                        "patch is graded in a separate clean pod. open: the agent has internet access and is graded in its own pod "
                        "(how runs before 2026-12-12 18:30 UTC worked; their scores are not valid benchmark results) [S12_EGRESS]")
    p.add_argument("--allow-cidrs", default=env("S12_ALLOW_CIDRS", "auto"),
                   help="what the locked agent pod may reach. auto (default): only the model endpoint's Service and cluster DNS. "
                        "Or a comma list of CIDRs, e.g. 10.0.0.0/8,172.16.0.0/12,192.168.0.0/16 for all private networks")
    p.add_argument("--lockdown-image", default=env("S12_LOCKDOWN_IMAGE", "public.ecr.aws/docker/library/alpine:3.20"))
    p.add_argument("--keep-jobs", action="store_true", help="leave Jobs and ConfigMaps in the cluster for debugging")
    p.add_argument("--out-dir", default=env("OUT_DIR", os.path.join(HERE, "..", "..", "reports")))
    a = p.parse_args()
    doc = json.load(open(a.tasks, encoding="utf-8")); tasks = doc["tasks"]
    bad = [t.get("instance_id") for t in tasks if not _TASK_ID.fullmatch(str(t.get("instance_id") or ""))]
    if bad: sys.exit("Task ids must be plain names (letters, digits, _ . -); refusing: %r" % bad[:5])
    if a.only: want = set(x.strip() for x in a.only.split(",") if x.strip()); tasks = [t for t in tasks if t["instance_id"] in want]
    if a.limit: tasks = tasks[:a.limit]
    if not tasks: sys.exit("No tasks selected.")
    a.egress_rules = egress_rules(a) if a.egress == "locked" else []
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"); outdir = os.path.join(a.out_dir, "s12-" + ts); os.makedirs(outdir, exist_ok=True)
    start = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"); t0 = time.time()
    log("[S12] %d tasks, %d in parallel, up to %d attempts each; model %s at %s; agent internet access: %s" % (
        len(tasks), a.parallel, a.attempts, a.model, a.endpoint, "blocked" if a.egress == "locked" else "OPEN"))
    with ThreadPoolExecutor(max_workers=a.parallel) as ex:
        res = list(ex.map(lambda t: run_task(a, t, ts, outdir), tasks))
    R = dict(ts=ts, start=start, end=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"), wall_s=time.time() - t0,
             dataset=doc.get("source"), dataset_revision=doc.get("revision", ""), config=vars(a), codex_version=CODEX_VERSION, tasks=res,
             pass_first=sum(r["pass_first"] for r in res), pass_any=sum(r["pass_any"] for r in res), n=len(res))
    base = os.path.join(a.out_dir, "s12-%s" % ts)
    json.dump(R, open(base + ".json", "w", encoding="utf-8"), indent=1, default=str)
    d = build_report(a, R, ts)
    open(base + ".md", "w", encoding="utf-8").write(rl.to_md(d)); open(base + ".html", "w", encoding="utf-8").write(rl.to_html(d, "S12 run " + ts))
    log("[S12] first try %d/%d, with retry %d/%d" % (R["pass_first"], R["n"], R["pass_any"], R["n"]))
    log("report:", os.path.abspath(base + ".md")); log("html:", os.path.abspath(base + ".html"))


if __name__ == "__main__":
    main()
