#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
# One chat completion (non-streaming) and one streaming call for time-to-first-token.
# Writes reports/smoke-<timestamp>.md. Reaches the server via kubectl port-forward (nothing is exposed publicly).
set -euo pipefail
# shellcheck source=common.sh
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"
need kubectl; need curl; need jq

PORT="${LOCAL_PORT:-18080}"
kubectl -n "$NAMESPACE" rollout status "deploy/${RELEASE}-llm" --timeout=10m
kubectl -n "$NAMESPACE" port-forward "svc/${RELEASE}-llm" "$PORT:80" >/dev/null 2>&1 &
PF=$!
trap 'kill $PF 2>/dev/null || true' EXIT
for _ in $(seq 1 30); do curl -sf "http://127.0.0.1:$PORT/health" >/dev/null && break; sleep 1; done

MODEL="$(curl -sf "http://127.0.0.1:$PORT/v1/models" | jq -r '.data[0].id')"
PROMPT="Explain in two sentences why someone might self-host an open-weight model."
BODY="$(jq -n --arg m "$MODEL" --arg p "$PROMPT" '{model:$m,messages:[{role:"user",content:$p}],max_tokens:128,temperature:0}')"

OUT="$(mktemp)"
TIMES="$(curl -s -o "$OUT" -w '%{time_starttransfer} %{time_total} %{http_code}' \
  -H 'Content-Type: application/json' -d "$BODY" "http://127.0.0.1:$PORT/v1/chat/completions")"
read -r _ TOTAL CODE <<<"$TIMES"
[ "$CODE" = "200" ] || { echo "Chat completion failed with HTTP $CODE:"; cat "$OUT"; exit 1; }
REPLY="$(jq -r '.choices[0].message.content' "$OUT")"
PTOK="$(jq -r '.usage.prompt_tokens' "$OUT")"
CTOK="$(jq -r '.usage.completion_tokens' "$OUT")"
TPS="$(python3 -c "print(round($CTOK/$TOTAL,1))")"

# Streaming call: time to first byte of the SSE stream approximates TTFT.
TTFT="$(curl -s -o /dev/null -w '%{time_starttransfer}' -H 'Content-Type: application/json' \
  -d "$(jq '. + {stream:true}' <<<"$BODY")" "http://127.0.0.1:$PORT/v1/chat/completions")"

mkdir -p "$ROOT/reports"
REPORT="$ROOT/reports/smoke-$(date -u +%Y%m%dT%H%M%SZ).md"
cat > "$REPORT" <<R
# Smoke report

- Time (UTC): $(date -u +%FT%TZ)
- Cluster: $CLUSTER_NAME ($AWS_REGION), node type $NODE_INSTANCE_TYPE
- Model id: $MODEL (CPU stand-in; not Ergo)
- Prompt tokens: $PTOK, completion tokens: $CTOK
- Total latency, non-streaming: ${TOTAL}s ($TPS completion tokens/s, includes prompt processing)
- Time to first token, streaming (time to first response byte): ${TTFT}s
- HTTP status: $CODE

## Reply
$REPLY
R
echo "Reply: $REPLY"
echo "Total ${TOTAL}s, TTFT ${TTFT}s, $TPS tok/s. Report: $REPORT"
