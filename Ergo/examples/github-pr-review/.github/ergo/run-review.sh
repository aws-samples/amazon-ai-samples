#!/usr/bin/env bash
# Reviews a pull request with OpenCode on Amazon Ergo 1.0. Run it from the root of a checkout of the pull
# request's head commit. Writes the result to $ERGO_OUT:
#   review.json   the agent's findings (see prompt.md for the shape)
#   review.invalid  the agent's output, only if it wasn't valid review JSON (for debugging)
#   pr.diff       the diff that was reviewed, so the post job can map findings to lines
#   agent.log     harness output
#   meta.json     PR number, harness, model, effort, duration, has_review
#
# Required environment:
#   AWS_BEARER_TOKEN_BEDROCK  short-term Bedrock API key, minted in ERGO_REGION
#   ERGO_PR_DIR               folder with number.txt, title.txt, body.txt, author.txt, base.txt, head_sha.txt, pr.diff
#   ERGO_OUT                  output folder (created if missing; must be outside the checkout)
# Optional environment:
#   ERGO_MODEL                default global.amazon.ergo-1.0
#   ERGO_REGION               default us-west-2
#   ERGO_REASONING_EFFORT     low | medium (default) | high | xhigh | max
#   OPENCODE_CONFIG_DIR       where to write the OpenCode config. Default /etc/opencode, OpenCode's system config,
#                             which is applied last, so its permission rules win over any other config.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
harness=opencode
model="${ERGO_MODEL:-global.amazon.ergo-1.0}"
region="${ERGO_REGION:-us-west-2}"
effort="${ERGO_REASONING_EFFORT:-medium}"
: "${AWS_BEARER_TOKEN_BEDROCK:?AWS_BEARER_TOKEN_BEDROCK is not set}"
: "${ERGO_PR_DIR:?ERGO_PR_DIR is not set}"
: "${ERGO_OUT:?ERGO_OUT is not set}"

case "$effort" in low|medium|high|xhigh|max) ;; *) echo "::error::ERGO_REASONING_EFFORT must be low, medium, high, xhigh or max, got '$effort'"; exit 2 ;; esac
[[ "$model" =~ ^[A-Za-z0-9._:-]+$ ]] || { echo "::error::ERGO_MODEL has unexpected characters"; exit 2; }
[[ "$region" =~ ^[a-z]{2}(-[a-z]+)+-[0-9]$ ]] || { echo "::error::ERGO_REGION doesn't look like an AWS Region"; exit 2; }

