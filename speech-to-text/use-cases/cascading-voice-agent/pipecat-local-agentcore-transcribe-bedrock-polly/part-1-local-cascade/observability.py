#
# Observability for the cascade.
#
# Auditability is the headline reason to choose a cascade, so this makes the
# benefit real rather than asserted:
#   * BoundaryLogger — at INFO it logs the character length of the text crossing
#     each boundary (what the agent *heard* and what it *says*), one line per
#     text frame, with no transcript content by default. Set LOG_TRANSCRIPTS=1 to
#     log the full text — for local demos only, since transcripts can contain PII
#     (see the README note on Amazon Transcribe streaming PII redaction).
#   * MetricsLogger — per-stage latency: time-to-first-byte (TTFB) and
#     processing time, which Pipecat emits as MetricsFrames when
#     PipelineParams(enable_metrics=True).
#
# In production you would forward these to Amazon CloudWatch (embedded metric
# format or PutMetricData); here we simply log them.
#
# For a raw, every-frame dump while debugging, add Pipecat's built-in
# FrameLogger instead and run with LOG_LEVEL=DEBUG.
#
# SPDX-License-Identifier: MIT-0
#

import os

from loguru import logger

from pipecat.frames.frames import (
    Frame,
    MetricsFrame,
    TranscriptionFrame,
    TTSTextFrame,
)
from pipecat.metrics.metrics import ProcessingMetricsData, TTFBMetricsData
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

# Full transcript/reply text is logged only when LOG_TRANSCRIPTS=1 (default off).
# Transcripts can contain PII, so keep this off outside local demos.
LOG_TRANSCRIPTS = os.getenv("LOG_TRANSCRIPTS", "0") == "1"


class BoundaryLogger(FrameProcessor):
    """Logs the text crossing a cascade boundary, at INFO.

    Place one instance after the STT stage (it logs what the user said) and one
    after the TTS stage (it logs the text handed to Polly, i.e. what the agent
    says). By default each line shows only the text length — no content — so the
    inspectable-boundary benefit is visible without writing transcript text,
    which can contain PII, to the logs. Set ``LOG_TRANSCRIPTS=1`` to log the full
    text; that is intended for local demos only.

    One line is emitted per text frame at the boundary, not per conversation
    turn: Amazon Transcribe can emit several final segments for one user turn and
    Amazon Polly emits text per sentence, so these are frame-level markers.
    """

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, TranscriptionFrame):            # what Transcribe heard
            if LOG_TRANSCRIPTS:
                logger.info(f"🗣  heard : {frame.text!r}")
            else:
                logger.info(f"🗣  heard : {len(frame.text)} chars")
        elif isinstance(frame, TTSTextFrame):                # what Polly will say
            if LOG_TRANSCRIPTS:
                logger.info(f"🔊 speaks: {frame.text!r}")
            else:
                logger.info(f"🔊 speaks: {len(frame.text)} chars")
        await self.push_frame(frame, direction)


class MetricsLogger(FrameProcessor):
    """Logs the latency metrics Pipecat emits for each pipeline stage.

    Drop one instance into the pipeline; MetricsFrames flow through it and we
    surface TTFB (how fast each stage produced its first output) per processor.
    Processing-time is logged at DEBUG to keep the default INFO output readable.
    This is the quantitative half of cascade observability.
    """

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, MetricsFrame):
            for d in frame.data:
                if isinstance(d, TTFBMetricsData):
                    logger.info(f"⏱  TTFB {d.value * 1000:.0f} ms — {d.processor}")
                elif isinstance(d, ProcessingMetricsData):
                    logger.debug(f"⏱  processing {d.value * 1000:.0f} ms — {d.processor}")
        await self.push_frame(frame, direction)
