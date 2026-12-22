# Cascaded Voice Agents on AWS with Pipecat — Amazon Transcribe + Amazon Polly

Build a real-time voice agent using a **cascaded architecture** on AWS, orchestrated
by [Pipecat](https://docs.pipecat.ai/). This sample makes **Amazon Transcribe**
(speech-to-text) and **Amazon Polly** (text-to-speech) the headline, with
**Amazon Bedrock** (Claude) as the reasoning step in the middle.

> **Note:** This sample is for demonstration and learning purposes only and is **not intended for production use as-is**. It makes billed AWS API calls. Before deploying, review and test it against your own security, compliance, and operational requirements — including scoping the IAM policy in `part-2-agentcore/iam/` to your specific resources and adding authentication and authorization to the Part 2 WebSocket endpoint.

![Cascaded voice agent architecture](assets/architecture.png)

```
  🎙  speech
   │
   ▼
┌──────────────────┐   text    ┌──────────────────┐   text   ┌──────────────────┐
│ Amazon Transcribe │ ───────▶ │  Amazon Bedrock   │ ──────▶ │   Amazon Polly    │
│      (STT)        │          │   Claude (LLM)    │         │      (TTS)        │
└──────────────────┘          └──────────────────┘         └──────────────────┘
                                                                     │  audio
                                                                     ▼
                                                                  🔊 speech
```

Every arrow above is **inspectable text**. That text boundary — not raw latency —
is the real advantage of a cascaded pipeline over an end-to-end speech-to-speech
(S2S) model:

- **Observability & debugging.** When the agent says something wrong, you can see
  whether it *misheard* (STT), *misreasoned* (LLM), or *misspoke* (TTS).
- **Control.** Tool calls, retrieval, PII redaction, guardrails, and logging all
  live in the text layer between the stages.
- **Swappability.** Each stage is an independent component. Change the voice, the
  model, or the recognizer without touching the rest of the pipeline.
- **Per-component cost control.** Downgrade the LLM, shorten responses, or pick a
  cheaper Polly engine independently.

> S2S models still win on paralinguistic expressivity (tone, emotion) and
> single-vendor simplicity. This sample is about when the text boundary matters
> more — regulated workloads, tool-heavy agents, and anything you need to audit.

## What you'll build

| Part | Transport | Where it runs | Folder |
|------|-----------|---------------|--------|
| **Part 1 — Local** | Laptop mic & speakers | Your machine | [`part-1-local-cascade/`](part-1-local-cascade/) |
| **Part 2 — AgentCore** | WebSocket (`/ws`) | Amazon Bedrock AgentCore Runtime | [`part-2-agentcore/`](part-2-agentcore/) |

Both parts use the **identical cascade wiring** — the only thing that changes is
the Pipecat *transport* that moves audio in and out. Start with Part 1 to get the
agent talking on your laptop in minutes, then deploy the same pipeline to the
cloud in Part 2.

## Get the code

```bash
git clone https://github.com/aws-samples/amazon-ai-samples.git
cd amazon-ai-samples/speech-to-text/use-cases/cascading-voice-agent/pipecat-local-agentcore-transcribe-bedrock-polly
```

## Prerequisites (both parts)

- An AWS account with access to **Amazon Transcribe**, **Amazon Polly**, and
  **Amazon Bedrock**. This sample defaults Transcribe and Bedrock to `us-east-2`
  and Amazon Polly to `us-east-1` (see [Amazon Transcribe Turbo](#amazon-transcribe-turbo) below for why).
- **Bedrock model access enabled** for an Anthropic Claude model. Enable it in the
  Bedrock console under *Model access*, then confirm the inference profile id with:
  ```bash
  aws bedrock list-inference-profiles --region us-east-2
  ```
- **Python 3.11–3.13.** (Pipecat does not yet list Python 3.14 as supported —
  create your virtual environment with a 3.13 interpreter.)
- AWS credentials resolvable by the default chain (`aws configure`, SSO, or env
  vars).

## Amazon Transcribe Turbo

This sample defaults Transcribe to **`us-east-2`**, where **Amazon Transcribe Turbo**
streaming is in **public preview** (as of November 25, 2026). Turbo is the
next-generation Transcribe model; it is applied **automatically** to streams in a
Region where it's enabled — no code or SDK change, and there is no model selector.
See the [What's New post](https://aws.amazon.com/about-aws/whats-new/2026/11/transcribe-turbo-preview/).

Two things to keep in mind:

- **Written-form output.** Turbo returns numbers, dates, phone numbers, and IDs in
  written form (for example "nine dogs", `3/16/2022`, `(212) 555-0182`). Anything
  that parses transcript text — including tool-call arguments — should be tested
  against that. The `get_order_status` demo handles it by asking the model (in the
  `order_id` schema description) to strip spaces, hyphens, and punctuation from the
  ID before calling the tool.
- **Turn-taking.** Turbo adds semantic turn-taking and runtime ASR hints, but
  Pipecat's Transcribe service doesn't surface them yet, so this sample uses
  **Silero VAD** for turn detection. Those two features are shown in the
  [JavaScript Turbo feature sample](https://github.com/aws-samples/amazon-ai-samples/tree/main/speech-to-text/turbo/features/javascript).

> **Regions:** Amazon Polly generative and neural voices are **not** available in
> `us-east-2`, so this sample runs Polly in **`us-east-1`** (`POLLY_REGION`) while
> Transcribe and Bedrock run in `us-east-2`. If you don't need Turbo, set all three
> to one Region; to keep a single Region *with* Turbo, point `POLLY_ENGINE` at the
> `standard` engine (lower quality).

## Two Transcribe + Polly behaviors to know

1. **Pipecat's Transcribe service sends audio at 8 kHz or 16 kHz.** Amazon Transcribe
   streaming itself accepts 8000–48000 Hz, but Pipecat's `AWSTranscribeSTTService`
   sends at 8 kHz or 16 kHz. Since **Pipecat 1.16** the base STT service *resamples*
   any other pipeline rate to 16 kHz before sending, so a 16 kHz pipeline simply
   avoids an extra resampling step. (On Pipecat ≤ 1.15 a mismatched rate was
   relabeled 16 kHz *without* resampling, which degraded accuracy — this sample
   requires 1.16+.)
2. **Polly `pitch` is standard-engine only.** With the `neural` or `generative`
   engines (and generative is the default here), any `pitch` setting is silently
   dropped. Use `rate` and `volume` for prosody on those engines.

## Repository layout

```
pipecat-local-agentcore-transcribe-bedrock-polly/
├── README.md                     ← you are here
├── .gitignore
├── assets/
│   └── architecture.png
├── part-1-local-cascade/         ← run the cascade on your laptop
│   ├── README.md
│   ├── bot.py
│   ├── tools.py                  ← get_order_status demo tool
│   ├── observability.py          ← BoundaryLogger + MetricsLogger
│   ├── guardrails.py             ← optional Amazon Bedrock guardrail
│   ├── requirements.txt
│   └── .env.example
└── part-2-agentcore/             ← deploy the cascade to AgentCore Runtime
    ├── README.md
    ├── agent.py
    ├── tools.py
    ├── observability.py
    ├── guardrails.py
    ├── requirements.txt
    ├── Dockerfile
    ├── .env.example
    └── iam/agentcore-execution-policy.json
```

## Where this is going next

The cascade is transport-agnostic, so the same pattern ports to other Pipecat
transports — a browser, a phone call, or a local microphone — with minimal
change, keeping Transcribe + Polly + Bedrock in place.

## Related samples

For other frameworks running the same Amazon Transcribe → Amazon Bedrock → Amazon Polly cascade
(Pipecat with a browser client on AgentCore, Pipecat with WebRTC or Daily, LangChain, and LiveKit),
see [`text-to-speech/use-cases/cascading-voice-agent/`](../../../../text-to-speech/use-cases/cascading-voice-agent/).
This sample focuses on the text boundaries between stages: boundary transcript logging, per-stage
latency metrics, a tool call, and an optional Amazon Bedrock guardrail, starting from a laptop microphone.

## License

This sample is licensed under the MIT-0 License. See the [LICENSE](../../../../LICENSE) file.
