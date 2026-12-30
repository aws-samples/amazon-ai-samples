#!/bin/bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
# Runs inside one SWE-bench task container (image swebench/sweb.eval.x86_64.<id>, repo at /testbed).
# 1) Codex CLI works on the issue against the model endpoint, 2) the change is saved as a patch,
# 3) the task's own eval script (from the dataset) applies the hidden tests and runs them.
# Everything the driver needs is printed to stdout between markers; nothing is written outside the pod.
# Inputs (env): S12_ENDPOINT S12_MODEL S12_API_KEY S12_CTX S12_MAX_OUT S12_AGENT_TIMEOUT S12_WIRE_API S12_REASONING
# Files: /task/prompt.txt /task/eval.sh (ConfigMap), /tools/codex (init container)
set -uo pipefail
export HOME=/var/lib/s12home CODEX_HOME=/var/lib/s12home/.codex PATH=/tools:$PATH
# vLLM without --api-key accepts any token; Codex still needs the variable to exist.
export S12_API_KEY="${S12_API_KEY:-no-key}"
mkdir -p "$CODEX_HOME" /tmp/s12out
cat > "$CODEX_HOME/config.toml" <<EOF
model = "${S12_MODEL}"
model_provider = "s12"
model_catalog_json = "/task/models.json"
model_context_window = ${S12_CTX}
model_reasoning_effort = "${S12_REASONING:-medium}"
approval_policy = "never"
sandbox_mode = "danger-full-access"
[model_providers.s12]
name = "S12 endpoint"
base_url = "${S12_ENDPOINT}/v1"
env_key = "S12_API_KEY"
wire_api = "${S12_WIRE_API:-responses}"
EOF

echo ">>>>> S12 phase: setup $(date -u +%s)"
cd /testbed || exit 3
git config --global --add safe.directory /testbed
git config --global user.email s12@example.invalid; git config --global user.name s12
BASE=$(git rev-parse HEAD)
codex --version 2>&1 | sed 's/^/>>>>> S12 codex: /'

echo ">>>>> S12 phase: agent $(date -u +%s)"
timeout --signal=TERM --kill-after=30 "${S12_AGENT_TIMEOUT:-1800}" \
  codex exec --json --skip-git-repo-check --dangerously-bypass-approvals-and-sandbox -C /testbed - \
  < /task/prompt.txt > /tmp/s12out/agent.jsonl 2> /tmp/s12out/agent.stderr
AGENT_RC=$?
echo ">>>>> S12 agent_exit: $AGENT_RC"
# Codex prints usage only when a turn completes; keep the last token count from its own session log for turns cut off (time limit, failure).
grep -h '"token_count"' "$CODEX_HOME"/sessions/*/*/*/*.jsonl 2>/dev/null | tail -1 > /tmp/s12out/tokens.json || true
echo ">>>>> S12 phase: patch $(date -u +%s)"
git add -A >/dev/null 2>&1
git -c core.fileMode=false diff --cached "$BASE" > /tmp/s12out/model.patch
echo ">>>>> S12 patch_bytes: $(wc -c < /tmp/s12out/model.patch)"
# Restore the tree to the agent's result as unstaged changes so the eval script sees it as in SWE-bench.
git reset -q

# With S12_SKIP_EVAL=1 (egress locked) the driver grades the patch in a separate clean pod that has network access.
if [ "${S12_SKIP_EVAL:-0}" != 1 ]; then
echo ">>>>> S12 phase: eval $(date -u +%s)"
echo ">>>>> S12 EVAL LOG BEGIN"
bash /task/eval.sh 2>&1
echo ">>>>> S12 EVAL LOG END"
fi
echo ">>>>> S12 phase: done $(date -u +%s)"
# Agent transcript and patch, gzip + base64, one line each, for the driver to store.
for f in agent.jsonl agent.stderr model.patch tokens.json; do
  echo ">>>>> S12 FILE $f $(gzip -c /tmp/s12out/$f | base64 -w0)"
done
echo ">>>>> S12 END"
