#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
# Run the tested GPU-day sequence against real Ergo, in order, with stop rules. These are the commands and limits that
# worked on the reference configuration (p6-b200.48xlarge), so a rerun does not rediscover them. See cookbook/07-test-it.md.
# Usage: scripts/gpu-day.sh --account <12-digit-id> [--profile <name>] [--from STEP | --only STEP[,STEP]]
#                           [--node-hourly-usd N] [--parallel 12] [--ready-timeout-min 120] [--reset-device-plugin] [--dry-run]
# Steps, in order:
#   wait       wait until the vLLM pod is Ready. Warns (and notifies on macOS) once the GPU node is 60 min old and vLLM
#              is still not Ready, and prints the last error. Gives up after --ready-timeout-min.
#   smoke      one chat completion through a port-forward on 127.0.0.1
#   scenarios  the serving scenarios, with token limits sized for a model that thinks before it answers
#   ladder     S7 context ladder up to the served context
#   canary     S12 on 2 tasks, direct to vLLM, agent network locked. Stops the sequence if neither is resolved.
#   s12        S12 on all 24 tasks, same settings
# Before this: scripts/gpu-nodegroup.sh arm (or scale 1 + serve) and scripts/coding-agent-infra.sh up. --parallel 12 needs 3 sandbox nodes.
# --dry-run prints every command and runs nothing. --node-hourly-usd (or NODE_HOURLY_USD) turns on the cost figures.
# --reset-device-plugin restarts the NVIDIA device plugin when the node offers fewer than 8 GPUs after a vLLM crash.
# Nothing is exposed: the port-forward binds to 127.0.0.1 and is closed when the script exits.
# Cost: this only runs tests; the Capacity Block is already paid. Logs go to reports/logs/gpu-day-<UTC>/.
# shellcheck source=common.sh
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"

USAGE="scripts/gpu-day.sh --account <12-digit-id> [--profile <name>] [--from STEP | --only STEP[,STEP]] [--node-hourly-usd N] [--parallel 12] [--ready-timeout-min 120] [--reset-device-plugin] [--dry-run]
Steps: wait smoke scenarios ladder canary s12"
STEPS="wait smoke scenarios ladder canary s12"
ACCOUNT_ID=""; DRY_RUN=0; FROM=""; ONLY=""; PRICE="${NODE_HOURLY_USD:-}"
PARALLEL=12; READY_TIMEOUT_MIN=120; WARN_AFTER_MIN=60; RESET_PLUGIN=0; SERVER_CTX="${SERVER_CTX:-131072}"
while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help) echo "Usage: $USAGE"; exit 0 ;;
    --account) ACCOUNT_ID="${2:-}"; shift 2 ;;
    --profile) export AWS_PROFILE="${2:-}"; shift 2 ;;
    --from) FROM="${2:-}"; shift 2 ;;
    --only) ONLY="${2:-}"; shift 2 ;;
    --node-hourly-usd) PRICE="${2:-}"; shift 2 ;;
    --parallel) PARALLEL="${2:-}"; shift 2 ;;
    --ready-timeout-min) READY_TIMEOUT_MIN="${2:-}"; shift 2 ;;
    --reset-device-plugin) RESET_PLUGIN=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    *) usage_error "unknown option: $1" ;;
  esac
done
for s in $FROM ${ONLY//,/ }; do
  case " $STEPS " in *" $s "*) ;; *) usage_error "unknown step: $s" ;; esac
done
[ -z "$FROM" ] || [ -z "$ONLY" ] || usage_error "use --from or --only, not both"
if [ "$DRY_RUN" != "1" ]; then
  [[ "$ACCOUNT_ID" =~ ^[0-9]{12}$ ]] || usage_error "--account <12-digit-id> is required"
  for t in aws kubectl curl python3; do need "$t"; done
  check_account
fi

REL="$GPU_RELEASE"
SELECTOR="app=${REL}-llm"
IN_CLUSTER="http://${REL}-llm.${NAMESPACE}.svc.cluster.local"
LABEL="Ergo on $GPU_INSTANCE_TYPE (vLLM)"
PORT="${LOCAL_PORT:-18000}"
LOGDIR="$ROOT/reports/logs/gpu-day-$(date -u +%Y%m%dT%H%M%SZ)"
PRICE_ARGS=""; [ -z "$PRICE" ] || PRICE_ARGS="--node-hourly-usd $PRICE"
# The S12 settings that gave the valid score: direct to vLLM, no apply_patch tool, agent network locked (the runner's default).
S12_ARGS="--endpoint $IN_CLUSTER --model ergo --key-secret none --apply-patch-tool none --ctx $SERVER_CTX --stand-in 0"
PF_PID=""
trap 'if [ -n "$PF_PID" ]; then kill "$PF_PID" 2>/dev/null || true; fi' EXIT

