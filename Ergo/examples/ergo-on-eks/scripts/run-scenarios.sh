#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
# Run the quick test scenarios (list them with --list) and write reports/scenarios-<UTC>.md, .html, .json, four .svg charts and summary-<UTC>.md.
# Starts a kubectl port-forward unless --endpoint (or ENDPOINT) points at a URL you already reach.
# Needs working kubectl access (AWS credentials in your environment) for the port-forward and pod stats.
# Flags not listed below go to bench/scenarios.py (see its --help).
set -euo pipefail
# shellcheck source=common.sh
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"
need python3

# Cost opt-in: expensive scenarios are skipped unless you pass --include-expensive or --run S7,S11 (--yes skips the confirm on a real target).
USAGE="run-scenarios.sh [--list] [--include-expensive] [--run S7,S11] [--yes] [--repeats N] [--compare old.json new.json] [--node-hourly-usd X] [--endpoint URL] [--no-k8s] [--local-port N] [bench/scenarios.py flags: --model ID --concurrency 1,2,4,8 --ctx-tokens 150,900,3300 ...]"
ENDPOINT="${ENDPOINT:-}"; LOCAL_PORT="${LOCAL_PORT:-18081}"; K8S=1; ARGS=()
while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help) echo "Usage: $USAGE"; python3 bench/scenarios.py --help; exit 0 ;;
    --endpoint) ENDPOINT="$2"; shift 2 ;;
    --local-port) LOCAL_PORT="$2"; shift 2 ;;
    --no-k8s) K8S=0; shift ;;
    --list) exec python3 bench/scenarios.py --list ;;
    --compare) [ $# -ge 3 ] || { echo "Usage: run-scenarios.sh --compare old.json new.json" >&2; exit 2; }; exec python3 bench/scenarios.py --compare "$2" "$3" ;;
    *) ARGS+=("$1"); shift ;;
  esac
done

if [ -z "$ENDPOINT" ]; then
  need kubectl
  kubectl -n "$NAMESPACE" rollout status "deploy/${RELEASE}-llm" --timeout=5m
  kubectl -n "$NAMESPACE" port-forward "svc/${RELEASE}-llm" "$LOCAL_PORT:80" >/dev/null 2>&1 &
  PF=$!
  trap 'kill $PF 2>/dev/null || true' EXIT
  ENDPOINT="http://127.0.0.1:$LOCAL_PORT"
  for _ in $(seq 1 30); do curl -sf "$ENDPOINT/health" >/dev/null && break; sleep 1; done
fi
if [ "$K8S" = 1 ]; then export NAMESPACE; else unset NAMESPACE; fi
export ENDPOINT POD_SELECTOR="${POD_SELECTOR:-app=${RELEASE}-llm}"
python3 bench/scenarios.py ${ARGS[@]+"${ARGS[@]}"}
