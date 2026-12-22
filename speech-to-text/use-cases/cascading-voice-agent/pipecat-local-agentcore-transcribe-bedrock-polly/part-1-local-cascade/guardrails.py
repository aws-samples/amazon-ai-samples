#
# Amazon Bedrock Guardrails for the cascade.
#
# Governance lives at the text boundary. Pipecat's AWSBedrockLLMService does not
# expose a guardrail parameter directly, but it calls the Amazon Bedrock Converse
# streaming API through one small, overridable hook — `_create_converse_stream`.
# This subclass injects a `guardrailConfig` there when a guardrail is configured,
# so the guardrail policy applies to BOTH the model input (the caller's
# transcript) and the model output (the agent's reply): content filtering, denied
# topics, and sensitive-information (PII) masking or blocking, at the text layer.
#
# With no guardrail configured it behaves exactly like the base service, so the
# sample runs out of the box. To enable it, create a guardrail in the Amazon
# Bedrock console (or with `aws bedrock create-guardrail`), turn on its
# sensitive-information (PII) filter, then set BEDROCK_GUARDRAIL_ID (and
# optionally BEDROCK_GUARDRAIL_VERSION, which defaults to DRAFT).
#
# NOTE on input-side PII in logs: a guardrail scrubs PII reaching and leaving the
# model, but the raw transcript still exists upstream (e.g., in BoundaryLogger
# output) before the Bedrock call. Amazon Transcribe streaming also offers PII
# redaction at the STT boundary, which would keep PII out of those upstream logs;
# Pipecat's AWSTranscribeSTTService does not surface that streaming parameter, so
# it is noted as an enhancement rather than wired here.
#
# SPDX-License-Identifier: MIT-0
#

import os

from loguru import logger

from pipecat.services.aws.llm import AWSBedrockLLMService


class GuardedBedrockLLMService(AWSBedrockLLMService):
    """AWSBedrockLLMService that attaches an Amazon Bedrock guardrail, if configured."""

    def __init__(self, *args, guardrail_id=None, guardrail_version=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._guardrail_id = guardrail_id or os.getenv("BEDROCK_GUARDRAIL_ID") or None
        self._guardrail_version = (
            guardrail_version or os.getenv("BEDROCK_GUARDRAIL_VERSION") or "DRAFT"
        )
        if self._guardrail_id:
            logger.info(
                f"Bedrock guardrail enabled: {self._guardrail_id} ({self._guardrail_version})"
            )
        else:
            logger.info("No Bedrock guardrail configured (set BEDROCK_GUARDRAIL_ID to enable).")

    async def _create_converse_stream(self, client, request_params):
        """Inject guardrailConfig into the Converse streaming request when configured."""
        if self._guardrail_id and "guardrailConfig" not in request_params:
            request_params["guardrailConfig"] = {
                "guardrailIdentifier": self._guardrail_id,
                "guardrailVersion": self._guardrail_version,
                "trace": "enabled",
            }
        return await super()._create_converse_stream(client, request_params)
