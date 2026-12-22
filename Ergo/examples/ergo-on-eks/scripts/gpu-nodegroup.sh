#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
# Real Ergo on a GPU node bound to an EC2 Capacity Block, added to the cluster. See cookbook/05-reserve-gpu-capacity.md.
# Usage: scripts/gpu-nodegroup.sh <command> --account <12-digit-id> [--profile <name>]
#   offers     list Capacity Block offers for GPU_INSTANCE_TYPE in AWS_REGION (next 8 days, 24 h)   read-only
#   dry-run    render the eksctl config and the Helm manifest, run eksctl --dry-run                  read-only
#   prep       S3 gateway endpoint + pod identity and service account for the weights (no node group, no GPU cost)
#   prep-check run a short aws-cli pod as the vLLM service account and read the weights through the endpoint
#   create     prep + GPU node group at 0 nodes (before the block starts)
#   scale N    set the GPU node group to N nodes (1 when the block window opens, 0 to release)
#   arm        unattended start: schedule scale-to-1 at the reservation start time and install vLLM now (Pending until the node joins)
#   disarm     remove that scheduled start (the vLLM release stays; use delete to remove everything)
#   serve      helm install vLLM + Ergo (release GPU_RELEASE) on the GPU node and wait until ready
#   status     node group, nodes, vLLM pod and the reservation state                                read-only
#   delete     remove the vLLM release, the GPU node group and its pod identity (keeps the S3 endpoint)
# Needs GPU_CAPACITY_RESERVATION_ID, GPU_AZ and ERGO_WEIGHTS_BUCKET (env or config.env). Buying the block is a separate,
# manual, non-refundable step (cookbook/05-reserve-gpu-capacity.md, step 3); this script never buys anything.
set -euo pipefail
# shellcheck source=common.sh
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"
# shellcheck source=nvidia-plugin-fix.sh
source "$(dirname "${BASH_SOURCE[0]}")/nvidia-plugin-fix.sh"
CMD="${1:-}"; shift || true
N=""; if [ "$CMD" = "scale" ]; then N="${1:-}"; shift || true; fi
USAGE="scripts/gpu-nodegroup.sh offers|dry-run|prep|prep-check|create|arm|disarm|scale N|serve|status|delete --account <12-digit-id> [--profile <name>]"
case "$CMD" in offers|dry-run|prep|prep-check|create|arm|disarm|scale|serve|status|delete) ;; *) echo "Usage: $USAGE" >&2; exit 2 ;; esac
ALLOW_ACCOUNT=1; ALLOW_DRY_RUN=0; REQUIRE_ACCOUNT=1
echo "Region: $AWS_REGION (from your shell if exported, else config.env)"
parse_args "$@"
check_tools
check_account

if [ "$CMD" = "offers" ]; then
  s=$(date -u '+%Y-%m-%dT%H:%M:%SZ'); e=$(python3 -c "import datetime as d;print((d.datetime.now(d.timezone.utc)+d.timedelta(days=8)).strftime('%Y-%m-%dT%H:%M:%SZ'))")
  aws ec2 describe-capacity-block-offerings --instance-type "$GPU_INSTANCE_TYPE" --instance-count 1 --capacity-duration-hours 24 \
    --start-date-range "$s" --end-date-range "$e" \
    --query "CapacityBlockOfferings[].[CapacityBlockOfferingId,AvailabilityZone,StartDate,EndDate,UpfrontFee]" --output table
  exit 0
fi

need_var() { [ -n "${!1:-}" ] || { echo "Set $1 (see config.env and cookbook/05-reserve-gpu-capacity.md)." >&2; exit 2; }; }
for v in GPU_CAPACITY_RESERVATION_ID GPU_AZ ERGO_WEIGHTS_BUCKET; do need_var "$v"; done
mkdir -p "$ROOT/.rendered"; cfg="$ROOT/.rendered/gpu-cluster.yaml"
# shellcheck disable=SC2016
envsubst '${CLUSTER_NAME} ${AWS_REGION} ${K8S_VERSION} ${NAMESPACE} ${GPU_VLLM_SERVICE_ACCOUNT} ${ERGO_WEIGHTS_BUCKET} ${ERGO_WEIGHTS_PREFIX} ${GPU_INSTANCE_TYPE} ${GPU_AZ} ${GPU_ROOT_VOLUME_GB} ${GPU_CAPACITY_RESERVATION_ID}' \
  < "$ROOT/infra/eksctl-gpu.yaml" > "$cfg"
WEIGHTS_URI="s3://${ERGO_WEIGHTS_BUCKET}/${ERGO_WEIGHTS_PREFIX}"
helm_args=(upgrade --install "$GPU_RELEASE" "$ROOT/serving/chart" -f "$ROOT/serving/chart/values-ergo-vllm.yaml"
           --namespace "$NAMESPACE" --set "weights.s3.uri=$WEIGHTS_URI" --set "weights.s3.serviceAccountName=$GPU_VLLM_SERVICE_ACCOUNT")
