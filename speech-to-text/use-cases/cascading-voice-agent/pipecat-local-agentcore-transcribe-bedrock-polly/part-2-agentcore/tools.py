#
# Demo tool for the cascade.
#
# A cascade's reasoning stage is just text in, text out — which means you can
# give the LLM tools and let it call them between the STT and TTS boundaries.
# This is the "logic lives in the text layer" claim, made concrete: one function
# the model can call to look up an order, standing in for a real backend/API.
#
# SPDX-License-Identifier: MIT-0
#

from loguru import logger

from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.services.llm_service import FunctionCallParams

# A tiny in-memory "order system" standing in for a real backend call.
_ORDERS = {
    "A1001": {"status": "shipped", "eta": "arriving tomorrow"},
    "A1002": {"status": "being prepared", "eta": "about three days"},
}

# The schema the model sees. Pass this to LLMContext(tools=[...]); register the
# handler below with llm.register_function(get_order_status_schema.name, ...).
get_order_status_schema = FunctionSchema(
    name="get_order_status",
    description="Look up the delivery status of a customer's order by its order ID.",
    properties={
        "order_id": {
            "type": "string",
            "description": (
                "The order identifier, for example 'A1001'. Pass it with any "
                "spaces, hyphens, and trailing punctuation removed (speech-to-text "
                "may render it as 'A 1001' or 'A-1001')."
            ),
        }
    },
    required=["order_id"],
)


async def get_order_status(params: FunctionCallParams):
    """Handler invoked when Claude decides to call get_order_status.

    Pipecat passes a FunctionCallParams; read the model's arguments from
    ``params.arguments`` and return the result via ``params.result_callback``.
    The result is fed back to the model, which then speaks a natural reply.
    """
    order_id = (params.arguments or {}).get("order_id", "")
    logger.info(f"[tool] get_order_status(order_id={order_id!r})")
    order = _ORDERS.get(order_id.upper().strip())
    if order:
        result = {"order_id": order_id, **order}
    else:
        result = {"order_id": order_id, "status": "not found"}
    await params.result_callback(result)
