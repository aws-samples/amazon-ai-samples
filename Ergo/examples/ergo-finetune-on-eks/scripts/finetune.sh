#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
# Fine-tune Ergo on the GPU node of the inference sample's cluster. See the cookbook.
# Usage: scripts/finetune.sh <command> --account <12-digit-id> [--profile <name>]
#   dry-run         render every workload of the chart and validate it                              creates nothing
#   prep            pod identity and service account for the jobs; upload data/prepared to S3       no GPU cost
#   prep-check      run a short pod as that service account and test its S3 access                  no GPU cost
#   warmup          10-minute check on the GPU node: build the small stand-in model, train 40 steps
#   train           fine-tune the full model for TRAIN_STEPS steps; checkpoints are copied to S3
#   merge           merge the MERGE_CHECKPOINT adapter into a second copy of the weights on the node
#   serve-original  vLLM on the original weights                 (release ergo-ft-serve)
#   serve-merged    vLLM on the merged weights                   (release ergo-ft-serve)
#   stop <name>     remove one release: warmup | train | merge | serve
#   status          jobs, pods and releases                                                         read-only
#   logs <name>     follow the logs of warmup | train | merge | serve                               read-only
# The training and serving workloads each need all 8 GPUs: stop one before you start another.
# This script never buys or scales GPU capacity; the inference sample's scripts/gpu-nodegroup.sh does that.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=../config.env
source "$ROOT/config.env"
cd "$ROOT"

USAGE="scripts/finetune.sh dry-run|prep|prep-check|warmup|train|merge|serve-original|serve-merged|stop <name>|status|logs <name> --account <12-digit-id> [--profile <name>]"
die() { echo "$*" >&2; exit 2; }
CMD="${1:-}"; shift || true
NAME=""
case "$CMD" in
  dry-run|prep|prep-check|warmup|train|merge|serve-original|serve-merged|status) ;;
  stop|logs) NAME="${1:-}"; shift || true
    case "$NAME" in warmup|train|merge|serve) ;; *) die "Usage: $USAGE" ;; esac ;;
  *) die "Usage: $USAGE" ;;
esac
ACCOUNT_ID=""
while [ $# -gt 0 ]; do
  case "$1" in
    --account) [ $# -ge 2 ] || die "--account needs a value"; ACCOUNT_ID="$2"; shift 2 ;;
    --profile) [ $# -ge 2 ] || die "--profile needs a value"; export AWS_PROFILE="$2"; shift 2 ;;
    *) die "unknown option: $1. Usage: $USAGE" ;;
  esac
done
[[ "$ACCOUNT_ID" =~ ^[0-9]{12}$ ]] || die "--account must be exactly 12 digits. Usage: $USAGE"
[ -n "$ERGO_WEIGHTS_BUCKET" ] || die "Set ERGO_WEIGHTS_BUCKET (the bucket from the inference sample's chapter 2)."
for t in aws helm kubectl; do command -v "$t" >/dev/null 2>&1 || die "missing tool: $t"; done

WEIGHTS_URI="s3://${ERGO_WEIGHTS_BUCKET}/${ERGO_WEIGHTS_PREFIX}"
WORK_URI="s3://${ERGO_WEIGHTS_BUCKET}/${FINETUNE_PREFIX}"
IMAGE_REPO="${ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com/${FINETUNE_IMAGE_NAME}"
common=(--namespace "$NAMESPACE"
  --set "image.repository=$IMAGE_REPO" --set "image.tag=$FINETUNE_IMAGE_TAG"
  --set "serviceAccountName=$FINETUNE_SERVICE_ACCOUNT"
  --set "s3.weightsUri=$WEIGHTS_URI" --set "s3.workUri=$WORK_URI"
  --set-file "files.recipe=train/ergo_banking77_lora_mxfp4.yaml"
  --set-file "files.mergeAdapter=train/merge_adapter.py"
  --set-file "files.makeTinyCheckpoint=train/make_tiny_checkpoint.py")
warmup_values=(--set workload=train --set train.tiny=true --set train.run=warmup --set train.maxSteps=40
  --set train.checkpointEverySteps=20 --set train.validateEverySteps=20)
