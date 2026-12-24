# Part 2 — Deploy the Cascade to Amazon Bedrock AgentCore Runtime

Take the **exact same cascade** from Part 1 (Transcribe → Bedrock → Polly) and run
it as a hosted agent on **Amazon Bedrock AgentCore Runtime**. The only change is
the transport: instead of a local microphone, audio flows over a **WebSocket**.

```
 browser / client ──POST /server──▶ intermediary server (SigV4 pre-signed URL)
        │                                     │
        └───────── WS (audio) ───────────────▶│
                                              ▼
                              AgentCore Runtime  (your container)
                               GET /ping   → health
                               WS  /ws     → Transcribe → Bedrock → Polly
```

> **Heads up:** this part provisions real AWS resources and cannot be validated
> from a laptop alone. Test the container locally first (step 2), then deploy.

## Why these choices

- **WebSocket transport.** AgentCore Runtime natively supports a WebSocket served
  at the `/ws` path — a straightforward protocol for carrying bidirectional audio over a single persistent connection. `agent.py`
  exposes exactly that, plus `/ping` for health checks, on port **8080**.
- **ARM64 container.** AgentCore Runtime runs **Graviton (ARM64)** only — the
  `Dockerfile` pins `--platform=linux/arm64`.
- **No credentials in the image.** The container assumes the **execution role**,
  so the default botocore chain resolves credentials automatically. The IAM policy
  it needs is in [`iam/agentcore-execution-policy.json`](iam/agentcore-execution-policy.json).
- **Same cascade modules as Part 1.** This folder ships the same `tools.py` (the
  `get_order_status` demo tool call), `observability.py` (boundary transcript +
  per-stage latency logging), and `guardrails.py` (optional Amazon Bedrock guardrail —
  set `BEDROCK_GUARDRAIL_ID`); the `Dockerfile` copies them into the image.

## 1. Prerequisites

