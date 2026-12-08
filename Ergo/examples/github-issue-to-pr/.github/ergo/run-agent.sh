#!/usr/bin/env bash
# Runs a coding agent on Amazon Ergo 1.0 against the current Git repository and writes the result to $ERGO_OUT:
#   ergo.patch   the agent's changes (binary-safe git diff, empty if none)
#   summary.md   the agent's summary for the reviewer
#   agent.log    harness output
#   meta.json    issue number, harness, model, effort, duration, has_changes
#
# Required environment:
#   AWS_BEARER_TOKEN_BEDROCK  short-term Bedrock API key, minted in ERGO_REGION
#   ERGO_ISSUE_DIR            folder with number.txt, title.txt and body.txt
#   ERGO_OUT                  output folder (created if missing; must be outside the repo)
# Optional environment:
#   ERGO_HARNESS              opencode (default) | codex
#   ERGO_MODEL                default global.amazon.ergo-1.0
#   ERGO_REGION               default us-west-2
#   ERGO_REASONING_EFFORT     low | medium (default) | high | xhigh | max
#   OPENCODE_CONFIG_DIR       where to write the OpenCode config. Default /etc/opencode, OpenCode's system config,
#                             which overrides any opencode.json in the repo so the deny rules can't be loosened.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
harness="${ERGO_HARNESS:-opencode}"
model="${ERGO_MODEL:-global.amazon.ergo-1.0}"
region="${ERGO_REGION:-us-west-2}"
effort="${ERGO_REASONING_EFFORT:-medium}"
: "${AWS_BEARER_TOKEN_BEDROCK:?AWS_BEARER_TOKEN_BEDROCK is not set}"
: "${ERGO_ISSUE_DIR:?ERGO_ISSUE_DIR is not set}"
: "${ERGO_OUT:?ERGO_OUT is not set}"

case "$harness" in opencode|codex) ;; *) echo "::error::ERGO_HARNESS must be opencode or codex, got '$harness'"; exit 2 ;; esac
case "$effort" in low|medium|high|xhigh|max) ;; *) echo "::error::ERGO_REASONING_EFFORT must be low, medium, high, xhigh or max, got '$effort'"; exit 2 ;; esac
[[ "$model" =~ ^[A-Za-z0-9._:-]+$ ]] || { echo "::error::ERGO_MODEL has unexpected characters"; exit 2; }
[[ "$region" =~ ^[a-z]{2}(-[a-z]+)+-[0-9]$ ]] || { echo "::error::ERGO_REGION doesn't look like an AWS Region"; exit 2; }

repo_root="$(git rev-parse --show-toplevel)"
mkdir -p "$ERGO_OUT"
ERGO_OUT="$(cd "$ERGO_OUT" && pwd)"
case "$ERGO_OUT/" in "$repo_root"/*) echo "::error::ERGO_OUT must be outside the repository"; exit 2 ;; esac

render() { sed -e "s|__REGION__|$region|g" -e "s|__MODEL__|$model|g" "$1"; }

# --- Build the prompt. The issue text goes between markers with a random id, so the issue can't close the block.
nonce="$(openssl rand -hex 12)"
issue_number="$(tr -cd '0-9' < "$ERGO_ISSUE_DIR/number.txt")"
prompt_file="$(mktemp)"
{
  cat "$here/prompt.md"
  printf '\n<<<UNTRUSTED_ISSUE id=%s>>>\n' "$nonce"
  printf 'Issue #%s\nTitle: ' "$issue_number"
  cat "$ERGO_ISSUE_DIR/title.txt"
  printf '\n\n'
  cat "$ERGO_ISSUE_DIR/body.txt"
  printf '\n<<<END_UNTRUSTED_ISSUE id=%s>>>\n' "$nonce"
} > "$prompt_file"

# --- Run the harness.
start=$(date +%s)
set +e
if [[ "$harness" == opencode ]]; then
  cfg_dir="${OPENCODE_CONFIG_DIR:-/etc/opencode}"
  if mkdir -p "$cfg_dir" 2>/dev/null && [[ -w "$cfg_dir" ]]; then
    render "$here/opencode.json" > "$cfg_dir/opencode.json"
  else
    sudo mkdir -p "$cfg_dir"
    render "$here/opencode.json" | sudo tee "$cfg_dir/opencode.json" > /dev/null
  fi
  opencode run --auto --archived --standalone \
    -m "bedrock-runtime/$model#$effort" \
    "$(cat "$prompt_file")" 2>&1 | tee "$ERGO_OUT/agent.log"
  status=${PIPESTATUS[0]}
else
  CODEX_HOME="$(mktemp -d)"; export CODEX_HOME
  render "$here/codex-config.toml" > "$CODEX_HOME/config.toml"
  AWS_REGION="$region" codex exec -c "model_reasoning_effort=\"$effort\"" - < "$prompt_file" 2>&1 \
    | tee "$ERGO_OUT/agent.log"
  status=${PIPESTATUS[0]}
fi
set -e
duration=$(( $(date +%s) - start ))
rm -f "$prompt_file"

# --- Collect the summary, then the patch. .ergo/ is never part of the patch.
if [[ -s "$repo_root/.ergo/summary.md" ]]; then
  head -c 8000 "$repo_root/.ergo/summary.md" > "$ERGO_OUT/summary.md"
else
  echo "The agent didn't write a summary." > "$ERGO_OUT/summary.md"
fi
rm -rf "$repo_root/.ergo"

git -C "$repo_root" add -A
git -C "$repo_root" diff --cached --binary > "$ERGO_OUT/ergo.patch"

# --- Never let the key leave this job, even if the agent was tricked into writing it somewhere.
leak=0
for f in ergo.patch summary.md agent.log; do
  # Exact key, or anything shaped like a Bedrock API key (prefix plus a long base64 body). The shape check needs the
  # long body so it doesn't match this script's own source if the agent prints it.
  if grep -qF -- "$AWS_BEARER_TOKEN_BEDROCK" "$ERGO_OUT/$f" || grep -Eq 'bedrock-api-key-[A-Za-z0-9+/=_-]{40,}' "$ERGO_OUT/$f"; then
    echo "::error::$f contains a Bedrock API key. Discarding the agent's output."
    leak=1
  fi
done
if (( leak )); then
  : > "$ERGO_OUT/ergo.patch"
  echo "The run was stopped because the agent's output contained a credential. No changes were kept." > "$ERGO_OUT/summary.md"
  : > "$ERGO_OUT/agent.log"
fi

has_changes=false
[[ -s "$ERGO_OUT/ergo.patch" ]] && has_changes=true

jq -n --arg issue "$issue_number" --arg harness "$harness" --arg model "$model" --arg effort "$effort" \
      --argjson duration "$duration" --argjson exit "$status" --argjson has_changes "$has_changes" \
      --argjson leak "$leak" \
  '{issue: ($issue|tonumber), harness: $harness, model: $model, reasoning_effort: $effort,
    duration_seconds: $duration, harness_exit_code: $exit, has_changes: $has_changes, credential_leak: ($leak == 1)}' \
  > "$ERGO_OUT/meta.json"
cat "$ERGO_OUT/meta.json"

if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
  echo "has_changes=$has_changes" >> "$GITHUB_OUTPUT"
  echo "harness_exit_code=$status" >> "$GITHUB_OUTPUT"
fi
(( leak )) && exit 1
exit "$status"