say() { echo "[gpu-day $(date -u +%H:%MZ)] $*"; }
notify() { if command -v osascript >/dev/null 2>&1; then osascript -e "display notification \"$1\" with title \"Ergo GPU day\"" >/dev/null 2>&1 || true; fi; }
wanted() {
  if [ -n "$ONLY" ]; then case ",$ONLY," in *",$1,"*) return 0 ;; *) return 1 ;; esac; fi
  [ -z "$FROM" ] && return 0
  local seen=0 s
  for s in $STEPS; do [ "$s" = "$FROM" ] && seen=1; [ "$s" = "$1" ] && break; done
  [ "$seen" = "1" ]
}
# Print the command; run it unless --dry-run. Output also goes to the step's log file.
run_logged() {
  local log="$LOGDIR/$1.log"; shift
  echo "+ $*"
  [ "$DRY_RUN" = "1" ] && return 0
  mkdir -p "$LOGDIR"
  "$@" 2>&1 | tee "$log"
  return "${PIPESTATUS[0]}"
}
pf_start() {
  [ -n "$PF_PID" ] && return 0
  kubectl -n "$NAMESPACE" port-forward --address 127.0.0.1 "svc/${REL}-llm" "$PORT:80" >/dev/null 2>&1 &
  PF_PID=$!
  for _ in $(seq 1 30); do curl -sf -m 3 "http://127.0.0.1:$PORT/health" >/dev/null && return 0; sleep 1; done
  echo "port-forward to svc/${REL}-llm did not answer on 127.0.0.1:$PORT" >&2; return 1
}
node_age_min() {   # minutes since the GPU node joined; empty if there is no GPU node
  local ts; ts="$(kubectl get nodes -l workload=accelerator -o jsonpath='{.items[0].metadata.creationTimestamp}' 2>/dev/null || true)"
  [ -n "$ts" ] || return 0
  python3 -c "import sys,datetime as d; t=d.datetime.fromisoformat(sys.argv[1].replace('Z','+00:00')); print(int((d.datetime.now(d.timezone.utc)-t).total_seconds()//60))" "$ts"
}

step_wait() {
  say "wait: until deploy/${REL}-llm is Ready (gives up after $READY_TIMEOUT_MIN min)"
  echo "+ kubectl -n $NAMESPACE get deploy/${REL}-llm -o jsonpath='{.status.readyReplicas}'    (every 60 s)"
  [ "$DRY_RUN" = "1" ] && return 0
  local start warned=0 ready age gpus pod restarts waited
  start="$(date +%s)"
  while :; do
    ready="$(kubectl -n "$NAMESPACE" get "deploy/${REL}-llm" -o jsonpath='{.status.readyReplicas}' 2>/dev/null || true)"
    if [ "${ready:-0}" -ge 1 ] 2>/dev/null; then say "vLLM is Ready"; notify "vLLM is Ready"; return 0; fi
    age="$(node_age_min)"
    if [ -z "$age" ]; then
      say "the GPU node has not joined yet (scripts/gpu-nodegroup.sh status shows the block and the node group)"
    else
      gpus="$(kubectl get nodes -l workload=accelerator -o jsonpath='{.items[0].status.allocatable.nvidia\.com/gpu}' 2>/dev/null || true)"
      pod="$(kubectl -n "$NAMESPACE" get pods -l "$SELECTOR" --sort-by=.metadata.creationTimestamp -o name 2>/dev/null | tail -1)"
      restarts="$(kubectl -n "$NAMESPACE" get "$pod" -o jsonpath='{.status.containerStatuses[0].restartCount}' 2>/dev/null || true)"
      say "not Ready: node is $age min old, offers ${gpus:-0} GPUs, pod ${pod:-none}, ${restarts:-0} restarts"
      if [ "${gpus:-0}" != "8" ] && [ "${gpus:-0}" != "0" ]; then
        # After a vLLM crash the device plugin can mark healthy GPUs unhealthy (NVIDIA Xid 94); the pod then stays Pending.
        if [ "$RESET_PLUGIN" = "1" ]; then
          say "fewer than 8 GPUs offered: restarting the NVIDIA device plugin"
          kubectl -n kube-system delete pod -l name=nvidia-device-plugin-ds || true
        else
          say "fewer than 8 GPUs offered. Fix: kubectl -n kube-system delete pod -l name=nvidia-device-plugin-ds   (or rerun with --reset-device-plugin)"
        fi
      fi
      if [ "$age" -ge "$WARN_AFTER_MIN" ] && [ "$warned" = "0" ]; then
        warned=1
        say "WARNING: vLLM is not Ready $age min after the node joined. This usually means a crash loop. Last lines of the previous start:"
        kubectl -n "$NAMESPACE" logs "$pod" -c server --previous --tail=8 2>/dev/null || kubectl -n "$NAMESPACE" logs "$pod" --all-containers --tail=8 2>/dev/null || true
        notify "vLLM is NOT Ready $age min after the GPU node joined"
      fi
    fi
    waited=$(( ( $(date +%s) - start ) / 60 ))
    if [ "$waited" -ge "$READY_TIMEOUT_MIN" ]; then say "gave up after $waited min"; notify "vLLM still not Ready; gpu-day.sh gave up"; return 1; fi
    sleep 60
  done
}