train_values=(--set workload=train --set "train.run=$TRAIN_RUN" --set "train.dataFile=$TRAIN_DATA_FILE" --set "train.validationFile=$TRAIN_VALIDATION_FILE" --set "train.maxSteps=$TRAIN_STEPS"
  --set "train.checkpointEverySteps=$TRAIN_CHECKPOINT_EVERY" --set "train.validateEverySteps=$TRAIN_CHECKPOINT_EVERY"
  --set-string "train.learningRate=$TRAIN_LEARNING_RATE" --set "train.rowsPerGpu=$TRAIN_ROWS_PER_GPU")
if [ -n "$TRAIN_EXTRA_ARGS" ]; then
  warmup_values+=(--set "train.extraArgs={$TRAIN_EXTRA_ARGS}"); train_values+=(--set "train.extraArgs={$TRAIN_EXTRA_ARGS}")
fi
serve_values=(--set workload=serve)
[ -n "$GPU_VLLM_IMAGE_REPO" ] && serve_values+=(--set "serve.image.repository=$GPU_VLLM_IMAGE_REPO")
merge_values=(--set workload=merge --set "merge.run=$TRAIN_RUN" --set "merge.checkpoint=$MERGE_CHECKPOINT" --set "merge.replace=$MERGE_REPLACE")

if [ "$CMD" = "dry-run" ]; then
  check() { if command -v kubeconform >/dev/null 2>&1; then kubeconform -strict -summary -; else grep -c '^kind:' | sed 's/$/ objects rendered (install kubeconform to validate them)/'; fi; }
  for w in warmup train merge serve-original serve-merged; do
    echo "== $w"
    case "$w" in
      warmup) helm template ergo-ft-warmup training/chart "${common[@]}" "${warmup_values[@]}" ;;
      train)  helm template ergo-ft-train training/chart "${common[@]}" "${train_values[@]}" ;;
      merge)  helm template ergo-ft-merge training/chart "${common[@]}" "${merge_values[@]}" ;;
      serve-original) helm template ergo-ft-serve training/chart "${common[@]}" "${serve_values[@]}" ;;
      serve-merged)   helm template ergo-ft-serve training/chart "${common[@]}" "${serve_values[@]}" --set serve.weights=merged ;;
    esac | check
  done
  exit 0
fi

acct="$(aws sts get-caller-identity --query Account --output text)" || die "Cannot call STS. Sign in first."
[ "$acct" = "$ACCOUNT_ID" ] || die "Credentials resolve to account $acct, but --account is $ACCOUNT_ID. Aborting."
[ -f "$KUBECONFIG" ] || die "No kubeconfig at $KUBECONFIG. Create the cluster with the inference sample first, or set KUBECONFIG."

# A Job can't be changed in place, so a new run replaces the old release.
fresh_install() { # <release> <helm values...>
  local release="$1"; shift
  helm uninstall "$release" --namespace "$NAMESPACE" --wait >/dev/null 2>&1 || true
  helm install "$release" training/chart "${common[@]}" "$@"
}

