#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
# Create the EKS cluster and install the CPU stand-in LLM server. Costs money while it runs; see cookbook/03-create-the-eks-cluster.md.
# Usage: scripts/deploy.sh --account <12-digit-id> [--profile <name>] [--dry-run]    (--dry-run: eksctl --dry-run + helm template | kubeconform; creates nothing; needs kubeconform)
set -euo pipefail
# shellcheck source=common.sh
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"

USAGE="scripts/deploy.sh --account <12-digit-id> [--profile <name>] [--dry-run]"
ALLOW_ACCOUNT=1; ALLOW_DRY_RUN=1; REQUIRE_ACCOUNT=1
parse_args "$@"

check_tools
[ "$DRY_RUN" != "1" ] || need kubeconform
[ -z "$ACCOUNT_ID" ] || check_account
cfg="$(render_cluster_config)"

if [ "$DRY_RUN" = "1" ]; then
  eksctl create cluster --dry-run -f "$cfg"
  helm template "$RELEASE" serving/chart -f "$SERVING_VALUES" --namespace "$NAMESPACE" \
    | kubeconform -strict -summary -kubernetes-version "${K8S_VERSION}.0"
  exit 0
fi

echo "About to create cluster '$CLUSTER_NAME' ($NODE_COUNT x $NODE_INSTANCE_TYPE) in $AWS_REGION, account $ACCOUNT_ID."
if [ "${ASSUME_YES:-}" != "1" ]; then
  read -r -p "Continue? [y/N] " ans
  [ "$ans" = "y" ] || { echo "Cancelled."; exit 1; }
fi

if eksctl get cluster --name "$CLUSTER_NAME" >/dev/null 2>&1; then
  echo "Cluster $CLUSTER_NAME already exists; skipping create."
  eksctl utils write-kubeconfig --cluster "$CLUSTER_NAME" --kubeconfig "$KUBECONFIG"
else
  eksctl create cluster -f "$cfg" --kubeconfig "$KUBECONFIG"
fi

helm upgrade --install "$RELEASE" serving/chart -f "$SERVING_VALUES" \
  --namespace "$NAMESPACE" --create-namespace --wait --timeout 15m
echo
echo "Deployed. Next: scripts/smoke.sh   (teardown when done: scripts/teardown.sh)"