step_smoke() {
  say "smoke: one chat completion"
  echo "+ POST http://127.0.0.1:$PORT/v1/chat/completions   (model ergo, max_tokens 1024, through a port-forward)"
  [ "$DRY_RUN" = "1" ] && return 0
  pf_start
  mkdir -p "$LOGDIR"
  python3 - "http://127.0.0.1:$PORT" <<'PY' 2>&1 | tee "$LOGDIR/smoke.log"
import json, sys, time, urllib.request
body = {"model": "ergo", "max_tokens": 1024, "messages": [{"role": "user", "content": "What is 17 times 23? Answer in one sentence."}]}
t0 = time.time()
req = urllib.request.Request(sys.argv[1] + "/v1/chat/completions", json.dumps(body).encode(), {"Content-Type": "application/json"})
d = json.load(urllib.request.urlopen(req, timeout=300))
m = d["choices"][0]["message"]; answer = (m.get("content") or "").strip()
print("answer:", answer)
print("thinking: %d characters, returned separately" % len(m.get("reasoning") or m.get("reasoning_content") or ""))
print("tokens: %s in, %s out; %.1f s" % (d["usage"].get("prompt_tokens"), d["usage"].get("completion_tokens"), time.time() - t0))
sys.exit(0 if "391" in answer else 1)
PY
  return "${PIPESTATUS[0]}"
}

step_scenarios() {
  say "scenarios: S1-S8 and S18"
  # --check-max-tokens and --sweep-max-tokens: with the runner's built-in limits (16 to 512 tokens) Ergo spends the whole
  # limit on thinking and every tool-call check fails. Pass rules are unchanged.
  # shellcheck disable=SC2086
  run_logged scenarios env RELEASE="$REL" scripts/run-scenarios.sh --model ergo --stand-in 0 --yes $PRICE_ARGS \
    --target-label "$LABEL" --server-ctx "$SERVER_CTX" --concurrency 1,4,16,32 \
    --max-tokens 1024 --check-max-tokens 1024 --sweep-max-tokens 2048 --ladder-max-tokens 256
}

step_ladder() {
  say "ladder: S7 context ladder"
  # shellcheck disable=SC2086
  run_logged ladder env RELEASE="$REL" scripts/run-scenarios.sh --model ergo --stand-in 0 --yes --run S7 $PRICE_ARGS \
    --target-label "$LABEL, context ladder" --server-ctx "$SERVER_CTX" \
    --ctx-tokens 1000,8000,32000,64000,100000,115000 --ladder-max-tokens 2048 --ladder-reps 3
}

step_canary() {
  say "canary: S12 on 2 tasks"
  # shellcheck disable=SC2086
  run_logged canary scripts/run-coding-agent.sh $S12_ARGS --limit 2 --attempts 1 --target-label "$LABEL, direct, agent network locked (canary)" || return 1
  [ "$DRY_RUN" = "1" ] && return 0
  local first; first="$(grep -o 'first try [0-9]*/[0-9]*' "$LOGDIR/canary.log" | tail -1 | sed 's/first try //')"
  say "canary result: ${first:-unknown} resolved on the first try"
  case "$first" in 0/*|"") say "canary resolved nothing: read reports/s12-*/<task>/attempt-1/ before spending an hour on all 24"; return 1 ;; esac
}

step_s12() {
  local have need_nodes
  need_nodes=$(( (PARALLEL + 3) / 4 ))    # each task asks for 1.5 CPU; one m7i.2xlarge fits about 4
  if [ "$DRY_RUN" != "1" ]; then
    have="$(kubectl get nodes -l workload=s12-sandbox --no-headers 2>/dev/null | grep -c ' Ready' || true)"
    if [ "${have:-0}" -lt "$need_nodes" ]; then
      say "WARNING: $have sandbox node(s) Ready; --parallel $PARALLEL wants $need_nodes. Tasks will wait and can time out while Pending."
      say "         Scale the sandbox node group (cookbook/07-test-it.md) or pass a lower --parallel."
    fi
  fi
  say "s12: all 24 tasks, $PARALLEL in parallel (about 66 min on the reference configuration)"
  # shellcheck disable=SC2086
  run_logged s12 scripts/run-coding-agent.sh $S12_ARGS --parallel "$PARALLEL" --target-label "$LABEL, direct, agent network locked"
}

say "cluster $CLUSTER_NAME ($AWS_REGION), release $REL in namespace $NAMESPACE; logs in ${LOGDIR#"$ROOT"/}"
for s in $STEPS; do
  wanted "$s" || continue
  if ! "step_$s"; then
    say "STOPPED at step '$s'. Fix it, then continue with: scripts/gpu-day.sh --account <id> --from $s"
    notify "gpu-day.sh stopped at step $s"
    exit 1
  fi
done
say "done. Reports are in reports/ (scenarios-*, summary-* and s12-*). That folder is git-ignored; copy out what you want to keep."
