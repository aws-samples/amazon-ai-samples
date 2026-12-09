#!/usr/bin/env bash
# Creates a private scratch GitHub repo with the textkit project and the Ergo PR review workflow, then opens the seed
# pull requests as drafts, so no review starts yet.
#   usage: test/create-test-repo.sh <owner/repo> [role-arn]
# Then deploy the IAM stack for the repo (README setup step 1) if you haven't, and add the ergo-review label to a PR.
set -euo pipefail

repo="${1:?usage: create-test-repo.sh <owner/repo> [role-arn]}"
role_arn="${2:-}"
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
work="$(mktemp -d)"

cp -R "$root/test-repo/." "$work/"
mkdir -p "$work/.github/workflows" "$work/.github/ergo"
cp "$root/.github/workflows/ergo-pr-review.yml" "$work/.github/workflows/"
cp "$root/.github/ergo/"* "$work/.github/ergo/"

cd "$work"
git init -q -b main
git add -A
git -c user.name="ergo-test" -c user.email="ergo-test@users.noreply.github.com" commit -q -m "textkit test project with the Ergo PR review workflow"

gh repo create "$repo" --private --source . --push
gh label create ergo-review --repo "$repo" --color 1d76db --description "Ask Amazon Ergo 1.0 to review this PR" --force
if [[ -n "$role_arn" ]]; then
  gh variable set ERGO_ROLE_ARN --repo "$repo" --body "$role_arn"
fi

# One branch and draft PR per seed. Adding the label (or marking the PR ready for review) is what starts a review.
jq -c '.[]' "$root/test/seed-prs.json" | while read -r seed; do
  key="$(jq -r .key <<< "$seed")"
  git switch -q -c "seed/$key" main
  jq -r '.files | keys[]' <<< "$seed" | while read -r path; do
    mkdir -p "$(dirname "$path")"
    jq -j --arg p "$path" '.files[$p]' <<< "$seed" > "$path"
  done
  git add -A
  git -c user.name="ergo-test" -c user.email="ergo-test@users.noreply.github.com" commit -q -m "$(jq -r .title <<< "$seed")"
  git push -q origin "seed/$key"
  url="$(gh pr create --repo "$repo" --draft --base main --head "seed/$key" \
           --title "$(jq -r .title <<< "$seed")" --body "$(jq -r .body <<< "$seed")")"
  echo "$key $url"
done | tee "$root/test/prs-created.txt"

echo
echo "Repo: https://github.com/$repo  (local copy: $work)"
echo "OIDC subject prefix for the IAM stack: $(gh api "repos/$repo/actions/oidc/customization/sub" --jq '.sub_claim_prefix // empty')"