case "$CMD" in
  prep)
    command -v eksctl >/dev/null 2>&1 || die "missing tool: eksctl"
    for f in "$TRAIN_DATA_FILE" "$TRAIN_VALIDATION_FILE"; do [ -f "data/prepared/$f" ] || die "data/prepared/$f is missing. Run cookbook chapter 2 first."; done
    mkdir -p .rendered
    # shellcheck disable=SC2016
    envsubst '${CLUSTER_NAME} ${AWS_REGION} ${NAMESPACE} ${FINETUNE_SERVICE_ACCOUNT} ${ERGO_WEIGHTS_BUCKET} ${ERGO_WEIGHTS_PREFIX} ${FINETUNE_PREFIX}' \
      < infra/eksctl-finetune.yaml > .rendered/finetune.yaml
    kubectl get namespace "$NAMESPACE" >/dev/null 2>&1 || kubectl create namespace "$NAMESPACE"
    # Pod identities need this add-on. A new cluster does not have it; the inference sample adds it with its GPU node group.
    if ! aws eks describe-addon --cluster-name "$CLUSTER_NAME" --addon-name eks-pod-identity-agent >/dev/null 2>&1; then
      eksctl create addon --cluster "$CLUSTER_NAME" --name eks-pod-identity-agent
    fi
    if [ "$(aws eks list-pod-identity-associations --cluster-name "$CLUSTER_NAME" --namespace "$NAMESPACE" --service-account "$FINETUNE_SERVICE_ACCOUNT" --query 'length(associations)' --output text)" = "0" ]; then
      eksctl create podidentityassociation -f .rendered/finetune.yaml
    else echo "Pod identity for $NAMESPACE/$FINETUNE_SERVICE_ACCOUNT already exists"; fi
    for f in "$TRAIN_DATA_FILE" "$TRAIN_VALIDATION_FILE"; do aws s3 cp "data/prepared/$f" "${WORK_URI}data/$f" --only-show-errors; done
    aws s3 ls "${WORK_URI}data/" ;;
  prep-check)
    pod=ergo-ft-access-check
    kubectl -n "$NAMESPACE" delete pod "$pod" --ignore-not-found >/dev/null
    kubectl -n "$NAMESPACE" run "$pod" --restart=Never --image=public.ecr.aws/aws-cli/aws-cli:2.22.35 \
      --overrides="{\"spec\":{\"serviceAccountName\":\"$FINETUNE_SERVICE_ACCOUNT\"}}" --command -- sh -c "
        export AWS_REGION=$AWS_REGION
        aws s3 cp ${WEIGHTS_URI}config.json - | head -c 60; echo
        aws s3 ls ${WORK_URI}data/
        echo ok | aws s3 cp - ${WORK_URI}access-check.txt && aws s3 cp ${WORK_URI}access-check.txt - && echo 'OK: can write to the work prefix'
        if echo no | aws s3 cp - ${WEIGHTS_URI}access-check.txt 2>/dev/null; then echo 'FAIL: can write to the weights prefix'; else echo 'OK: cannot write to the weights prefix'; fi
        if aws s3 ls s3://$ERGO_WEIGHTS_BUCKET/ >/dev/null 2>&1; then echo 'FAIL: can list outside the two prefixes'; else echo 'OK: cannot list outside the two prefixes'; fi"
    kubectl -n "$NAMESPACE" wait --for=jsonpath='{.status.phase}'=Succeeded "pod/$pod" --timeout=5m || true
    kubectl -n "$NAMESPACE" logs "$pod"; kubectl -n "$NAMESPACE" delete pod "$pod" --ignore-not-found >/dev/null ;;
  warmup) fresh_install ergo-ft-warmup "${warmup_values[@]}"; echo "Follow it: scripts/finetune.sh logs warmup ..." ;;
  train)  fresh_install ergo-ft-train "${train_values[@]}"; echo "Follow it: scripts/finetune.sh logs train ..." ;;
  merge)  fresh_install ergo-ft-merge "${merge_values[@]}"; echo "Follow it: scripts/finetune.sh logs merge ..." ;;
  serve-original|serve-merged)
    helm upgrade --install ergo-ft-serve training/chart "${common[@]}" "${serve_values[@]}" \
      --set "serve.weights=${CMD#serve-}" --wait --timeout 90m
    echo "Serving. Reach it from your machine: kubectl -n $NAMESPACE port-forward svc/ergo-ft-serve-llm 8080:80" ;;
  stop) helm uninstall "ergo-ft-$NAME" --namespace "$NAMESPACE" --wait ;;
  status)
    helm list --namespace "$NAMESPACE"
    kubectl -n "$NAMESPACE" get jobs,pods -o wide ;;
  logs)
    case "$NAME" in serve) kubectl -n "$NAMESPACE" logs -f deploy/ergo-ft-serve-llm --all-containers --tail=200 ;;
      train|warmup) kubectl -n "$NAMESPACE" logs -f "job/ergo-ft-$NAME" -c train --tail=200 ;;
      *) kubectl -n "$NAMESPACE" logs -f "job/ergo-ft-$NAME" --tail=200 ;; esac ;;
esac