[ -n "${GPU_VLLM_IMAGE_REPO:-}" ] && helm_args+=(--set "image.repository=$GPU_VLLM_IMAGE_REPO")

reservation() {
  aws ec2 describe-capacity-reservations --capacity-reservation-ids "$GPU_CAPACITY_RESERVATION_ID" \
    --query "CapacityReservations[0].[CapacityReservationId,InstanceType,AvailabilityZone,State,StartDate,EndDate]" --output text
}
START_ACTION="${GPU_RELEASE}-start-at-block"
asg_name() { aws eks describe-nodegroup --cluster-name "$CLUSTER_NAME" --nodegroup-name gpu --query 'nodegroup.resources.autoScalingGroups[0].name' --output text; }
vpc_id() { aws eks describe-cluster --name "$CLUSTER_NAME" --query cluster.resourcesVpcConfig.vpcId --output text; }

if [ "$CMD" = "dry-run" ]; then
  echo "== reservation"; reservation
  echo "== eksctl --dry-run (nodegroup gpu)"; eksctl create nodegroup -f "$cfg" --include gpu --dry-run >/dev/null && echo "eksctl config valid"
  echo "== helm template"; helm template "${helm_args[@]:2}" | grep -E "image:|--tool-call-parser|--reasoning-parser|--max-model-len|nvidia.com/gpu|serviceAccountName|s3\", \"sync" | sed 's/^ */  /'
  exit 0
fi
if [ "$CMD" = "status" ]; then
  echo "== reservation"; reservation
  echo "== node group"; eksctl get nodegroup --cluster "$CLUSTER_NAME" --name gpu 2>/dev/null || echo "no gpu node group"
  echo "== scheduled actions"; a=$(asg_name 2>/dev/null) && aws autoscaling describe-scheduled-actions --auto-scaling-group-name "$a" \
    --query 'ScheduledUpdateGroupActions[].[ScheduledActionName,StartTime,DesiredCapacity]' --output text || true
  echo "== nodes"; kubectl get nodes -l workload=accelerator -o wide 2>/dev/null || true
  echo "== nvidia plugin tolerations (must include accelerator)"; kubectl -n kube-system get ds nvidia-device-plugin-daemonset -o jsonpath='{.spec.template.spec.tolerations[*].key}{"\n"}' 2>/dev/null || true
  echo "== vLLM"; kubectl -n "$NAMESPACE" get pods -l "app=${GPU_RELEASE}-llm" -o wide 2>/dev/null || true
  exit 0
fi

echo "About to run '$CMD${N:+ $N}' for the GPU node group on '$CLUSTER_NAME' in $AWS_REGION (account $ACCOUNT_ID):"
echo "  $GPU_INSTANCE_TYPE in $GPU_AZ, reservation $GPU_CAPACITY_RESERVATION_ID, weights $WEIGHTS_URI"
if [ "${ASSUME_YES:-}" != "1" ]; then read -r -p "Continue? [y/N] " ans; [ "$ans" = "y" ] || { echo "Cancelled."; exit 1; }; fi
eksctl utils write-kubeconfig --cluster "$CLUSTER_NAME" --kubeconfig "$KUBECONFIG" >/dev/null

do_prep() {
    vpc=$(vpc_id)
    if [ "$(aws ec2 describe-vpc-endpoints --filters Name=vpc-id,Values="$vpc" Name=service-name,Values="com.amazonaws.$AWS_REGION.s3" --query 'length(VpcEndpoints)' --output text)" = "0" ]; then
      # Free gateway endpoint: the 626 GB weight pull goes to S3 directly instead of through the NAT gateway.
      rts=$(aws ec2 describe-route-tables --filters Name=vpc-id,Values="$vpc" --query "RouteTables[?Associations[?Main!=\`true\`]].RouteTableId" --output text)
      # shellcheck disable=SC2086
      aws ec2 create-vpc-endpoint --vpc-id "$vpc" --vpc-endpoint-type Gateway --service-name "com.amazonaws.$AWS_REGION.s3" \
        --route-table-ids $rts --tag-specifications "ResourceType=vpc-endpoint,Tags=[{Key=project,Value=ergo-on-eks},{Key=Name,Value=$CLUSTER_NAME-s3}]" \
        --query VpcEndpoint.VpcEndpointId --output text
    else echo "S3 gateway endpoint already exists in $vpc"; fi
    kubectl create namespace "$NAMESPACE" --dry-run=client -o yaml | kubectl apply -f -
    # Create the Pod Identity agent add-on once; any real error from eksctl is shown.
    if ! aws eks describe-addon --cluster-name "$CLUSTER_NAME" --addon-name eks-pod-identity-agent >/dev/null 2>&1; then
      eksctl create addon --cluster "$CLUSTER_NAME" --name eks-pod-identity-agent
    fi
    if [ "$(aws eks list-pod-identity-associations --cluster-name "$CLUSTER_NAME" --namespace "$NAMESPACE" --service-account "$GPU_VLLM_SERVICE_ACCOUNT" --query 'length(associations)' --output text)" = "0" ]; then
      eksctl create podidentityassociation -f "$cfg"
    else echo "Pod identity for $NAMESPACE/$GPU_VLLM_SERVICE_ACCOUNT already exists"; fi
}
prep_check() {
    # Same image and service account the vLLM weights init container uses; runs on any CPU node.
    pod="${GPU_RELEASE}-weights-check"
    kubectl -n "$NAMESPACE" delete pod "$pod" --ignore-not-found >/dev/null
    kubectl -n "$NAMESPACE" run "$pod" --restart=Never --image=public.ecr.aws/aws-cli/aws-cli:2.22.35 \
      --overrides="{\"spec\":{\"serviceAccountName\":\"$GPU_VLLM_SERVICE_ACCOUNT\"}}" --command -- sh -c \
      "aws sts get-caller-identity --query Arn --output text && aws s3 ls $WEIGHTS_URI --summarize --region $AWS_REGION | tail -2 && aws s3 cp ${WEIGHTS_URI}config.json - --region $AWS_REGION | head -c 200; echo; if aws s3 ls s3://$ERGO_WEIGHTS_BUCKET/ --region $AWS_REGION >/dev/null 2>&1; then echo 'FAIL: can list outside the prefix'; else echo 'OK: denied outside the prefix'; fi"
    kubectl -n "$NAMESPACE" wait --for=jsonpath='{.status.phase}'=Succeeded "pod/$pod" --timeout=5m || true
    kubectl -n "$NAMESPACE" logs "$pod"; kubectl -n "$NAMESPACE" delete pod "$pod" --ignore-not-found >/dev/null
}

