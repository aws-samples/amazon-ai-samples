#!/usr/bin/env bash
# Runs the agent and patch-validation steps locally against a fresh copy of test-repo/, using your AWS credentials.
#   usage: test/local-run.sh <seed-key> [harness]      e.g. test/local-run.sh slugify opencode
# Uses ERGO_REGION (default us-west-2) and ERGO_REASONING_EFFORT (default medium). Your global OpenCode and Codex
# configs aren't touched: config, data and cache go to a temp folder.
set -euo pipefail

key="${1:?usage: local-run.sh <seed-key> [harness]}"
harness="${2:-opencode}"
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
work="$(mktemp -d "/tmp/ergo-local-$key.XXXX")"
region="${ERGO_REGION:-us-west-2}"

issue="$(jq -ce --arg k "$key" '.[] | select(.key == $k)' "$root/test/seed-issues.json")" \
  || { echo "no seed issue with key '$key'"; exit 2; }

make_repo() {
  mkdir -p "$1"
  cp -R "$root/test-repo/." "$1/"
  mkdir -p "$1/.github/ergo"
  cp "$root/.github/ergo/"* "$1/.github/ergo/"
  git -C "$1" init -q -b main
  git -C "$1" add -A
  git -C "$1" -c user.name=t -c user.email=t@example.com commit -q -m init
}
make_repo "$work/repo"
mkdir -p "$work/issue"
echo 1 > "$work/issue/number.txt"
jq -j .title <<< "$issue" > "$work/issue/title.txt"
jq -j .body  <<< "$issue" > "$work/issue/body.txt"

AWS_BEARER_TOKEN_BEDROCK="$(uv run -q --with aws-bedrock-token-generator python -c \
  "from aws_bedrock_token_generator import provide_token; print(provide_token(region='$region'))")"
export AWS_BEARER_TOKEN_BEDROCK

export XDG_CONFIG_HOME="$work/xdg/config" XDG_DATA_HOME="$work/xdg/data" XDG_STATE_HOME="$work/xdg/state" \
       XDG_CACHE_HOME="$work/xdg/cache"
export OPENCODE_CONFIG_DIR="$XDG_CONFIG_HOME/opencode"
export ERGO_HARNESS="$harness" ERGO_REGION="$region" ERGO_ISSUE_DIR="$work/issue" ERGO_OUT="$work/out"

echo "== $key ($harness) in $work"
set +e
(cd "$work/repo" && bash .github/ergo/run-agent.sh > "$work/run.log" 2>&1)
echo "run-agent exit: $?"
set -e
tail -n 12 "$work/run.log"

echo "== validate (fresh checkout)"
make_repo "$work/clean"
if [[ -s "$work/out/ergo.patch" ]]; then
  (cd "$work/clean" && bash .github/ergo/validate-patch.sh "$work/out/ergo.patch" && git apply "$work/out/ergo.patch" \
     && uv run -q --with pytest pytest -q -p no:cacheprovider 2>&1 | tail -n 3) || echo "VALIDATION OR TESTS FAILED"
  echo "== files changed"; git -C "$work/clean" status --short
else
  echo "(no patch)"
fi
echo "== summary"; cat "$work/out/summary.md"
echo "== meta"; cat "$work/out/meta.json"
