#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
# Run scenario 12 (coding-agent harness): Codex CLI fixes SWE-bench Verified tasks in sandbox Jobs on the cluster.
# Needs: scripts/coding-agent-infra.sh up (sandbox node group), working kubectl, and uv (creates bench/coding-agent/.venv).
# Writes reports/s12-<UTC>.md, .html, .json and reports/s12-<UTC>/<task>/attempt-N/ (transcript, patch, eval log).
# Usage: scripts/run-coding-agent.sh [--limit N] [--only id1,id2] [--attempts 2] [--parallel 3] [--endpoint URL --model ID ...]
#        scripts/run-coding-agent.sh --help        (all flags; every flag also has an env var)
# Cost: sandbox nodes while they exist, and GPU time: one 24-task run takes about an hour of the block.
set -euo pipefail
# shellcheck source=common.sh
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"
need kubectl; need uv
VENV="$ROOT/bench/coding-agent/.venv"
if [ ! -x "$VENV/bin/python" ]; then
  uv venv -q --python 3.12 "$VENV"
fi
VIRTUAL_ENV="$VENV" uv pip install -q -r "$ROOT/bench/coding-agent/requirements.txt"
case " $* " in
  *" --tasks "*|*" --help "*|*" -h "*) ;;
  *) [ -f "$ROOT/bench/coding-agent/tasks.json" ] || { echo "bench/coding-agent/tasks.json is missing. Build it once from the public dataset:" >&2
       echo "  uv run --with-requirements bench/coding-agent/requirements.txt bench/coding-agent/build_tasks.py --ids-file bench/coding-agent/task-ids-24.txt --out bench/coding-agent/tasks.json" >&2; exit 2; } ;;
esac
kubectl get namespace "$S12_NAMESPACE" >/dev/null 2>&1 || { echo "Namespace $S12_NAMESPACE not found. Run scripts/coding-agent-infra.sh up first." >&2; exit 1; }
export S12_NAMESPACE
exec "$VENV/bin/python" "$ROOT/bench/coding-agent/run_agent_test.py" "$@"
