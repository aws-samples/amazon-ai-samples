#!/usr/bin/env bash
# Checks an agent-produced patch before it's committed. Run from the root of a clean checkout.
#   usage: validate-patch.sh <patch-file>
# Environment (all optional):
#   MAX_FILES             default 30
#   MAX_LINES             default 1500   (added + deleted lines)
#   ERGO_PROTECTED_PATHS  extra comma-separated globs to block, e.g. "infra/*,*.tf"
set -euo pipefail

patch="${1:?usage: validate-patch.sh <patch-file>}"
max_files="${MAX_FILES:-30}"
max_lines="${MAX_LINES:-1500}"
fail() { echo "::error::Patch rejected: $*"; exit 1; }

[[ -s "$patch" ]] || fail "patch is empty"
git apply --check "$patch" || fail "patch doesn't apply cleanly to the default branch"

# Blocked paths: CI and workflow config, code ownership, and anything the repo adds.
protected=(".github/*" "CODEOWNERS" "*/CODEOWNERS" ".gitmodules")
if [[ -n "${ERGO_PROTECTED_PATHS:-}" ]]; then
  IFS=',' read -r -a extra <<< "$ERGO_PROTECTED_PATHS"
  for g in "${extra[@]}"; do g="${g#"${g%%[![:space:]]*}"}"; g="${g%"${g##*[![:space:]]}"}"; [[ -n "$g" ]] && protected+=("$g"); done
fi

files=0
lines=0
# -z output: "added<TAB>deleted<TAB>path<NUL>", or for renames "added<TAB>deleted<TAB><NUL>old<NUL>new<NUL>".
while IFS= read -r -d '' rec; do
  IFS=$'\t' read -r added deleted path <<< "$rec"
  paths=()
  if [[ -z "$path" ]]; then
    IFS= read -r -d '' old; IFS= read -r -d '' new
    paths=("$old" "$new")
  else
    paths=("$path")
  fi
  for p in "${paths[@]}"; do
    for g in "${protected[@]}"; do
      # shellcheck disable=SC2053  # $g is a glob on purpose
      [[ "$p" == $g ]] && fail "it changes a protected path: $p (matches '$g')"
    done
  done
  files=$((files + 1))
  [[ "$added" == "-" ]] || lines=$((lines + added + deleted))  # "-" means a binary file
done < <(git apply --numstat -z "$patch")

(( files <= max_files )) || fail "$files files changed (limit $max_files)"
(( lines <= max_lines )) || fail "$lines lines changed (limit $max_lines)"

# No symlinks, no submodules, and no new executables.
summary="$(git apply --summary "$patch")"
if grep -Eq 'mode 120000' <<< "$summary"; then fail "it creates or changes a symlink"; fi
if grep -Eq 'mode 160000' <<< "$summary"; then fail "it adds or changes a submodule"; fi
if grep -Eq '(create mode 100755|=> 100755|mode change 100644 => 100755)' <<< "$summary"; then
  fail "it creates or changes a file to be executable"
fi

echo "Patch OK: $files files, $lines lines changed."
