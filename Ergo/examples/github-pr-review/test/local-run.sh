#!/usr/bin/env bash
# Runs the review and the review-building steps locally on one seed pull request, using your AWS credentials.
# Nothing is posted to GitHub: it prints the review that would be posted.
#   usage: test/local-run.sh <seed-key>      e.g. test/local-run.sh truncate-bug
# Uses ERGO_REGION (default us-west-2) and ERGO_REASONING_EFFORT (default medium). Your global OpenCode config isn't
# touched: config, data and cache go to a temp folder.
set -euo pipefail

key="${1:?usage: local-run.sh <seed-key>}"
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
work="$(mktemp -d "/tmp/ergo-review-$key.XXXX")"
region="${ERGO_REGION:-us-west-2}"

seed="$(jq -ce --arg k "$key" '.[] | select(.key == $k)' "$root/test/seed-prs.json")" \
  || { echo "no seed PR with key '$key'"; exit 2; }

# The base commit, then the seed's change on a branch, like a real pull request.
repo="$work/pr"
mkdir -p "$repo"
cp -R "$root/test-repo/." "$repo/"
git -C "$repo" init -q -b main
git -C "$repo" add -A
git -C "$repo" -c user.name=t -c user.email=t@example.com commit -q -m base
git -C "$repo" switch -q -c "seed/$key"
jq -r '.files | keys[]' <<< "$seed" | while read -r path; do
  mkdir -p "$repo/$(dirname "$path")"
  jq -j --arg p "$path" '.files[$p]' <<< "$seed" > "$repo/$path"
done
git -C "$repo" add -A
git -C "$repo" -c user.name=t -c user.email=t@example.com commit -q -m "$(jq -r .title <<< "$seed")"

pr_dir="$work/pr-data"
mkdir -p "$pr_dir"
echo 1 > "$pr_dir/number.txt"
jq -j .title <<< "$seed" > "$pr_dir/title.txt"
jq -j .body  <<< "$seed" > "$pr_dir/body.txt"
printf 'local-tester' > "$pr_dir/author.txt"
printf 'main' > "$pr_dir/base.txt"
git -C "$repo" rev-parse HEAD | tr -d '\n' > "$pr_dir/head_sha.txt"
git -C "$repo" diff main...HEAD > "$pr_dir/pr.diff"

AWS_BEARER_TOKEN_BEDROCK="$(uv run -q --with aws-bedrock-token-generator python -c \
  "from aws_bedrock_token_generator import provide_token; print(provide_token(region='$region'))")"
export AWS_BEARER_TOKEN_BEDROCK

export XDG_CONFIG_HOME="$work/xdg/config" XDG_DATA_HOME="$work/xdg/data" XDG_STATE_HOME="$work/xdg/state" \
       XDG_CACHE_HOME="$work/xdg/cache"
export OPENCODE_CONFIG_DIR="$XDG_CONFIG_HOME/opencode"
export ERGO_REGION="$region" ERGO_PR_DIR="$pr_dir" ERGO_OUT="$work/out"

echo "== $key in $work"
echo "== expected: $(jq -r .expect <<< "$seed")"
set +e
(cd "$repo" && bash "$root/.github/ergo/run-review.sh" > "$work/run.log" 2>&1)
echo "run-review exit: $?"
set -e
tail -n 14 "$work/run.log"

if [[ -s "$work/out/review.json" ]]; then
  python3 "$root/.github/ergo/post-review.py" --review "$work/out/review.json" --diff "$work/out/pr.diff" \
    --meta "$work/out/meta.json" --commit "$(cat "$pr_dir/head_sha.txt")" --run-url "local run" \
    --out "$work/payload.json" --fallback "$work/payload-body-only.json"
  echo "== review body"; jq -r .body "$work/payload.json"
  echo "== inline comments"; jq -r '.comments[] | "--- \(.path):\(.start_line // .line)-\(.line)\n\(.body)\n"' "$work/payload.json"
else
  echo "(no review)"
fi
echo "== meta"; cat "$work/out/meta.json"
