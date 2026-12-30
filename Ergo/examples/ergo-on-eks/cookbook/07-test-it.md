# 7. Test it

[Home](../README.md) · previous: [6. Serve Ergo with vLLM](06-serve-ergo-with-vllm.md) · next: [8. Use Ergo from your application](08-use-ergo-from-your-application.md)

Evidence that your deployment works, and reference numbers to compare it with: a smoke check, speed under load, behaviour with long prompts,
and a score from a coding agent fixing real bugs.

## Time and cost

- Under 2 hours for everything once Ergo is Ready. The coding-agent test is the long one, at about an hour.
- The coding-agent test needs sandbox nodes: m7i.2xlarge at about $0.40 an hour each, three of them for the default settings.

## Before you start

Set the hourly price of your GPU node once. The tests use it to turn time into cost. Divide your block's total price by its hours, or
take the hourly rate from the [Capacity Blocks pricing page](https://aws.amazon.com/ec2/capacityblocks/pricing/):

```bash
export GPU_HOURLY_USD=113.67        # example: p6-b200.48xlarge; replace with your own rate
```

## Step 1: Run the serving scenarios

Run both commands, one after the other:

```bash
RELEASE=ergo-gpu scripts/run-scenarios.sh --model ergo --stand-in 0 --yes \
  --node-hourly-usd $GPU_HOURLY_USD --target-label "Ergo on $GPU_INSTANCE_TYPE (vLLM)" \
  --server-ctx 131072 --concurrency 1,4,16,32 \
  --max-tokens 1024 --check-max-tokens 1024 --sweep-max-tokens 2048 --ladder-max-tokens 256

# long prompts
RELEASE=ergo-gpu scripts/run-scenarios.sh --model ergo --stand-in 0 --yes --run S7 \
  --node-hourly-usd $GPU_HOURLY_USD --target-label "Ergo on $GPU_INSTANCE_TYPE (vLLM), context ladder" \
  --server-ctx 131072 \
  --ctx-tokens 1000,8000,32000,64000,100000,115000 --ladder-max-tokens 2048 --ladder-reps 3
```

Reports land in `reports/` on your machine as Markdown, HTML and JSON. Open the `.html` file in your browser. The summary file has one
verdict (PASS, WARN or FAIL) per scenario that ran.

**Example output** (the last lines of the run):

> `[18] run 3/3`<br>
> `report: reports/scenarios-20261212T180109Z.md`<br>
> `html: reports/scenarios-20261212T180109Z.html`<br>
> `summary: reports/summary-20261212T180109Z.md`

> **Keep the token limits in that command.** Ergo thinks before it answers. With the runner's built-in limits (16 to 512 tokens) it
> spends the whole limit on thinking and every tool-call check fails: 0 of 5 valid tool calls at 64 tokens, 5 of 5 at 1,024, on the
> same questions.

Results to read with care: **S8 (prefix cache)** shows FAIL in the sample report. The runner times the first answer token, and Ergo thinks first, so the time to the first token hardly changes between a warm and a cold prefix (6.25 s against 5.69 s on turn 6, a ratio of 0.9). Judge caching by the dashboard instead. **S1 (start-up)** shows PASS: 859 s from pod creation to Ready, of which 714 s was the weights init and 137 s from server start to Ready.

## Step 2: Run the coding-agent test

A coding tool, OpenAI's Codex CLI, works on 24 real GitHub issues from SWE-bench Verified with Ergo as its model. Each issue's hidden
tests decide whether the fix counts. The test's Kubernetes namespace, node label, log lines and report files carry the short id `s12`.

Do the seven sub-steps in order.

**2.1 Create the sandbox (once).** Run:

```bash
scripts/coding-agent-infra.sh up --account $A
```

It adds a node group named `sandbox` with one m7i.2xlarge, and the namespace `s12`.

**2.2 Check that task pods cannot reach the node's AWS credentials.** The task pods run commands chosen by a model, so the instance
metadata hop limit must be 1. Run:

```bash
LT_ID=$(aws eks describe-nodegroup --cluster-name ergo-on-eks --nodegroup-name sandbox \
  --query nodegroup.launchTemplate.id --output text)
LT_VER=$(aws eks describe-nodegroup --cluster-name ergo-on-eks --nodegroup-name sandbox \
  --query nodegroup.launchTemplate.version --output text)
aws ec2 describe-launch-template-versions --launch-template-id $LT_ID --versions $LT_VER \
  --query 'LaunchTemplateVersions[0].LaunchTemplateData.MetadataOptions'
```

**Expected output**:

> `{`<br>
> `    "HttpTokens": "required",`<br>
> `    "HttpPutResponseHopLimit": 1`<br>
> `}`

If the hop limit is not 1, add a launch template version that sets it before you go on.

**2.3 Add sandbox nodes.** Each task asks for 1.5 CPU and one m7i.2xlarge fits about 4 tasks, so 12 tasks at a time need 3 nodes.
Run:

```bash
aws eks update-nodegroup-config --cluster-name ergo-on-eks --nodegroup-name sandbox \
  --scaling-config minSize=1,maxSize=3,desiredSize=3
```

To stay on 1 node, skip this sub-step and use `--parallel 4` in 2.6.

**2.4 Build the task file (once).** The task files are not stored in this repository. This command builds them from the public
SWE-bench Verified dataset on Hugging Face. Run:

```bash
uv run --with-requirements bench/coding-agent/requirements.txt bench/coding-agent/build_tasks.py \
    --ids-file bench/coding-agent/task-ids-24.txt --out bench/coding-agent/tasks.json
```

**Expected output** (the last line, shortened):

> `wrote bench/coding-agent/tasks.json: 24 tasks; difficulty {'<15 min fix': 16, '15 min - 1 hour': 8}; repos {'django/django': 5, ...}`

**2.5 Run a canary on 2 tasks.** It takes about 10 minutes and shows that the agent can reach Ergo. The first run also downloads
Codex's model list from GitHub once and checks it against a pinned checksum. Run:

```bash
scripts/run-coding-agent.sh --limit 2 --attempts 1 --target-label "Ergo on $GPU_INSTANCE_TYPE, canary"
```

Go on only if the last line says at least `first try 1/2`. If it says `0/2`, see Troubleshooting.

**2.6 Run all 24 tasks.** It takes about an hour. Run:

```bash
scripts/run-coding-agent.sh --parallel 12 --target-label "Ergo on $GPU_INSTANCE_TYPE, agent network locked"
```

**Example output** (the lines in between are one per bug):

> `[S12] 24 tasks, 12 in parallel, up to 2 attempts each; model ergo at http://ergo-gpu-llm.ergo-demo.svc.cluster.local; agent internet access: blocked`<br>
> `[S12] pytest-dev__pytest-7490 attempt 1: started job s12-182507-pytest-dev--pytest-7490-a1`<br>
> `[S12] sympy__sympy-22914 attempt 1: RESOLVED (155 s, 4092 tokens out)`<br>
> `[S12] sympy__sympy-21847 attempt 1: RESOLVED (178 s, 4787 tokens out)`<br>
> `...`<br>
> `[S12] matplotlib__matplotlib-25479 attempt 2: GRADED (518 s, 23458 tokens out)`<br>
> `[S12] first try 19/24, with retry 19/24`<br>
> `report: reports/s12-20261212T182507Z.md`

The first line must say `agent internet access: blocked`. `RESOLVED` means the hidden tests passed; `GRADED` means the patch was
tested and did not pass; `NO PATCH` means the agent changed nothing or ran out of time. The last `[S12]` line is the score.

**2.7 Scale the sandbox back down.** When the test has finished, run:

```bash
aws eks update-nodegroup-config --cluster-name ergo-on-eks --nodegroup-name sandbox \
  --scaling-config minSize=1,maxSize=3,desiredSize=1
```

Optional: to run a larger sample, build a second task file and pass it to the runner. Run both commands:

```bash
uv run --with-requirements bench/coding-agent/requirements.txt bench/coding-agent/build_tasks.py --n 100 --seed 13 \
    --exclude-file bench/coding-agent/tasks.json --exclude-repos psf/requests --out bench/coding-agent/tasks-extra-100.json
scripts/run-coding-agent.sh --tasks bench/coding-agent/tasks-extra-100.json --parallel 12 --attempts 1 --target-label "100 more bugs"
```

Docker Hub allows 100 image pulls an hour from one address, and every task pulls its own image, so 12 at a time is about as fast as
this can go without a registry mirror.

Per task you get a folder `reports/s12-<time>/<task>/attempt-1/` with the agent's transcript, its patch, the test log and the result.
`python3 scripts/coding_agent_report.py reports/s12-<time> --node-hourly-usd <price>` builds one page of notes on the run: how the test
works, what the GPU node did (wall time, tokens, node cost), a few bugs worked through with the issue, the commands the agent ran, its
patch and the grade, a collapsed table of the other bugs, and what went wrong.

Runner settings worth knowing (`scripts/run-coding-agent.sh --help` lists all of them):

| Flag | Default | Notes |
|---|---|---|
| `--ctx` | 131072 | must not exceed the server's `--max-model-len` |
| `--parallel` | 3 | tasks at once; 8 to 16 keeps the GPUs busier and lets the prefix cache work |
| `--attempts` | 2 | a second attempt runs only when the first did not pass, so the report has a first-try and a with-retry rate |
| `--agent-timeout` | 1800 s | per attempt; Codex exit code 124 in the report means it hit this limit |
| `--egress` | locked | `open` gives the agent internet access and makes the score meaningless |

What to know about the score:

- **The agent's network is locked by default**, and that is what makes the score valid. An init container adds firewall rules the
  agent cannot change; the agent pod reaches only Ergo and cluster DNS; the patch is graded in a separate, clean pod. In a run whose report is not included here, internet
  access gave 22 of 24, because the agent looked up the real projects and their fixes in 18 of the 24 tasks.
  A score from `--egress open` is not a measure of the model.
- **Two tasks cannot pass in this sandbox** (`psf__requests-1766`, `psf__requests-2317`): their tests call an outside website. Count
  out of 22 if you want to exclude them.
- **Expect a point or two of variation** between runs: in three runs on the same 24 tasks (reports not included) the first-try score was 19, 18 and 17 (19, 18
  and 18 with one retry).
- **An attempt that stops at the 30-minute limit still counts.** Its token count can be missing from the report, because Codex prints
  its usage only when a turn finishes.
- **A larger sample gave about the same rate.** The 24 tasks lean easy. A run on 100 more, drawn at random from SWE-bench
  Verified (one attempt each, 12 at a time, network locked), gave **77 of 100** in 128 minutes, $2.42 of GPU time per attempt ($242 for the run)
  ([report](../sample-reports/coding-agent-100-bugs-report.html)). In that report, 16 attempts hit the agent's 30-minute limit and have no token count.
- **Cost of one 24-task run** (run note, report not included): about 66 minutes of the GPU node, about $125 at $113.67 an hour. The GPUs were far from full.

### Inside a task pod

Each attempt at a task is one Kubernetes Job on a sandbox node.

| Part of the pod | What it does |
|---|---|
| Init container 1 | downloads the Codex CLI binary from GitHub and checks its SHA-256 |
| Init container 2 | adds firewall rules that the agent cannot change: the pod reaches only Ergo and cluster DNS |
| Agent container | the task's own SWE-bench image, with the repository checked out at the buggy commit. `agent-run.sh` writes Codex's configuration (endpoint, model `ergo`, 131,072-token context, Responses API), runs `codex exec` on the issue, and saves `git diff` as the patch |
| Grading pod | a fresh container of the same image applies the patch and runs the task's hidden tests, so nothing the agent left behind counts |

Guardrails: no Kubernetes token and no AWS credentials in the pod, 1.5 CPU per task, 30 minutes for the agent, and sandbox nodes only.
The runner on your machine reads the result, the patch and the transcript from the pod logs.

### How Codex calls Ergo

1. Codex sends `POST http://ergo-gpu-llm.ergo-demo.svc.cluster.local/v1/responses` with the model name `ergo`, the conversation so far
   and its tools.
2. Cluster DNS resolves the Service name, and the Service forwards the request to the vLLM pod on port 8080.
3. vLLM takes everything it has already seen from the prefix cache and computes only the new turn. Ergo generates on 8 GPUs. The
   reasoning parser separates the thinking, and the tool-call parser turns tool text into function calls.
4. Codex runs the tool in the pod, for example `rg`, `pytest` or a file edit, appends the result, and sends the whole conversation
   again. This repeats until Codex is done.
5. The patch is graded by the hidden tests, and the runner writes PASS or FAIL into the report.

## Step 3: Run the high-volume tool-call test

This test imitates an agent system that makes many small tool calls: each task is one conversation of 40 work items, and each item
needs exactly one correct tool call.

Start a port-forward, then run the test:

```bash
kubectl -n ergo-demo port-forward --address 127.0.0.1 svc/ergo-gpu-llm 8000:80 &
python3 bench/toolcall_fanout.py --endpoint http://127.0.0.1:8000 --model ergo --calls 40 --concurrency 1,8,32 \
    --metrics-url http://127.0.0.1:8000/metrics --node-hourly-usd $GPU_HOURLY_USD --label "Ergo on $GPU_INSTANCE_TYPE"
```

**Example output**:

> `[tool calls] 1 tasks x 40 calls: 40/40 valid, 0.4 calls/s, p50 2.22s p99 3.87s, fan-out p50 93s, waiting max 0.0`<br>
> `[tool calls] 8 tasks x 40 calls: 319/320 valid, 2.5 calls/s, p50 3.05s p99 4.94s, fan-out p50 120s, waiting max 1.0`<br>
> `[tool calls] 32 tasks x 40 calls: 1271/1280 valid, 7.0 calls/s, p50 4.31s p99 7.86s, fan-out p50 169s, waiting max 3.0`<br>
> `tool calls: 1630/1640 valid; broken JSON 0; fan-outs finished 41/41.`

The report shows three checks. Broken JSON: 0, PASS. Fan-outs finished: all 41, PASS. Right tool and values: 1,630 of 1,640, FAIL,
because the rule is zero misses. The 10 misses (9 with no tool call, 1 wrong value) were nearly all at 32 tasks, where Ergo's correct
arguments came back as plain text without the tool-call wrapper. Retry such calls in your app (see [chapter 8](08-use-ergo-from-your-application.md)).

## Optional: run every step with one command

Run all steps:

```bash
scripts/gpu-day.sh --account $A --node-hourly-usd $GPU_HOURLY_USD
```

It runs the steps above in order and stops at the first one that fails. `--from STEP` continues after a fix, `--only STEP[,STEP]` runs
single steps, `--dry-run` prints the commands.

Use `--dry-run` first to see exactly what it will run.

| Step | What it checks | Reference result (one p6-b200.48xlarge) |
|---|---|---|
| `wait` | vLLM is Ready | Ready, about 2 min 17 s (137 s) from vLLM start to Ready |
| `smoke` | one question, one correct answer | 2.5 s |
| `scenarios` | tool calls, speed at 1 to 32 requests at once, prefix cache, accuracy spot checks | first run: S4 5 of 5, S5 pass, S18 5 of 5; 60 / 163 / 411 / 723 output tokens/s at 1 / 4 / 16 / 32 requests |
| `scenarios`, later run (`--max-num-seqs=32`) | the same scenarios | 62 / 173 / 536 / 883 output tokens/s at 1 / 4 / 16 / 32 streams ([sweep report](../sample-reports/max-num-seqs-sweep-report.html)) |
| `gate` | five checks: start-up, chat and streaming, reasoning, one tool call, streaming tool call | 5 of 5 pass |
| `ladder` | long prompts, 1,000 to 115,000 tokens | first run: first answer token (thinking included) in 3.7 s at 1,000 tokens, about 11.2 s at about 113,000 ([report](../sample-reports/long-prompt-latency-report.html)) |
| `canary` | the coding agent on 2 bugs | first run: 2 of 2 |
| `canary`, later run (`--max-num-seqs=32`) | the same 2 bugs | 1 of 2 on the first try (a 2-bug test, so this is noise) |
| `s12` | the coding agent on 24 bugs | run notes, reports not included: first try 19, 18 and 17 of 24 in three runs with the network locked (19, 18 and 18 with one retry); 66, 53 and 113 minutes. On 100 more bugs picked at random: 77 of 100 |

## Validation

A successful test run ends with these two results:

- `reports/summary-<time>.md` shows PASS for S4, S5 and S18.
- The coding-agent report (`reports/s12-<time>.md`) says "Internet access for the agent: blocked" and "Commands that tried to use the
  internet: 0".

## Sample reports

Reports from the reference configuration are in [`sample-reports/`](../sample-reports/), so that you can compare your own.
**To read a report, download the `.html` file and open it in your browser.** GitHub shows an `.html` file as source code.

| Report | What it shows |
|---|---|
| [`serving-scenarios-report.html`](../sample-reports/serving-scenarios-report.html) | tool calls, speed at 1 to 32 requests at once, prefix cache, accuracy checks |
| [`long-prompt-latency-report.html`](../sample-reports/long-prompt-latency-report.html) | time to the first answer token for prompts of 1,000 to 115,000 tokens |
| [`tool-call-test-report.html`](../sample-reports/tool-call-test-report.html) | 1,640 tool calls at 1, 8 and 32 parallel tasks |
| [`coding-agent-100-bugs-report.html`](../sample-reports/coding-agent-100-bugs-report.html) | the coding agent on 100 bugs: 77 resolved, with time, tokens and result for every bug |
| [`max-num-seqs-sweep-report.html`](../sample-reports/max-num-seqs-sweep-report.html) | `--max-num-seqs` 16, 32, 64, 128 and 256 compared: tokens per second, time to first token, cost, pick. |
| [`gate-checks-report.md`](../sample-reports/gate-checks-report.md) | the five gate checks: 5 of 5 pass |

> To download a report, open its page on GitHub and use the **Download raw file** button. From a clone you can also open one
> directly, for example `open sample-reports/serving-scenarios-report.html` on macOS (`xdg-open` on Linux, `start` on Windows). The
> reports are single files and load nothing from the internet.

The coding-agent report here is a set of notes in summary form. For four bugs it shows counts, the grade and links to the public sources,
and it leaves out the issue text, the agent's commands and the patch, because they belong to the projects under test. A short table covers
the rest. To get the full version, run `scripts/coding_agent_report.py` without `--summary-only` on your own run directory and read it
locally. Add `--summary-only` when you want a version like this one that you can share.

## Troubleshooting

| What you see | Likely cause | Fix |
|---|---|---|
| Tool-call checks fail, replies are empty | token limits too small for a model that thinks first | use the limits in the scenarios command above |
| Coding-agent tasks time out before they start | too few sandbox nodes for `--parallel` | add nodes or lower `--parallel`; job time limits count from creation |
| The canary resolves 0 of 2 | the endpoint or the mode is wrong | read `reports/s12-<time>/<task>/attempt-1/agent.jsonl`; check that vLLM is Ready (chapter 6) and that you did not change `--endpoint` |
| HTTP 400 from vLLM about "custom tools with a grammar format" | Codex's `apply_patch` tool is on | do not pass `--apply-patch-tool freeform` |
