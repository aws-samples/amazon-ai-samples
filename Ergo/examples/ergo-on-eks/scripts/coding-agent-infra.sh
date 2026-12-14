#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
# Add (up) or remove (down) the S12 coding-agent pieces on the slim-demo cluster:
#   the sandbox node group, the EKS Pod Identity agent add-on and the test namespace.
# Usage: scripts/coding-agent-infra.sh up|down|dry-run --account <12-digit-id> [--profile <name>]   (ASSUME_YES=1 skips the prompt)
# Costs: the sandbox node (default 1 x m7i.2xlarge) bills while it exists.
set -euo pipefail
# shellcheck source=common.sh
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"
ACTION="${1:-}"; shift || true
USAGE="scripts/coding-agent-infra.sh up|down|dry-run --account <12-digit-id> [--profile <name>]"
case "$ACTION" in up|down|dry-run) ;; *) echo "Usage: $USAGE" >&2; exit 2 ;; esac
ALLOW_ACCOUNT=1; ALLOW_DRY_RUN=0; REQUIRE_ACCOUNT=1
parse_args "$@"
check_tools
check_account

render() {
  mkdir -p "$ROOT/.rendered"
  # shellcheck disable=SC2016
  envsubst '${CLUSTER_NAME} ${AWS_REGION} ${K8S_VERSION} ${S12_NAMESPACE} ${S12_SANDBOX_INSTANCE_TYPE} ${S12_SANDBOX_COUNT}' \
    < "$ROOT/infra/eksctl-coding-agent.yaml" > "$ROOT/.rendered/s12-cluster.yaml"
}
render
cfg="$ROOT/.rendered/s12-cluster.yaml"

if [ "$ACTION" = "dry-run" ]; then
  echo "== eksctl config"; cat "$cfg"
  exit 0
fi

echo "About to $ACTION the S12 pieces on cluster '$CLUSTER_NAME' in $AWS_REGION (account $ACCOUNT_ID):"
echo "  sandbox node group: $S12_SANDBOX_COUNT x $S12_SANDBOX_INSTANCE_TYPE"
if [ "${ASSUME_YES:-}" != "1" ]; then
  read -r -p "Continue? [y/N] " ans
  [ "$ans" = "y" ] || { echo "Cancelled."; exit 1; }
fi
eksctl utils write-kubeconfig --cluster "$CLUSTER_NAME" --kubeconfig "$KUBECONFIG" >/dev/null

if [ "$ACTION" = "up" ]; then
  eksctl create addon -f "$cfg"   # eks-pod-identity-agent; no-op if it already exists
  eksctl create nodegroup -f "$cfg" --include sandbox
  kubectl create namespace "$S12_NAMESPACE" --dry-run=client -o yaml | kubectl apply -f -
  echo "S12 infra is up. Next: scripts/run-coding-agent.sh --help"
else
  kubectl delete namespace "$S12_NAMESPACE" --ignore-not-found --wait=true
  eksctl delete nodegroup --cluster "$CLUSTER_NAME" --name sandbox --wait || true
  echo "S12 pieces removed. The eks-pod-identity-agent add-on is left in place (free)."
fi
