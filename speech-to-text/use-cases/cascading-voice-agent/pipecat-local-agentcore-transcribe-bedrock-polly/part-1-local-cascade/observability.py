#
# Observability for the cascade.
#
# Auditability is the headline reason to choose a cascade, so this makes the
# benefit real rather than asserted:
#   * BoundaryLogger — at INFO it logs a per-turn marker at each boundary: the
#     turn number and the character length of what the agent *heard* and what it
#     *says* (no transcript content by default). Set LOG_TRANSCRIPTS=1 to also
#     log the full text — for local demos only, since transcripts can contain
#     PII (see the README note on Amazon Transcribe streaming PII redaction).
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
    """Logs a per-turn marker at each cascade boundary, at INFO.

    Place one instance after the STT stage (it marks final user transcripts) and
    one after the TTS stage (it marks the text handed to Polly, i.e. what the
    agent says). By default it logs only the turn number and the text length, so
    the inspectable-boundary benefit is visible without writing transcript
    content — which can contain PII — to the logs. Set ``LOG_TRANSCRIPTS=1`` to
    also log the full text; that is intended for local demos only.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._turn = 0

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, TranscriptionFrame):
            self._turn += 1
            if LOG_TRANSCRIPTS:
                logger.info(f"🗣  heard  [turn {self._turn}]: {frame.text!r}")
            else:
                logger.info(f"🗣  heard  [turn {self._turn}]: {len(frame.text)} chars")
        elif isinstance(frame, TTSTextFrame):
            self._turn += 1
            if LOG_TRANSCRIPTS:
                logger.info(f"🔊 speaks [turn {self._turn}]: {frame.text!r}")
            else:
                logger.info(f"🔊 speaks [turn {self._turn}]: {len(frame.text)} chars")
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
