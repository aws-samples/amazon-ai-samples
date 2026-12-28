#
# Cascaded voice agent on Pipecat — Part 2 (Amazon Bedrock AgentCore Runtime)
#
# Same cascade as Part 1 (Transcribe -> Bedrock -> Polly) but reachable over a
# WebSocket so it can run as a hosted agent instead of on your laptop's mic.
#
# AgentCore Runtime contract this file implements:
#   * HTTP server listening on 0.0.0.0:8080
#   * GET  /ping  -> health check (must return 200)
#   * WS   /ws    -> the bidirectional audio stream (path required by AgentCore)
#
# Credentials are NOT read from env here: in AgentCore the container assumes the
# execution role, so the default botocore chain picks up the role automatically.
#
# SPDX-License-Identifier: MIT-0
#

import os

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, WebSocket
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
from pipecat.serializers.protobuf import ProtobufFrameSerializer
from pipecat.services.aws.llm import AWSBedrockLLMService
from pipecat.services.aws.stt import AWSTranscribeSTTService
from pipecat.services.aws.tts import AWSPollyTTSService
from pipecat.transports.base_transport import BaseTransport
from pipecat.transports.websocket.fastapi import (
    FastAPIWebsocketParams,
    FastAPIWebsocketTransport,
)
from pipecat.workers.runner import WorkerRunner

from guardrails import GuardedBedrockLLMService  # optional Amazon Bedrock guardrail
from observability import BoundaryLogger, MetricsLogger  # inspectable text + latency
from tools import get_order_status, get_order_status_schema  # demo tool call

load_dotenv(override=True)

# Transcribe + Bedrock default to us-east-2 (Amazon Transcribe Turbo streaming
# preview is there, applied automatically). Polly generative/neural voices aren't
# in us-east-2, so Polly uses its own Region (us-east-1 by default).
AWS_REGION = os.getenv("AWS_REGION", "us-east-2")
BEDROCK_MODEL_ID = os.getenv(
    "BEDROCK_MODEL_ID", "us.anthropic.claude-sonnet-4-6"
)
POLLY_REGION = os.getenv("POLLY_REGION", "us-east-1")
POLLY_VOICE = os.getenv("POLLY_VOICE", "Joanna")
POLLY_ENGINE = os.getenv("POLLY_ENGINE", "generative")

SYSTEM_PROMPT = (
    "You are a friendly, helpful assistant in a spoken conversation. "
    "Your replies are read aloud by a text-to-speech engine, so keep them short "
    "and conversational: no markdown, no bullet points, no emojis, and no text "
    "that can't be spoken naturally. Answer in one or two sentences unless asked "
    "for more. "
    "If the user asks about an order, call the get_order_status tool with their "
    "order ID rather than guessing, then tell them the status in one sentence."
)


def build_pipeline(transport: BaseTransport) -> tuple[PipelineWorker, LLMContext]:
    """Build the cascaded STT -> LLM -> TTS pipeline for one connection.

    Identical service wiring to Part 1; only the transport differs.
    """
    stt = AWSTranscribeSTTService(region=AWS_REGION)

    # A guardrail (PII + content policy) is attached when BEDROCK_GUARDRAIL_ID is
    # set; otherwise this behaves like the plain Bedrock service.
    llm = GuardedBedrockLLMService(
        aws_region=AWS_REGION,
        settings=AWSBedrockLLMService.Settings(
            model=BEDROCK_MODEL_ID,
            temperature=0.7,
            system_instruction=SYSTEM_PROMPT,
        ),
    )
    # Register the tool handler the model can call at the text boundary.
    llm.register_function(get_order_status_schema.name, get_order_status)

    tts = AWSPollyTTSService(
        region=POLLY_REGION,
        settings=AWSPollyTTSService.Settings(
            voice=POLLY_VOICE,
            engine=POLLY_ENGINE,
            rate="110%",
        ),
    )

    # The context advertises the tool; the Silero VAD enables barge-in (user
    # speech interrupts the agent mid-reply). stop_secs=0.8 matches Part 1 so the
    # deployed agent uses the same turn-end timing as the local run (Pipecat's
    # default 0.2s ends a turn on normal mid-sentence pauses).
    context = LLMContext(tools=[get_order_status_schema])
    user_aggregator, assistant_aggregator = LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(
            vad_analyzer=SileroVADAnalyzer(params=VADParams(stop_secs=0.8)),
        ),
    )

    # BoundaryLogger exposes the inspectable text at each boundary (INFO);
    # MetricsLogger surfaces per-stage TTFB / processing-time (ship to
    # Amazon CloudWatch in production).
    pipeline = Pipeline(
        [
            transport.input(),
            stt,
            BoundaryLogger(),    # ① what Transcribe heard
            user_aggregator,
            llm,
            tts,
            BoundaryLogger(),    # ③ the text handed to Polly
            transport.output(),
            assistant_aggregator,
            MetricsLogger(),
        ]
    )

    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(enable_metrics=True, enable_usage_metrics=True),
        processor_unusable_policy=ProcessorUnusablePolicy.END,
    )
    return worker, context


app = FastAPI()


@app.get("/ping")
async def ping():
    """AgentCore Runtime health check."""
    return {"status": "healthy"}


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    """One WebSocket connection == one voice session."""
    await websocket.accept()
    logger.info("WebSocket client connected")

    transport = FastAPIWebsocketTransport(
        websocket=websocket,
        params=FastAPIWebsocketParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            add_wav_header=False,
            serializer=ProtobufFrameSerializer(),
        ),
    )

    worker, context = build_pipeline(transport)
    runner = WorkerRunner(handle_sigint=False)
    await runner.add_workers(worker)

    @transport.event_handler("on_client_connected")
    async def _on_connected(transport, client):
        context.add_message(
            {"role": "developer", "content": "Greet the user warmly in one sentence."}
        )
        await worker.queue_frames([LLMRunFrame()])

    @transport.event_handler("on_client_disconnected")
    async def _on_disconnected(transport, client):
        logger.info("WebSocket client disconnected")
        await runner.cancel()

    await runner.run()


if __name__ == "__main__":
    # Amazon Bedrock AgentCore Runtime requires the container to listen on
    # 0.0.0.0:8080. Binding to all interfaces inside the container is expected
    # here; the container/runtime is the network boundary. (nosec: B104 is a
    # required bind for AgentCore, not an oversight.)
    uvicorn.run(app, host="0.0.0.0", port=8080)  # nosec B104
