#
# Cascaded voice agent on Pipecat — Part 1 (local)
#
# Architecture:  microphone -> Amazon Transcribe (STT) -> Amazon Bedrock (LLM)
#                -> Amazon Polly (TTS) -> speakers
#
# This is a *cascaded* pipeline: three specialized AWS models run in sequence,
# with inspectable text at every boundary. Everything runs on your laptop using
# Pipecat's LocalAudioTransport — no browser, phone, or WebRTC account required.
#
# SPDX-License-Identifier: MIT-0
#

import asyncio
import os
import sys

from dotenv import load_dotenv
from loguru import logger

from pipecat.audio.vad.silero import SileroVADAnalyzer, VADParams
from pipecat.frames.frames import LLMRunFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker, ProcessorUnusablePolicy
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.services.aws.llm import AWSBedrockLLMService
from pipecat.services.aws.stt import AWSTranscribeSTTService
from pipecat.services.aws.tts import AWSPollyTTSService
from pipecat.transports.local.audio import LocalAudioTransport, LocalAudioTransportParams
from pipecat.workers.runner import WorkerRunner

from guardrails import GuardedBedrockLLMService  # optional Amazon Bedrock guardrail
from observability import BoundaryLogger, MetricsLogger  # inspectable text + latency
from tools import get_order_status, get_order_status_schema  # demo tool call

load_dotenv(override=True)

logger.remove()
logger.add(sys.stderr, level=os.getenv("LOG_LEVEL", "INFO"))

# --- Configuration (override any of these in .env) ---------------------------

# Transcribe + Bedrock Region. Defaults to us-east-2, where Amazon Transcribe Turbo
# streaming is in public preview (applied automatically, no code change). The
# Bedrock us.* Claude inference profile works from us-east-2. Amazon Polly
# generative/neural voices are NOT in us-east-2, so Polly runs in its own Region
# (see POLLY_REGION below).
AWS_REGION = os.getenv("AWS_REGION", "us-east-2")

# Bedrock *inference profile* id (us.* geographic profile), not a bare foundation-model id.
# List what your account can use with:  aws bedrock list-inference-profiles
# Lower-latency / lower-cost alternative: us.anthropic.claude-haiku-4-5-20251001-v1:0
BEDROCK_MODEL_ID = os.getenv(
    "BEDROCK_MODEL_ID", "us.anthropic.claude-sonnet-4-6"
)

# Polly runs in its own Region: generative/neural voices aren't in every Region
# (notably not us-east-2). us-east-1 has them and is closest to us-east-2.
POLLY_REGION = os.getenv("POLLY_REGION", "us-east-1")
POLLY_VOICE = os.getenv("POLLY_VOICE", "Joanna")
POLLY_ENGINE = os.getenv("POLLY_ENGINE", "generative")  # standard | neural | generative

SYSTEM_PROMPT = (
    "You are a friendly, helpful assistant in a spoken conversation. "
    "Your replies are read aloud by a text-to-speech engine, so keep them short "
    "and conversational: no markdown, no bullet points, no emojis, and no text "
    "that can't be spoken naturally. Answer in one or two sentences unless asked "
    "for more. "
    "If the user asks about an order, call the get_order_status tool with their "
    "order ID rather than guessing, then tell them the status in one sentence."
)


async def main():
    # 1) Transport: the local machine's microphone (input) and speakers (output).
    transport = LocalAudioTransport(
        LocalAudioTransportParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
        )
    )

    # 2) STT — Amazon Transcribe streaming.
    #    Credentials resolve from the environment / default botocore chain.
    #    Note: Pipecat's AWSTranscribeSTTService sends audio at 8000 or 16000 Hz
    #    (Amazon Transcribe streaming itself accepts 8000-48000 Hz). Since Pipecat
    #    1.16 the base STT service resamples any other pipeline rate to 16000 Hz
    #    before sending, so a 16k pipeline just avoids an extra resampling step.
    #    Transcribe Turbo, in a Region where it's enabled, is applied automatically
    #    here with no code change (see this folder's README).
    stt = AWSTranscribeSTTService(region=AWS_REGION)

    # 3) LLM — Amazon Bedrock (Claude) via the Converse API. This is the text
    #    "middle" of the cascade, and the point where you'd later add tool calls,
    #    retrieval, guardrails, or PII redaction.
    #    A guardrail (PII + content policy) is attached when BEDROCK_GUARDRAIL_ID
    #    is set; otherwise this behaves like the plain Bedrock service.
    llm = GuardedBedrockLLMService(
        aws_region=AWS_REGION,
        settings=AWSBedrockLLMService.Settings(
            model=BEDROCK_MODEL_ID,
            temperature=0.7,
            system_instruction=SYSTEM_PROMPT,
        ),
    )
    # Give the LLM a tool it can call at the text boundary. The schema (below) is
    # advertised to the model via the context; this registers the handler that
    # runs when the model decides to call it.
    llm.register_function(get_order_status_schema.name, get_order_status)

    # 4) TTS — Amazon Polly.
    #    Gotcha: `pitch` is applied ONLY on the standard engine. With neural or
    #    generative engines it is silently dropped, so we don't set it here.
    tts = AWSPollyTTSService(
        region=POLLY_REGION,
        settings=AWSPollyTTSService.Settings(
            voice=POLLY_VOICE,
            engine=POLLY_ENGINE,
            rate="110%",
        ),
    )

    # 5) Conversation context + aggregators. The context advertises the tool to
    #    the model; the Silero VAD (voice activity detector) is attached to the
    #    user aggregator so the agent knows when you've stopped speaking — and so
    #    that speaking while the agent is talking interrupts it (barge-in).
    context = LLMContext(tools=[get_order_status_schema])
    user_aggregator, assistant_aggregator = LLMContextAggregatorPair(
        context,
        # stop_secs = how long the agent waits after you go quiet before it
        # treats your turn as finished. Pipecat's default is short (0.2s), which
        # ends your turn on normal mid-sentence pauses; 0.8s lets you pause
        # naturally. Raise it if it still cuts you off.
        user_params=LLMUserAggregatorParams(
            vad_analyzer=SileroVADAnalyzer(params=VADParams(stop_secs=0.8)),
        ),
    )

    # 6) The cascade, wired as an ordered list of frame processors.
    pipeline = Pipeline(
        [
            transport.input(),   # mic audio in
            stt,                 # -> transcript text
            BoundaryLogger(),    # ① logs what Transcribe heard
            user_aggregator,     # -> accumulate user turn
            llm,                 # -> Bedrock reply text (may call a tool first)
            tts,                 # -> Polly audio
            BoundaryLogger(),    # ③ logs the text handed to Polly (what it says)
            transport.output(),  # -> speakers
            assistant_aggregator,  # -> record assistant turn
            MetricsLogger(),     # -> log per-stage TTFB / processing-time metrics
        ]
    )

    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(
            enable_metrics=True,
            enable_usage_metrics=True,
        ),
        processor_unusable_policy=ProcessorUnusablePolicy.END,
    )

    # On Windows we disable the runner's SIGINT handler and rely on the
    # top-level `except KeyboardInterrupt` for a clean Ctrl+C exit.
    runner = WorkerRunner(handle_sigint=(sys.platform != "win32"))
    await runner.add_workers(worker)

    # Kick off the conversation: ask the agent to greet the user first.
    context.add_message(
        {"role": "developer", "content": "Greet the user warmly in one sentence."}
    )
    await worker.queue_frames([LLMRunFrame()])

    logger.info("Talk into your microphone. Press Ctrl+C to quit.")
    await runner.run()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
