"""Structured per-turn operational telemetry log emission owned by the API layer."""

from typing import Literal

import structlog

_TURN_LOGGER = structlog.get_logger("commerce_ai.api.turns")


def emit_chat_turn_completed_log(
    *,
    endpoint: Literal["chat", "chat_stream"],
    cache_layer: Literal["l2", "l1", "miss"] | None,
    prompt_version: str,
    scoring_version: str,
    catalog_version: str,
    latency_ms: float,
    request_id: str,
) -> None:
    """Emit the single sanitized per-turn completion log line shared by REST and SSE chat."""
    _TURN_LOGGER.info(
        "chat_turn_completed",
        endpoint=endpoint,
        cache_layer=cache_layer,
        prompt_version=prompt_version,
        scoring_version=scoring_version,
        catalog_version=catalog_version,
        latency_ms=round(max(0.0, latency_ms), 3),
        request_id=request_id,
    )