- Everything from the [top-level prerequisites](../README.md#prerequisites-both-parts).
- Docker with **buildx** (for ARM64 builds).
- The AWS CLI v2, and the **AgentCore CLI** (`agentcore`). Install per the
  [agentcore-cli repo](https://github.com/aws/agentcore-cli). (The older
  `bedrock-agentcore-starter-toolkit` is deprecated — use the AgentCore CLI.)

## 2. Test the container locally (before deploying)

```bash
cd part-2-agentcore
cp .env.example .env            # add temporary AWS creds for local testing only

docker buildx build --platform linux/arm64 -t cascade-voice-agent --load .
docker run --rm -p 8080:8080 --env-file .env cascade-voice-agent

# in another terminal — health check must return {"status":"healthy"}
curl http://localhost:8080/ping
```

For a full end-to-end audio test locally, connect a Pipecat WebSocket client
(the [Pipecat JS SDK](https://docs.pipecat.ai/client/introduction) with the
protobuf serializer) to `ws://localhost:8080/ws`.

## 3. Deploy to AgentCore Runtime

### Option A — AgentCore CLI (recommended)

Deploy with the AgentCore CLI (`@aws/agentcore`, requires Node.js 20+). A custom
Dockerfile deploys as a **harness**; run from `part-2-agentcore/`:

```bash
npm install -g @aws/agentcore
agentcore create --name cascade-voice-agent
agentcore add harness --name cascade-voice-agent \
  --dockerfile ./Dockerfile \
  --execution-role-arn <execution-role-arn> \
  --environment-variables '{"AWS_REGION":"us-east-2","POLLY_REGION":"us-east-1"}'
agentcore deploy
```

The AgentCore CLI is changing quickly (v0.x and v1.x differ), so confirm the
current flags with `agentcore add harness --help` and the
[CLI repo](https://github.com/aws/agentcore-cli). If you prefer version-independent
steps, use **Option B** (manual ECR + control-plane) below.

The CLI builds and pushes the image and provisions the runtime. If it did not
auto-attach the permissions, add the policy in `iam/agentcore-execution-policy.json`
to the execution role. Check deployment status and view logs in the Amazon Bedrock
AgentCore console (or run `agentcore --help` for the status and log subcommands).

### Option B — manual (ECR + API)

<details>
<summary>Expand for the manual flow</summary>

```bash
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
REGION=us-east-2   # runtime + ECR Region (Transcribe Turbo preview); Polly uses POLLY_REGION=us-east-1
REPO=cascade-voice-agent

aws ecr create-repository --repository-name $REPO --region $REGION
aws ecr get-login-password --region $REGION \
  | docker login --username AWS --password-stdin $ACCOUNT.dkr.ecr.$REGION.amazonaws.com

docker buildx build --platform linux/arm64 \
  -t $ACCOUNT.dkr.ecr.$REGION.amazonaws.com/$REPO:latest --push .
```

Then create an AgentCore Runtime (console or `aws bedrock-agentcore-control
create-agent-runtime`) pointing at the image URI, port 8080, WebSocket protocol,
and an execution role carrying the policy in `iam/`.
</details>

## 4. Connect a client

The deployed `/ws` endpoint is authenticated. The recommended pattern (and the one
AWS's reference frontend uses):

1. The browser calls a small **intermediary server** you host (e.g. `POST /server`).
2. That server uses the AWS SDK to mint an **SigV4 pre-signed WebSocket URL** with
   short-lived credentials — AWS credentials never reach the browser.
3. The browser connects directly to the pre-signed `/ws` URL and streams audio.

This keeps credential management out of the client. See the AgentCore identity docs
for pre-signed URL generation.

## 5. IAM

The runtime's execution role needs **both** a permissions policy and a trust policy.

**Permissions** — [`iam/agentcore-execution-policy.json`](iam/agentcore-execution-policy.json) grants
what the agent calls — `transcribe:StartStreamTranscription*`, `polly:SynthesizeSpeech`,
`bedrock:InvokeModel*` (scoped to Anthropic foundation models and `us.anthropic.*` inference profiles),
and `bedrock:ApplyGuardrail` for the optional guardrail — plus what the AgentCore runtime itself needs:
**pulling the container image from Amazon ECR** (`ecr:GetAuthorizationToken`, `ecr:BatchGetImage`,
`ecr:GetDownloadUrlForLayer`, `ecr:BatchCheckLayerAvailability`) and **writing Amazon CloudWatch Logs**
(`logs:CreateLogGroup`, `logs:CreateLogStream`, `logs:PutLogEvents`). Scope the ECR resource to your
image's repository and the logs resource to the runtime's log group if they differ from the file's defaults.

**Trust policy** — [`iam/agentcore-trust-policy.json`](iam/agentcore-trust-policy.json) lets
`bedrock-agentcore.amazonaws.com` assume the role (`sts:AssumeRole`), with `aws:SourceAccount` /
`aws:SourceArn` conditions to guard against the confused-deputy problem. Replace `<YOUR_ACCOUNT_ID>` before
creating the role (the `SourceArn` is scoped to your account across Regions).

Create the role with the trust policy, attach the permissions, and use its ARN as the execution role when you deploy:

```bash
aws iam create-role --role-name cascade-voice-agent-exec \
  --assume-role-policy-document file://iam/agentcore-trust-policy.json
aws iam put-role-policy --role-name cascade-voice-agent-exec \
  --policy-name cascade-voice-agent --policy-document file://iam/agentcore-execution-policy.json
```

## 6. Troubleshooting

| Symptom | Likely cause |
|---------|--------------|
| Runtime stuck `CREATING` / crash-loops | Image isn't ARM64 — rebuild with `--platform linux/arm64`. |
| Health check failing | Container must listen on `0.0.0.0:8080` and answer `GET /ping` 200. |
| `AccessDeniedException` at runtime | Execution role missing a permission in `iam/`, or Bedrock model access not enabled. |
| Connects then immediately drops | Serializer mismatch — client and server must both use the protobuf serializer. |

## 7. Clean up

```bash
agentcore remove harness --name cascade-voice-agent --yes
# then delete the ECR repository if the CLI left it behind
```

Back to [Part 1](../part-1-local-cascade/) · [top-level README](../README.md).
