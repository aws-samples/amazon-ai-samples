#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
# eksctl (re)installs the NVIDIA device plugin DaemonSet on every GPU node group create, tolerating only nvidia.com/gpu and
# with no node affinity. The GPU node carries taint accelerator=true:NoSchedule, so without this patch the plugin skips it,
# the node advertises 0 GPUs and vLLM stays Pending. Also keeps the plugin off CPU nodes (it crash-loops there).
# Sourced by gpu-nodegroup.sh; safe to run any number of times.
fix_nvidia_plugin() {
  kubectl -n kube-system patch daemonset nvidia-device-plugin-daemonset --type=strategic -p '{"spec":{"template":{"spec":{
    "tolerations":[{"key":"nvidia.com/gpu","operator":"Exists","effect":"NoSchedule"},{"key":"accelerator","operator":"Exists","effect":"NoSchedule"}],
    "affinity":{"nodeAffinity":{"requiredDuringSchedulingIgnoredDuringExecution":{"nodeSelectorTerms":[
      {"matchExpressions":[{"key":"workload","operator":"In","values":["accelerator"]}]}]}}}}}}}' >/dev/null
  echo "NVIDIA device plugin: tolerates the accelerator taint, runs only on GPU nodes"
}
