"""LLMOps observability adapters: pricing, structlog JSON logging, NoOp, and Langfuse."""

from commerce_ai.adapters.observability.factory import create_telemetry_tracer
from commerce_ai.adapters.observability.langfuse import LangfuseTracer
from commerce_ai.adapters.observability.logging import (
    bind_request_id,
    clear_request_context,
    configure_logging,
    scrub_log_value,
)
from commerce_ai.adapters.observability.noop import NoOpTracer
from commerce_ai.adapters.observability.pricing import (
    DEFAULT_MODEL_RATES,
    DEFAULT_SERPER_COST_PER_CALL_USD,
    FALLBACK_MODEL_RATE,
    ModelRate,
    calculate_llm_call_cost,
    calculate_search_cost,
    calculate_turn_cost,
    estimate_llm_call_cost,
    resolve_model_rate,
)

__all__ = [
    "DEFAULT_MODEL_RATES",
    "DEFAULT_SERPER_COST_PER_CALL_USD",
    "FALLBACK_MODEL_RATE",
    "LangfuseTracer",
    "ModelRate",
    "NoOpTracer",
    "bind_request_id",
    "calculate_llm_call_cost",
    "calculate_search_cost",
    "calculate_turn_cost",
    "clear_request_context",
    "configure_logging",
    "create_telemetry_tracer",
    "estimate_llm_call_cost",
    "resolve_model_rate",
    "scrub_log_value",
]
