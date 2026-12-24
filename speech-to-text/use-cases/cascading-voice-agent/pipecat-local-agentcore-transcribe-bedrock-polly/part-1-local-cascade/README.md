# Part 1 — Local Cascaded Voice Agent

Run a full **Amazon Transcribe → Amazon Bedrock (Claude) → Amazon Polly** voice
agent on your laptop, using your microphone and speakers. No browser, phone
number, or WebRTC account required.

## 1. Prerequisites

- Python **3.11–3.13** (Python 3.14 not yet listed as supported — see the top-level README).
- AWS credentials with access to Transcribe, Polly, and Bedrock, and Bedrock
  model access enabled for your Claude inference profile.
- A working microphone and speakers.
- **PortAudio** (needed by `pyaudio`, the local audio transport):
  - **macOS:** `brew install portaudio`
  - **Debian/Ubuntu:** `sudo apt-get install portaudio19-dev`
  - **Windows:** nothing to install — `pip` uses a prebuilt `pyaudio` wheel.

## 2. Set up

```bash
cd part-1-local-cascade

# Create a 3.13 virtual environment
python3.13 -m venv .venv
# macOS/Linux:
source .venv/bin/activate
# Windows (Git Bash):
# source .venv/Scripts/activate

pip install -r requirements.txt

cp .env.example .env   # then edit .env (region, model id, voice)
```

## 3. Run

```bash
python bot.py
```

The agent greets you first, then listens. Talk; pause; it answers through Polly.
Press **Ctrl+C** to quit.

## 4. How it works

`bot.py` wires the cascade as an ordered list of Pipecat processors:

```
input → stt → boundary① → user_aggregator → llm(+tool) → tts → boundary③ → output → assistant_aggregator → metrics
```

| Processor | Service | Role |
|-----------|---------|------|
| `transport.input()` | `LocalAudioTransport` | Captures mic audio |
| `stt` | `AWSTranscribeSTTService` | Streaming speech-to-text |
| `BoundaryLogger` ① | — | Logs what Transcribe heard (the first inspectable text boundary) |
| `user_aggregator` | `LLMContextAggregatorPair` | Buffers the user turn; hosts the **Silero VAD** that detects when you stop speaking (and powers barge-in) |
| `llm` | `AWSBedrockLLMService` | Claude generates a reply — and can call the `get_order_status` tool first (see `tools.py`) |
| `tts` | `AWSPollyTTSService` | Text-to-speech with a generative voice |
| `BoundaryLogger` ③ | — | Logs the text handed to Polly (what the agent says) |
| `transport.output()` | `LocalAudioTransport` | Plays audio to your speakers |
| `assistant_aggregator` | `LLMContextAggregatorPair` | Records the assistant turn into conversation history |
| `MetricsLogger` | — | Logs per-stage TTFB / processing-time (`enable_metrics`) |

### Tool calls, observability, and guardrails

- **Tool call (`tools.py`).** The reasoning stage is plain text in / text out, so you can hand Claude tools it calls between the STT and TTS boundaries. `get_order_status` is a demo: ask *"what's the status of order A1001?"* and watch the `[tool]` log line, then a spoken answer built from the tool result. This is where retrieval, business logic, or API calls live in a real agent.
- **Observability (`observability.py`).** `BoundaryLogger` logs a per-turn marker at each boundary at `INFO` — the turn number and text length, not the transcript itself. Set `LOG_TRANSCRIPTS=1` to also log the full transcript and reply; this is for **local demos only**, since transcripts can contain PII. To keep PII out of logs in production, redact at the source with Amazon Transcribe streaming PII redaction (a Transcribe capability not yet surfaced by Pipecat's Transcribe service). `MetricsLogger` prints per-stage latency — the cascade's payoff: when a reply is wrong you can see whether it *misheard* (①), *misreasoned* (`llm`), or *misspoke* (③). In production, forward the metrics to Amazon CloudWatch.
- **Guardrails (`guardrails.py`).** An optional Amazon Bedrock guardrail (sensitive-information/PII masking + content policy) on the LLM, applied to both the transcript (input) and the reply (output). Set `BEDROCK_GUARDRAIL_ID` to enable it; it is a no-op otherwise.

### The two behaviors, in code

- **Sample rate (Pipecat's Transcribe service):** we leave the pipeline at its 16k
  default so no resampling is needed (Pipecat 1.16+ resamples other rates to 16k;
  see the note in `bot.py`).
- **Pitch (Polly):** the TTS settings use `rate` only — `pitch` would be silently
  ignored by the generative engine, so we don't set it.

## 5. Tuning & customization

- **Lower latency / cost:** set `POLLY_ENGINE=neural` and
  `BEDROCK_MODEL_ID=us.anthropic.claude-haiku-4-5-20251001-v1:0` in `.env`.
- **Different voice:** change `POLLY_VOICE` (e.g. `Matthew`, `Ruth`, `Stephen`).
  Not every voice supports every engine — check the Polly console.
- **Persona:** edit `SYSTEM_PROMPT` in `bot.py`.
- **Interruption/VAD sensitivity:** pass `VADParams` into `SileroVADAnalyzer(...)`.

## 6. Troubleshooting

| Symptom | Likely cause |
|---------|--------------|
| `AccessDeniedException` on first reply | Bedrock model access not enabled, or IAM lacks `bedrock:InvokeModel`. |
| `ValidationException` / unknown model | `BEDROCK_MODEL_ID` isn't a valid inference profile in your region — run `aws bedrock list-inference-profiles`. |
| Polly error about engine/voice | The chosen `POLLY_VOICE` doesn't support `POLLY_ENGINE` in this region. |
| Poor transcription | Check mic input levels. (Pipecat 1.16+ resamples to 16k automatically.) |
| `pyaudio` install fails | Install PortAudio (section 1) and retry. |

Next: [Part 2 — deploy this same cascade to AgentCore Runtime](../part-2-agentcore/).
