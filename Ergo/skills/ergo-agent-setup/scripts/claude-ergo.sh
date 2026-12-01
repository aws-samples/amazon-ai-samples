#!/usr/bin/env bash
# claude-ergo.sh: use Amazon Ergo 1.0 with Claude Code (macOS / Linux). Same setup as `ergo.py proxy` / `ergo.py claude`,
# as a single shell script. On Windows use ergo.py.
#
#   ./claude-ergo.sh proxy          start the LiteLLM proxy (leave this terminal open)
#   ./claude-ergo.sh [claude args]  run Claude Code with Amazon Ergo 1.0 (in another terminal)
#
# Needs: uv, curl, openssl, Claude Code, and AWS credentials allowed to call Amazon Ergo 1.0.
# AWS credentials: $AWS_PROFILE if set, else the "ergo" profile if it exists, else the default chain.
# Run ./claude-ergo.sh proxy again whenever the Bedrock key expires (12 hours at most).
set -euo pipefail
SCRIPTS="$(cd "$(dirname "$0")" && pwd)"
STATE="$HOME/.ergo/proxy"           # shared with ergo.py
PORT="${ERGO_PROXY_PORT:-4747}"     # not 4000, which other local proxies often use
BASE_URL="http://127.0.0.1:${PORT}"  # loopback only: the proxy is for this machine and this user
MODEL="${ERGO_MODEL_ID:-global.amazon.ergo-1.0}"   # inference profile; us.amazon.ergo-1.0 keeps requests in US Regions
CONTEXT_WINDOW=1000000               # Amazon Ergo 1.0's window (prompt + output); Claude Code doesn't know this model
OUTPUT_CAP=32000                     # per response; the model allows 128,000, but the quota reserves the full cap
REGION="${ERGO_REGION:-us-west-2}"
KEY_FILE="$STATE/proxy-key"

mkdir -p "$STATE"
if [[ ! -s "$KEY_FILE" ]]; then
  (umask 077; printf 'sk-%s\n' "$(openssl rand -hex 24)" > "$KEY_FILE")
fi

# ── proxy ─────────────────────────────────────────────────────────────────────
if [[ "${1:-}" == "proxy" ]]; then
  if [[ -z "${AWS_PROFILE:-}" ]] && grep -q '^\[ergo\]' "${AWS_SHARED_CREDENTIALS_FILE:-$HOME/.aws/credentials}" 2>/dev/null; then
    export AWS_PROFILE=ergo
  fi

  # The hook replaces images with a short note: Amazon Ergo 1.0 reads text only.
  cp "$SCRIPTS/ergo_litellm_hooks.py" "$STATE/ergo_litellm_hooks.py"
  cat > "$STATE/litellm.yaml" <<YAML
model_list:
  - model_name: $MODEL
    litellm_params:
      model: openai/$MODEL
      api_base: os.environ/ERGO_BEDROCK_BASE_URL
      api_key: os.environ/ERGO_BEDROCK_TOKEN
      extra_body:
        reasoning:
          effort: medium       # pinned here: LiteLLM drops reasoning_effort on the Responses route

litellm_settings:
  drop_params: true
  turn_off_message_logging: true   # never log prompts or responses
  callbacks: ergo_litellm_hooks.proxy_handler_instance

general_settings:
  master_key: os.environ/LITELLM_MASTER_KEY
YAML

  export ERGO_BEDROCK_BASE_URL="https://bedrock-runtime.${REGION}.amazonaws.com/openai/v1"
  # Short-term Bedrock API key (up to 12 h) made from the AWS credentials; nothing long-lived is stored.
  ERGO_BEDROCK_TOKEN="$(
    REGION="$REGION" uv run -q --with aws-bedrock-token-generator python -I -c \
      'import os; from aws_bedrock_token_generator import provide_token; print(provide_token(region=os.environ["REGION"]))'
  )" || { echo "Couldn't make a Bedrock key from your AWS credentials (see references/aws-credentials.md)." >&2; exit 1; }
  export ERGO_BEDROCK_TOKEN
  export LITELLM_MASTER_KEY="$(cat "$KEY_FILE")"
  export PYTHONPATH="$STATE${PYTHONPATH:+:$PYTHONPATH}"

  echo "Starting the Amazon Ergo 1.0 proxy on $BASE_URL (leave this open; Ctrl+C stops it)."
  cd "$STATE"
  # The hook makes a new short-term key by itself every 30 minutes, from the same AWS credentials.
  export ERGO_REGION="$REGION"
  # Smallest surface: no admin UI, no API docs pages, no outbound fetch of LiteLLM's price list.
  export DISABLE_ADMIN_UI=True NO_DOCS=True NO_REDOC=True LITELLM_LOCAL_MODEL_COST_MAP=True
  exec uvx --from 'litellm[proxy]==1.108.1' --with 'aws-bedrock-token-generator>=1.1' litellm \
    --config "$STATE/litellm.yaml" --host 127.0.0.1 --port "$PORT"
fi

# ── claude (default) ──────────────────────────────────────────────────────────
# Our proxy only: it must accept our local key and serve the model.
if ! curl -sf -H "Authorization: Bearer $(cat "$KEY_FILE")" "$BASE_URL/v1/models" 2>/dev/null | grep -q "\"$MODEL\""; then
  echo "The proxy isn't running. Start it first, in another terminal: $0 proxy" >&2
  exit 1
fi
command -v claude >/dev/null || { echo "Claude Code isn't installed (no \`claude\` on PATH)." >&2; exit 1; }
KEY="$(cat "$KEY_FILE")"

SETTINGS="$STATE/claude-settings.json"
(umask 077; cat > "$SETTINGS" <<JSON
{
  "env": {
    "CLAUDE_CODE_USE_BEDROCK": "0",
    "ANTHROPIC_BASE_URL": "$BASE_URL",
    "ANTHROPIC_AUTH_TOKEN": "$KEY",
    "ANTHROPIC_MODEL": "$MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL": "$MODEL",
    "ANTHROPIC_DEFAULT_SONNET_MODEL": "$MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL": "$MODEL",
    "CLAUDE_CODE_SUBAGENT_MODEL": "$MODEL",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    "CLAUDE_CODE_MAX_CONTEXT_TOKENS": "$CONTEXT_WINDOW",
    "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "$OUTPUT_CAP",
    "ANTHROPIC_DEFAULT_OPUS_MODEL_NAME": "Amazon Ergo 1.0",
    "ANTHROPIC_DEFAULT_SONNET_MODEL_NAME": "Amazon Ergo 1.0",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL_NAME": "Amazon Ergo 1.0"
  },
  "model": "$MODEL",
  "availableModels": ["$MODEL"],
  "fallbackModel": []
}
JSON
)

# Anything that would send requests around the proxy.
unset CLAUDE_CODE_USE_BEDROCK AWS_BEARER_TOKEN_BEDROCK ANTHROPIC_API_KEY
export CLAUDE_CODE_MAX_CONTEXT_TOKENS="$CONTEXT_WINDOW"
exec claude --settings "$SETTINGS" "$@"
