"""Structured operational telemetry log emission owned by the API layer."""

from collections.abc import Mapping
from decimal import Decimal
from typing import Literal

import structlog

_TURN_LOGGER = structlog.get_logger("commerce_ai.api.turns")


def _to_json_usd(value: Decimal | float | int) -> float:
    return float(round(max(Decimal("0"), Decimal(str(value))), 8))


def emit_chat_turn_completed_log(
    *,
    endpoint: Literal["chat", "chat_stream"],
    cache_layer: Literal["l2", "l1", "miss"] | None,
    prompt_version: str,
    scoring_version: str,
    catalog_version: str,
    latency_ms: float,
    request_id: str,
    session_hash: str = "",
    tier: str = "tier1",
    llm_fallback_used: bool = False,
    status: str = "ok",
    degraded_reason: str | None = None,
    scope: str | None = None,
    cost_usd: Decimal | float = 0.0,
    llm_cost_usd: Decimal | float = 0.0,
    catalog_cost_usd: Decimal | float = 0.0,
    llm_calls: int = 0,
    tokens_in: int = 0,
    tokens_out: int = 0,
    llm_provider: str = "none",
    breaker_open: bool | None = None,
    breaker_states: Mapping[str, str] | None = None,
    country: str = "EG",
) -> None:
    """Emit the single sanitized per-turn completion log line shared by REST and SSE chat."""
    normalized_status = str(status)
    normalized_states = {str(key): str(val) for key, val in (breaker_states or {}).items()}
    resolved_breaker_open = (
        bool(breaker_open)
        if breaker_open is not None
        else any(state == "open" for state in normalized_states.values())
    )
    _TURN_LOGGER.info(
        "chat_turn_completed",
        endpoint=endpoint,
        cache_layer=str(cache_layer) if cache_layer is not None else None,
        prompt_version=str(prompt_version),
        scoring_version=str(scoring_version),
        catalog_version=str(catalog_version),
        latency_ms=round(max(0.0, float(latency_ms)), 3),
        request_id=str(request_id),
        session_hash=str(session_hash),
        tier=str(tier),
        llm_fallback_used=bool(llm_fallback_used),
        status=normalized_status,
        degraded=normalized_status == "degraded",
        degraded_reason=str(degraded_reason) if degraded_reason is not None else None,
        scope=str(scope) if scope is not None else None,
        cost_usd=_to_json_usd(cost_usd),
        llm_cost_usd=_to_json_usd(llm_cost_usd),
        catalog_cost_usd=_to_json_usd(catalog_cost_usd),
        llm_calls=int(llm_calls),
        tokens_in=int(tokens_in),
        tokens_out=int(tokens_out),
        llm_provider=str(llm_provider),
        breaker_open=resolved_breaker_open,
        breaker_states=normalized_states,
        country=str(country),
    )


def emit_spend_recorded_log(
    *,
    request_id: str,
    cost_usd: Decimal | float,
    source: Literal["chat", "chat_stream", "search"],
) -> None:
    """Emit standardized spend_recorded event whenever the spend ledger is charged."""
    _TURN_LOGGER.info(
        "spend_recorded",
        request_id=str(request_id),
        cost_usd=_to_json_usd(cost_usd),
        source=source,
    )


def emit_feedback_recorded_log(
    *,
    request_id: str,
    session_hash: str,
    rating: str,
) -> None:
    """Emit sanitized feedback_recorded event containing only request_id, session_hash, rating."""
    _TURN_LOGGER.info(
        "feedback_recorded",
        request_id=str(request_id),
        session_hash=str(session_hash),
        rating=str(rating),
    )
