#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
# Shared helpers. Sourced by deploy.sh, smoke.sh, teardown.sh.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=../config.env
source "$ROOT/config.env"
export PATH="$HOME/.local/bin:$PATH"
cd "$ROOT"

need() { command -v "$1" >/dev/null 2>&1 || { echo "missing tool: $1 (see cookbook/01-before-you-start.md)" >&2; exit 1; }; }

check_tools() { for t in aws eksctl kubectl helm curl envsubst jq python3; do need "$t"; done; }

# Flag parsing shared by deploy.sh, teardown.sh and diag.sh.
# Callers set before calling parse_args "$@":
#   USAGE          usage line printed on -h and on errors
#   ALLOW_ACCOUNT  1 to accept --account (default 0)
#   ALLOW_DRY_RUN  1 to accept --dry-run (default 0)
#   REQUIRE_ACCOUNT 1 to require --account unless --dry-run is given (default 0)
# Sets ACCOUNT_ID and DRY_RUN; exports AWS_PROFILE when --profile is given.
usage_error() { echo "$*" >&2; echo "Usage: $USAGE" >&2; exit 2; }

parse_args() {
  ACCOUNT_ID=""; DRY_RUN=0
  while [ $# -gt 0 ]; do
    case "$1" in
      -h|--help) echo "Usage: $USAGE"; exit 0 ;;
      --account)
        [ "${ALLOW_ACCOUNT:-0}" = "1" ] || usage_error "unknown option: $1"
        [ $# -ge 2 ] || usage_error "--account needs a value"
        ACCOUNT_ID="$2"; shift 2 ;;
      --account=*)
        [ "${ALLOW_ACCOUNT:-0}" = "1" ] || usage_error "unknown option: $1"
        ACCOUNT_ID="${1#--account=}"; shift ;;
      --profile)
        [ $# -ge 2 ] || usage_error "--profile needs a value"
        export AWS_PROFILE="$2"; shift 2 ;;
      --profile=*) export AWS_PROFILE="${1#--profile=}"; shift ;;
      --dry-run)
        [ "${ALLOW_DRY_RUN:-0}" = "1" ] || usage_error "unknown option: $1"
        DRY_RUN=1; shift ;;
      *) usage_error "unknown option: $1" ;;
    esac
  done
  if [ -n "$ACCOUNT_ID" ] && ! [[ "$ACCOUNT_ID" =~ ^[0-9]{12}$ ]]; then
    usage_error "--account must be exactly 12 digits"
  fi
  if [ "${REQUIRE_ACCOUNT:-0}" = "1" ] && [ "$DRY_RUN" != "1" ] && [ -z "$ACCOUNT_ID" ]; then
    usage_error "--account is required"
  fi
}

# Abort unless the credentials resolve to the account given with --account. Read-only call.
check_account() {
  local acct
  acct="$(aws sts get-caller-identity --query Account --output text)" || {
    echo "Cannot call STS (profile: ${AWS_PROFILE:-default chain}). Sign in first, e.g. aws sso login --profile <your-profile>." >&2; exit 1; }
  if [ "$acct" != "$ACCOUNT_ID" ]; then
    echo "Credentials resolve to account $acct, but --account is $ACCOUNT_ID. Aborting." >&2; exit 1
  fi
  echo "Account $acct, region $AWS_REGION, profile ${AWS_PROFILE:-default chain}: OK"
}

render_cluster_config() {
  mkdir -p "$ROOT/.rendered"
  # shellcheck disable=SC2016
  envsubst '${CLUSTER_NAME} ${AWS_REGION} ${K8S_VERSION} ${NODE_INSTANCE_TYPE} ${NODE_COUNT}' \
    < "$ROOT/infra/eksctl-cluster.yaml" > "$ROOT/.rendered/cluster.yaml"
  echo "$ROOT/.rendered/cluster.yaml"
}