case "$CMD" in
  prep) do_prep; echo "Prep done (no GPU node group). Check it: scripts/gpu-nodegroup.sh prep-check ..." ;;
  prep-check) prep_check ;;
  create)
    do_prep
    eksctl create nodegroup -f "$cfg" --include gpu
    fix_nvidia_plugin
    echo "GPU node group created at 0 nodes. When the block window opens: scripts/gpu-nodegroup.sh scale 1 ..." ;;
  scale)
    [[ "$N" =~ ^[01]$ ]] || { echo "scale takes 0 or 1" >&2; exit 2; }
    eksctl scale nodegroup --cluster "$CLUSTER_NAME" --name gpu --nodes "$N" --nodes-min 0 --nodes-max 1
    [ "$N" = "1" ] && kubectl wait --for=condition=Ready node -l workload=accelerator --timeout=30m ;;
  arm)
    asg=$(asg_name); start=$(aws ec2 describe-capacity-reservations --capacity-reservation-ids "$GPU_CAPACITY_RESERVATION_ID" --query 'CapacityReservations[0].StartDate' --output text)
    if [ "$(python3 -c "import datetime as d,sys;print(int(d.datetime.fromisoformat(sys.argv[1])>d.datetime.now(d.timezone.utc)))" "$start")" = "1" ]; then
      # EKS documents an ASG scheduled action for Capacity Block node groups created at 0. EKS adds its own scale-down 40 min before the end.
      aws autoscaling put-scheduled-update-group-action --auto-scaling-group-name "$asg" --scheduled-action-name "$START_ACTION" \
        --start-time "$start" --min-size 0 --max-size 1 --desired-capacity 1
      echo "Scheduled: $asg scales to 1 at $start"
    else
      echo "The block has already started ($start): scaling to 1 now."
      eksctl scale nodegroup --cluster "$CLUSTER_NAME" --name gpu --nodes 1 --nodes-min 0 --nodes-max 1
    fi
    fix_nvidia_plugin
    helm "${helm_args[@]}"
    echo "vLLM release $GPU_RELEASE installed; its pod stays Pending until the GPU node joins, then copies the weights and starts."
    aws autoscaling describe-scheduled-actions --auto-scaling-group-name "$asg" --query 'ScheduledUpdateGroupActions[].[ScheduledActionName,StartTime,DesiredCapacity]' --output text ;;
  disarm)
    aws autoscaling delete-scheduled-action --auto-scaling-group-name "$(asg_name)" --scheduled-action-name "$START_ACTION" && echo "Scheduled start removed." ;;
  serve)
    helm "${helm_args[@]}" --wait --timeout 90m
    echo "Ergo is serving. In-cluster endpoint: http://${GPU_RELEASE}-llm.${NAMESPACE}.svc.cluster.local (model name: ergo)" ;;
  delete)
    helm uninstall "$GPU_RELEASE" --namespace "$NAMESPACE" 2>/dev/null || true
    eksctl delete nodegroup --cluster "$CLUSTER_NAME" --name gpu --wait || true
    eksctl delete podidentityassociation --cluster "$CLUSTER_NAME" --namespace "$NAMESPACE" --service-account-name "$GPU_VLLM_SERVICE_ACCOUNT" || true
    echo "GPU pieces removed. The S3 gateway endpoint is kept (free)." ;;
esac
