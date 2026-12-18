# 9. Run it day to day

[Home](../README.md) · previous: [8. Use Ergo from your application](08-use-ergo-from-your-application.md) · next: [10. Clean up](10-clean-up.md)

The commands for looking at a running deployment, changing it, and fixing known failures. Use it as a reference.

## Look at it

Use these commands to inspect a running deployment. Each one stands alone. In the sixth, replace `<pod>` with the pod name that the
fourth prints:

```bash
scripts/gpu-nodegroup.sh status --account $A                                 # block, node group, node, pod, in one view
kubectl get nodes -l workload=accelerator -o wide                            # is the GPU node there
kubectl get node -l workload=accelerator -o jsonpath='{.items[0].status.allocatable.nvidia\.com/gpu}'    # expect 8
kubectl -n ergo-demo get pods -l app=ergo-gpu-llm                            # RESTARTS above 0 means it is crash-looping
kubectl -n ergo-demo logs deploy/ergo-gpu-llm -c server --tail=50            # what vLLM is doing now
kubectl -n ergo-demo logs <pod> -c server --previous --tail=40               # the error of the last failed start
helm -n ergo-demo history ergo-gpu                                           # every change you have made
```

**Example output** of the last command. Each revision is one change to the serving settings; the last one is `deployed`:

> `$ helm -n ergo-demo history ergo-gpu`<br>
> `REVISION  UPDATED                   STATUS      CHART              DESCRIPTION`<br>
> `1         Thu Dec 10 08:49:49 2026  superseded  llm-serving-0.1.0  Install complete`<br>
> `...`<br>
> `6         Sat Dec 12 08:43:42 2026  superseded  llm-serving-0.1.0  Upgrade complete`<br>
> `7         Sat Dec 12 08:49:17 2026  deployed    llm-serving-0.1.0  Upgrade complete`

## Change a serve flag

1. Edit [`serving/chart/values-ergo-vllm.yaml`](../serving/chart/values-ergo-vllm.yaml).
2. Apply it:

   ```bash
   scripts/gpu-nodegroup.sh serve --account $A
   ```

Helm replaces the pod. The weights stay on the node's disk, so the new pod only re-checks the files before vLLM starts again: about 2 minutes
About 2 min 17 s (137 s) from vLLM start to Ready, plus the weights re-check by the init container, which we did not time. Requests fail while the pod restarts; there is one replica.

Before you restart with a flag you have not used: read what the pull request that added Ergo to vLLM
([#71117](https://github.com/vllm-project/vllm/pull/71117)) tested. The Ergo recipe pull request
([#71113](https://github.com/vllm-project/vllm/pull/71113)) lists the serve flags.

## Known failures and their fixes

| What you see | Cause | Fix |
|---|---|---|
| vLLM restarts on every start; log ends with `Failed to initialize the TMA descriptor` and `CUDA error: an illegal memory access was encountered` | tensor parallel without expert parallel: vLLM's own expert routine then runs on experts cut into slices | keep `--enable-expert-parallel` |
| vLLM sits on "Running FlashInfer autotune" for minutes and logs "No available shared memory broadcast block found" | `--moe-backend=marlin` was removed, so vLLM is tuning its own expert routine | wait: it takes about 6 minutes to become Ready |
| A tool call comes back as plain text, for example `{"order_id":"O-51809"}`, with no `tool_calls` | at high load about 1 call in 100 lost its tool-call wrapper in the tool-call test | have the client retry when it expected a tool call and got none |
| vLLM refuses to start with `--moe-backend=triton` | that routine cannot run Ergo's expert layer type | use `marlin` |
| After a crash, the new pod is `Pending` and the node offers 6 GPUs | the crash raised an NVIDIA error (Xid 94) and the device plugin marked two healthy GPUs unhealthy | `kubectl -n kube-system delete pod -l name=nvidia-device-plugin-ds`; all 8 return within a minute |
| The GPU node shows 0 GPUs from the start | the device plugin does not tolerate the node's taint | `scripts/gpu-nodegroup.sh create` patches this; run it again |
| Every restart takes 30 minutes | the weights are in pod scratch space and are copied again | keep `weights.hostPath` in the values file |
| Nobody notices that vLLM is not Ready | the start is automated and nothing alerts | run `scripts/gpu-day.sh --only wait`. Chapter 4's Prometheus has the rule `VllmNotReady` (GPU node up, vLLM silent for 60 minutes); it shows as firing in Prometheus and Grafana, and pages nobody unless you add Alertmanager. Not yet tested on a real failure |
| Replies are empty or cut off | `max_tokens` too small for a model that thinks first | 1,024 or more |
| HTTP 400 "custom tools with a grammar format are not supported" | a client sent a grammar-format tool, as Codex's `apply_patch` does | switch that tool off in the client |
| The port-forward stops answering | port-forwards drop | start it again |
| The node disappears 40 minutes before the block ends | EKS scales Capacity Block node groups down by design | finish and save your results an hour before the end |

## Security checklist

| Item | State in this cookbook | For longer-lived use |
|---|---|---|
| Model endpoint | internal Service, no load balancer, no ingress | keep it that way; add an authenticating gateway before sharing it |
| vLLM authentication | none | required before any shared use |
| Weights | private, encrypted bucket; readable by one service account, one prefix | add a bucket policy that denies non-TLS access if your standard requires it |
| Pods and AWS credentials | pods on the GPU and sandbox nodes cannot use the node's credentials | keep `disablePodIMDS` |
| Cluster API endpoint | public, protected by IAM | restrict the allowed addresses or make it private |
| Dashboards | internal only; Kubecost and Jaeger have no login | do not publish them; use the port-forward |
| Coding-agent sandbox | no Kubernetes token, no AWS credentials, network locked to Ergo and DNS | keep the lock on for any score you report |

## Cost levers

- **Keep the GPUs busy.** The node costs the same idle. Batch work, more parallel requests and a shared endpoint all lower the cost
  per token.
- **Scale the small things down.** Sandbox nodes are only needed during the coding-agent test. The observability node can go when you
  have saved the data.
- **Do not leave a NAT gateway behind.** It bills by the hour until the cluster is deleted; chapter 10 checks for it.
