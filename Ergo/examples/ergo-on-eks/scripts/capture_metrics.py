#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Save the GPU node's CloudWatch metrics and the cluster's Prometheus history for a time window, as files
JSON files (cw-<Metric>.json and prometheus-history.json) that you can keep or chart. Read-only.

The dashboards keep their data in the pod only, so run this before `scripts/observability.sh down` and before the GPU
node goes away. Typical use, near the end of a Capacity Block:

    kubectl -n observability port-forward --address 127.0.0.1 svc/kubecost-prometheus-server 19090:80 &
    python3 scripts/capture_metrics.py --raw <folder> --start <block start, ISO time with offset>

Needs AWS credentials (cloudwatch:GetMetricStatistics, read-only) and kubectl access to find the GPU node.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

CW_METRICS = ["CPUUtilization", "NetworkIn", "NetworkOut", "EBSReadBytes", "EBSWriteBytes", "EBSReadOps", "EBSWriteOps", "StatusCheckFailed"]
PROM_QUERIES = {
    "gpu_util_avg": "avg(DCGM_FI_DEV_GPU_UTIL_RATIO)",
    "gpu_power_total_w": "sum(DCGM_FI_DEV_BOARD_POWER_WATTS)",
    "gpu_temp_max_c": "max(DCGM_FI_DEV_GPU_TEMP_CELSIUS)",
    "gpu_mem_used_gib_avg": "avg(DCGM_FI_DEV_FB_USED_BYTES)/1073741824",
    "out_tokens_per_s": "sum(rate(vllm:generation_tokens_total[5m]))",
    "in_tokens_per_s": "sum(rate(vllm:prompt_tokens_total[5m]))",
    "requests_running": "sum(vllm:num_requests_running)",
    "kv_cache_usage": "max(vllm:kv_cache_usage_perc)",
    "preemptions_total": "sum(vllm:num_preemptions_total)",   # counter: the rise over a test = requests vLLM had to pause for lack of KV cache
    "vllm_pod_cpu_cores": 'sum(rate(container_cpu_usage_seconds_total{{namespace="{ns}",pod=~"{release}-llm.*",container="server"}}[5m]))',
    "vllm_pod_memory_gib": 'sum(container_memory_working_set_bytes{{namespace="{ns}",pod=~"{release}-llm.*",container="server"}})/1073741824',
    "gpu_node_cpu_cores_all_pods": 'sum(rate(container_cpu_usage_seconds_total{{node="{node}",container!=""}}[5m]))',
}


def run(cmd: list[str], timeout: int = 120) -> str:
    """Run kubectl or aws with an argument list (no shell). Any other program is refused. The only variable parts are the
    instance id (format-checked in main()), timestamps computed here and the integer --step."""
    prog, args = cmd[0], cmd[1:]
    if prog == "kubectl":
        p = subprocess.run(["kubectl", *args], capture_output=True, text=True, timeout=timeout)  # nosec B603 B607
    elif prog == "aws":
        p = subprocess.run(["aws", *args], capture_output=True, text=True, timeout=timeout)  # nosec B603 B607
    else:
        raise ValueError(f"program not allowed: {prog}")
    if p.returncode:
        raise RuntimeError(f"{' '.join(cmd[:4])} ...: {p.stderr.strip()[:300]}")
    return p.stdout


def gpu_node() -> tuple[str, str]:
    """(node name, EC2 instance id) of the GPU node, from its Kubernetes providerID."""
    d = json.loads(run(["kubectl", "get", "nodes", "-l", "workload=accelerator", "-o", "json"]))
    if not d["items"]:
        return "", ""
    n = d["items"][0]
    return n["metadata"]["name"], n["spec"].get("providerID", "").rsplit("/", 1)[-1]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--raw", required=True, help="folder to write the JSON files into")
    ap.add_argument("--start", required=True, help="start of the window, ISO time with offset, e.g. 2026-12-12T11:30:00+00:00")
    ap.add_argument("--end", default="", help="end of the window; default: now")
    ap.add_argument("--instance-id", default="", help="GPU instance; default: the node labelled workload=accelerator")
    ap.add_argument("--prom", default="http://127.0.0.1:19090", help="Prometheus base URL (port-forward); empty to skip")
    ap.add_argument("--namespace", default="ergo-demo")
    ap.add_argument("--release", default="ergo-gpu")
    ap.add_argument("--step", type=int, default=300, help="seconds between points")
    a = ap.parse_args()
    if a.prom and not a.prom.startswith(("http://", "https://")):
        ap.error(f"--prom must be an http:// or https:// URL, got {a.prom!r}")

    raw = Path(a.raw)
    raw.mkdir(parents=True, exist_ok=True)
    start = dt.datetime.fromisoformat(a.start)
    end = dt.datetime.fromisoformat(a.end) if a.end else dt.datetime.now(dt.timezone.utc)
    node, iid = "", a.instance_id
    try:
        node, found = gpu_node()
        iid = iid or found
    except Exception as e:  # kubectl not reachable: CloudWatch still works with --instance-id
        print(f"kubectl: {e}", file=sys.stderr)
    done = []

    if iid and not re.fullmatch(r"i-[0-9a-f]{8,17}", iid):
        ap.error(f"not an EC2 instance id: {iid!r}")
    if iid:
        for m in CW_METRICS:
            out = run(["aws", "cloudwatch", "get-metric-statistics", "--namespace", "AWS/EC2", "--metric-name", m,
                       "--dimensions", f"Name=InstanceId,Value={iid}", "--start-time", start.isoformat(), "--end-time", end.isoformat(),
                       "--period", str(a.step), "--statistics", "Average", "Sum", "Maximum", "--output", "json"])
            d = json.loads(out)
            (raw / f"cw-{m}.json").write_text(json.dumps({"Label": d.get("Label", m), "Datapoints": d.get("Datapoints", [])}))
            done.append(f"cw-{m}.json ({len(d.get('Datapoints', []))} points)")
    else:
        print("no GPU instance found and no --instance-id: CloudWatch skipped", file=sys.stderr)

    if a.prom:
        hist = {}
        for name, tmpl in PROM_QUERIES.items():
            q = tmpl.format(ns=a.namespace, release=a.release, node=node)
            url = f"{a.prom}/api/v1/query_range?" + urllib.parse.urlencode(
                {"query": q, "start": int(start.timestamp()), "end": int(end.timestamp()), "step": a.step})
            try:
                # http(s) only: the scheme of --prom is checked in main() before this loop.
                # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
                r = json.load(urllib.request.urlopen(url, timeout=60))  # nosec B310 - scheme checked above
                series = r.get("data", {}).get("result", [])
                pts = [[int(t), float(v)] for t, v in series[0]["values"]] if series else []
            except Exception as e:
                print(f"prometheus {name}: {e}", file=sys.stderr)
                pts = []
            hist[name] = {"query": q, "points": pts}
        if any(v["points"] for v in hist.values()):
            (raw / "prometheus-history.json").write_text(json.dumps(hist))
            done.append("prometheus-history.json (" + ", ".join(f"{k} {len(v['points'])}" for k, v in hist.items()) + ")")
        else:
            print("Prometheus returned nothing (is the port-forward up?): prometheus-history.json left as it was", file=sys.stderr)

    print(f"window {start.isoformat()} to {end.isoformat()}, instance {iid or 'none'}")
    for x in done:
        print(" ", x)
    return 0 if done else 1


if __name__ == "__main__":
    sys.exit(main())
