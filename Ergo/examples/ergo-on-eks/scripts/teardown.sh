#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
# Delete everything deploy.sh created: the Helm release and the eksctl cluster (VPC, node group, IAM roles, via CloudFormation).
# Usage: scripts/teardown.sh --account <12-digit-id> [--profile <name>]   (ASSUME_YES=1 to skip the prompt)
set -euo pipefail
# shellcheck source=common.sh
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"
USAGE="scripts/teardown.sh --account <12-digit-id> [--profile <name>]"
ALLOW_ACCOUNT=1; REQUIRE_ACCOUNT=1
parse_args "$@"
check_tools
check_account

echo "About to DELETE cluster '$CLUSTER_NAME' in $AWS_REGION (account $ACCOUNT_ID)."
if [ "${ASSUME_YES:-}" != "1" ]; then
  read -r -p "Continue? [y/N] " ans
  [ "$ans" = "y" ] || { echo "Cancelled."; exit 1; }
fi

if eksctl get cluster --name "$CLUSTER_NAME" >/dev/null 2>&1; then
  eksctl utils write-kubeconfig --cluster "$CLUSTER_NAME" --kubeconfig "$KUBECONFIG" >/dev/null 2>&1 || true
  helm uninstall "$RELEASE" --namespace "$NAMESPACE" 2>/dev/null || true
  eksctl delete cluster --name "$CLUSTER_NAME" --wait
else
  echo "No cluster named $CLUSTER_NAME in $AWS_REGION."
fi
rm -rf "$ROOT/.kubeconfig" "$ROOT/.rendered"

# Read-only: the NAT gateway and its Elastic IP bill hourly, so warn if either survived.
natleft="$(aws ec2 describe-nat-gateways \
  --filter "Name=tag:aws:cloudformation:stack-name,Values=eksctl-$CLUSTER_NAME-*" \
  --query "NatGateways[?State!='deleted'].[NatGatewayId,State]" --output text 2>&1 || true)"
eipleft="$(aws ec2 describe-addresses \
  --filters "Name=tag:aws:cloudformation:stack-name,Values=eksctl-$CLUSTER_NAME-*" \
  --query "Addresses[].[AllocationId,PublicIp]" --output text 2>&1 || true)"
if [ -n "$natleft" ] || [ -n "$eipleft" ]; then
  echo "WARNING: billable networking may remain. NAT gateways: ${natleft:-none}; Elastic IPs: ${eipleft:-none}" >&2
  echo "A NAT gateway in state 'deleting' clears within minutes; re-check, or delete leftovers in the console." >&2
else
  echo "No NAT gateway or Elastic IP tagged for $CLUSTER_NAME remains."
fi

echo "Leftover check (CloudFormation stacks named eksctl-$CLUSTER_NAME-*):"
left="$(aws cloudformation list-stacks \
  --stack-status-filter CREATE_COMPLETE UPDATE_COMPLETE CREATE_FAILED DELETE_FAILED ROLLBACK_COMPLETE \
  --query "StackSummaries[?starts_with(StackName, 'eksctl-$CLUSTER_NAME-')].StackName" --output text)"
if [ -n "$left" ]; then echo "STILL PRESENT: $left" >&2; exit 1; fi
echo "None. Teardown complete."