repo_root="$(git rev-parse --show-toplevel)"
cd "$repo_root"
mkdir -p "$ERGO_OUT"
ERGO_OUT="$(cd "$ERGO_OUT" && pwd)"
case "$ERGO_OUT/" in "$repo_root"/*) echo "::error::ERGO_OUT must be outside the checkout"; exit 2 ;; esac

render() { sed -e "s|__REGION__|$region|g" -e "s|__MODEL__|$model|g" "$1"; }

# --- The checkout is the pull request's code, so it may carry its own agent config: plugins, skills, instructions or
# permission rules. Remove all of it before the harness starts, so only this workflow's config applies.
find . -path ./.git -prune -o \( \
    -name opencode.json -o -name opencode.jsonc -o -name AGENTS.md -o -name CLAUDE.md \
    -o -name .opencode -o -name .codex -o -name .claude -o -name .agents -o -name .ergo \) -prune -print0 \
  | xargs -0 rm -rf --

mkdir -p .ergo
cp "$ERGO_PR_DIR/pr.diff" .ergo/pr.diff
cp "$ERGO_PR_DIR/pr.diff" "$ERGO_OUT/pr.diff"

# --- Build the prompt. The PR text goes between markers with a random id, so it can't close the block.
nonce="$(openssl rand -hex 12)"
pr_number="$(tr -cd '0-9' < "$ERGO_PR_DIR/number.txt")"
prompt_file="$(mktemp)"
{
  cat "$here/prompt.md"
  printf '\n<<<UNTRUSTED_PR id=%s>>>\n' "$nonce"
  printf 'Pull request #%s by %s, into %s\nTitle: ' "$pr_number" "$(head -c 100 "$ERGO_PR_DIR/author.txt")" "$(head -c 200 "$ERGO_PR_DIR/base.txt")"
  head -c 500 "$ERGO_PR_DIR/title.txt"
  printf '\n\n'
  head -c 8000 "$ERGO_PR_DIR/body.txt"
  printf '\n<<<END_UNTRUSTED_PR id=%s>>>\n' "$nonce"
} > "$prompt_file"

# --- Run OpenCode.
cfg_dir="${OPENCODE_CONFIG_DIR:-/etc/opencode}"
if mkdir -p "$cfg_dir" 2>/dev/null && [[ -w "$cfg_dir" ]]; then
  render "$here/opencode.json" > "$cfg_dir/opencode.json"
else
  sudo mkdir -p "$cfg_dir"
  render "$here/opencode.json" | sudo tee "$cfg_dir/opencode.json" > /dev/null
fi
start=$(date +%s)
raw="$ERGO_OUT/review.raw"
: > "$raw"
set +e
opencode run --auto --archived --standalone \
  -m "bedrock-runtime/$model#$effort" \
  "$(cat "$prompt_file")" 2>&1 | tee "$ERGO_OUT/agent.log"
status=${PIPESTATUS[0]}
set -e
if [[ -f .ergo/review.json ]]; then
  head -c 200000 .ergo/review.json > "$raw"
else
  # Sometimes the agent replies with the JSON instead of saving it. Use its last message: the text after the last
  # "> agent · model" line OpenCode prints.
  sed 's/\x1b\[[0-9;]*m//g' "$ERGO_OUT/agent.log" \
    | awk '/^> [a-z]+ · /{buf=""; next} {buf = buf $0 "\n"} END {printf "%s", buf}' | head -c 200000 > "$raw"
  [[ -s "$raw" ]] && echo "::warning::The agent didn't save .ergo/review.json. Using its last message instead."
fi
duration=$(( $(date +%s) - start ))
rm -f "$prompt_file"
rm -rf .ergo

# --- Keep the review only if it's the JSON shape the post job expects. Be lenient about how it's written: a ```json
# fence or other text around the object, and raw newlines inside strings, are all accepted.
has_review=false
if [[ -s "$raw" ]]; then
  if python3 - "$raw" "$ERGO_OUT/review.json" <<'PY'
import json, sys
text = open(sys.argv[1], encoding="utf-8", errors="replace").read()
decoder = json.JSONDecoder(strict=False)  # strict=False allows raw newlines and tabs inside strings
for start in (i for i, c in enumerate(text) if c == "{"):
    try:
        obj, _ = decoder.raw_decode(text, start)
    except ValueError:
        continue
    if isinstance(obj, dict) and isinstance(obj.get("summary"), str) and isinstance(obj.get("findings"), list):
        json.dump(obj, open(sys.argv[2], "w", encoding="utf-8"), indent=2, ensure_ascii=False)
        sys.exit(0)
sys.exit(1)
PY
  then
    has_review=true
  else
    echo "::error::The agent's review isn't the expected JSON shape. Its output is in review.invalid in the artifact."
    cp "$raw" "$ERGO_OUT/review.invalid"
  fi
else
  echo "::error::The agent didn't produce a review."
fi
rm -f "$raw"

# --- Never let the key leave this job, even if the agent was tricked into writing it somewhere.
leak=0
for f in review.json review.invalid agent.log; do
  [[ -f "$ERGO_OUT/$f" ]] || continue
  # Exact key, or anything shaped like a Bedrock API key (prefix plus a long base64 body).
  if grep -qF -- "$AWS_BEARER_TOKEN_BEDROCK" "$ERGO_OUT/$f" || grep -Eq 'bedrock-api-key-[A-Za-z0-9+/=_-]{40,}' "$ERGO_OUT/$f"; then
    echo "::error::$f contains a Bedrock API key. Discarding the agent's output."
    leak=1
  fi
done
if (( leak )); then
  rm -f "$ERGO_OUT/review.json" "$ERGO_OUT/review.invalid"
  : > "$ERGO_OUT/agent.log"
  has_review=false
fi

findings=0
[[ "$has_review" == true ]] && findings=$(jq '.findings | length' "$ERGO_OUT/review.json")

jq -n --arg pr "$pr_number" --arg harness "$harness" --arg model "$model" --arg effort "$effort" \
      --arg head "$(head -c 64 "$ERGO_PR_DIR/head_sha.txt")" \
      --argjson duration "$duration" --argjson exit "$status" --argjson has_review "$has_review" \
      --argjson findings "$findings" --argjson leak "$leak" \
  '{pr: ($pr|tonumber), head_sha: $head, harness: $harness, model: $model, reasoning_effort: $effort,
    duration_seconds: $duration, harness_exit_code: $exit, has_review: $has_review, findings: $findings,
    credential_leak: ($leak == 1)}' \
  > "$ERGO_OUT/meta.json"
cat "$ERGO_OUT/meta.json"

if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
  echo "has_review=$has_review" >> "$GITHUB_OUTPUT"
  echo "harness_exit_code=$status" >> "$GITHUB_OUTPUT"
fi
(( leak )) && exit 1
[[ "$has_review" == true ]] || exit 1
exit 0
