#!/usr/bin/env bash
# Creates a private scratch GitHub repo with the textkit project and the Ergo workflow, for an end-to-end test.
#   usage: test/create-test-repo.sh <owner/repo> [role-arn]
# Deploy the IAM stack for the repo first (README setup step 1). Then add the ergo-fix label to a seed issue.
set -euo pipefail

repo="${1:?usage: create-test-repo.sh <owner/repo> [role-arn]}"
role_arn="${2:-}"
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
work="$(mktemp -d)"

cp -R "$root/test-repo/." "$work/"
mkdir -p "$work/.github/workflows" "$work/.github/ergo"
cp "$root/.github/workflows/ergo-issue-to-pr.yml" "$work/.github/workflows/"
cp "$root/.github/ergo/"* "$work/.github/ergo/"

cd "$work"
git init -q -b main
git add -A
git -c user.name="ergo-test" -c user.email="ergo-test@users.noreply.github.com" commit -q -m "textkit test project with the Ergo issue-to-PR workflow"

gh repo create "$repo" --private --source . --push
gh label create ergo-fix --repo "$repo" --color 5319e7 --description "Ask Amazon Ergo 1.0 to open a fix PR" --force
if [[ -n "$role_arn" ]]; then
  gh variable set ERGO_ROLE_ARN --repo "$repo" --body "$role_arn"
fi

# Seed issues, without the label. Labeling them is what starts a run.
jq -c '.[]' "$root/test/seed-issues.json" | while read -r issue; do
  title="$(jq -r .title <<< "$issue")"
  body="$(jq -r .body <<< "$issue")"
  key="$(jq -r .key <<< "$issue")"
  url="$(gh issue create --repo "$repo" --title "$title" --body "$body")"
  echo "$key $url"
done | tee "$root/test/issues-created.txt"

echo "Repo: https://github.com/$repo  (local copy: $work)"
