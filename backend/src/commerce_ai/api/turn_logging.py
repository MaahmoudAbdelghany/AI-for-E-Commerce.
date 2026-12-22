"""Structured operational telemetry log emission owned by the API layer."""

from collections.abc import Mapping
from decimal import Decimal
from typing import Literal

import structlog

from commerce_ai.config.scoring import SCORING_VERSION
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.telemetry import (
    pseudonymize_session_id_for_settings,
    pseudonymize_session_id_with_secrets,
)

_TURN_LOGGER = structlog.get_logger("commerce_ai.api.turns")


def _to_json_usd(value: Decimal | float | int) -> float:
    return float(round(max(Decimal("0"), Decimal(str(value))), 8))


def _resolve_session_hash(
    *,
    session_hash: str,
    session_id: str | None = None,
    settings: AppSettings | None = None,
) -> str:
    if session_hash:
        return str(session_hash)
    if session_id is not None and session_id.strip():
        if settings is not None:
            return pseudonymize_session_id_with_secrets(
                session_id,
                telemetry_hmac_key=settings.telemetry_hmac_key,
                session_signing_secret=settings.session_signing_secret,
            )
        return pseudonymize_session_id_for_settings(session_id, None)
    return ""


def _resolve_env_and_release(
    *,
    settings: AppSettings | None,
    app_env: str | None,
    release: str | None,
) -> tuple[str, str]:
    resolved_env = (
        str(app_env)
        if app_env is not None and str(app_env).strip()
        else (settings.app_env if settings is not None else "development")
    )
    resolved_release = (
        str(release)
        if release is not None and str(release).strip()
        else (settings.app_release if settings is not None else "0.1.0-rc3")
    )
    return resolved_env, resolved_release


def _normalize_tier(
    tier: str,
    *,
    status: str,
    used_rule_intent_fallback: bool = False,
) -> str:
    cleaned = str(tier).strip().lower()
    if status == "refused" and cleaned in {"", "tier0", "tier1"}:
        return "guardrail"
    if cleaned == "tier2" or (used_rule_intent_fallback and cleaned != "guardrail"):
        return "rule_fallback"
    return cleaned or "tier1"


def _resolve_cache_hit_type(
    cache_layer: str | None,
    *,
    explicit: Literal["l1", "l2", "none"] | None = None,
) -> Literal["l1", "l2", "none"]:
    if explicit is not None:
        return explicit
    if cache_layer == "l1":
        return "l1"
    if cache_layer == "l2":
        return "l2"
    return "none"


def _normalize_stage_latencies(
    stage_latencies_ms: Mapping[str, float] | None,
) -> dict[str, float]:
    if not stage_latencies_ms:
        return {}
    return {
        str(stage): round(max(0.0, float(duration)), 3)
        for stage, duration in stage_latencies_ms.items()
    }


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
    session_id: str | None = None,
    settings: AppSettings | None = None,
    tier: str = "tier1",
    used_rule_intent_fallback: bool = False,
    llm_fallback_used: bool = False,
    status: str = "ok",
    action: str | None = None,
    degraded_reason: str | None = None,
    scope: str | None = None,
    cost_usd: Decimal | float = 0.0,
    llm_cost_usd: Decimal | float = 0.0,
    catalog_cost_usd: Decimal | float = 0.0,
    llm_calls: int = 0,
    tokens_in: int = 0,
    cached_input_tokens: int = 0,
    tokens_out: int = 0,
    reasoning_tokens: int = 0,
    llm_provider: str = "none",
    llm_model: str | None = None,
    top_offers_count: int = 0,
    cache_hit_type: Literal["l1", "l2", "none"] | None = None,
    stage_latencies_ms: Mapping[str, float] | None = None,
    breaker_open: bool | None = None,
    breaker_states: Mapping[str, str] | None = None,
    country: str = "EG",
    app_env: str | None = None,
    release: str | None = None,
) -> None:
    """Emit the single sanitized per-turn completion log line shared by REST and SSE chat."""
    normalized_status = str(status)
    normalized_states = {str(key): str(val) for key, val in (breaker_states or {}).items()}
    resolved_breaker_open = (
        bool(breaker_open)
        if breaker_open is not None
        else any(state == "open" for state in normalized_states.values())
    )
    resolved_session_hash = _resolve_session_hash(
        session_hash=session_hash,
        session_id=session_id,
        settings=settings,
    )
    resolved_tier = _normalize_tier(
        tier,
        status=normalized_status,
        used_rule_intent_fallback=used_rule_intent_fallback,
    )
    normalized_degraded_reason = (
        str(degraded_reason).strip()
        if degraded_reason is not None and str(degraded_reason).strip()
        else None
    )
    resolved_degraded = normalized_status == "degraded" or normalized_degraded_reason is not None
    resolved_cache_layer = str(cache_layer) if cache_layer is not None else None
    resolved_cache_hit_type = _resolve_cache_hit_type(
        resolved_cache_layer,
        explicit=cache_hit_type,
    )
    resolved_env, resolved_release = _resolve_env_and_release(
        settings=settings,
        app_env=app_env,
        release=release,
    )
    _TURN_LOGGER.info(
        "chat_turn_completed",
        endpoint=endpoint,
        cache_layer=resolved_cache_layer,
        cache_hit=resolved_cache_hit_type != "none",
        cache_hit_type=resolved_cache_hit_type,
        prompt_version=str(prompt_version),
        scoring_version=str(scoring_version),
        catalog_version=str(catalog_version),
        latency_ms=round(max(0.0, float(latency_ms)), 3),
        stage_latencies_ms=_normalize_stage_latencies(stage_latencies_ms),
        request_id=str(request_id),
        session_hash=resolved_session_hash,
        tier=resolved_tier,
        llm_fallback_used=bool(llm_fallback_used),
        status=normalized_status,
        action=str(action) if action is not None else None,
        degraded=resolved_degraded,
        degraded_reason=normalized_degraded_reason,
        scope=str(scope) if scope is not None else None,
        top_offers_count=max(0, int(top_offers_count)),
        cost_usd=_to_json_usd(cost_usd),
        llm_cost_usd=_to_json_usd(llm_cost_usd),
        catalog_cost_usd=_to_json_usd(catalog_cost_usd),
        llm_calls=max(0, int(llm_calls)),
        tokens_in=max(0, int(tokens_in)),
        cached_input_tokens=max(0, int(cached_input_tokens)),
        tokens_out=max(0, int(tokens_out)),
        reasoning_tokens=max(0, int(reasoning_tokens)),
        llm_provider=str(llm_provider),
        llm_model=str(llm_model) if llm_model is not None else None,
        breaker_open=resolved_breaker_open,
        breaker_states=normalized_states,
        country=str(country),
        app_env=resolved_env,
        release=resolved_release,
    )


def emit_direct_search_completed_log(
    *,
    request_id: str,
    country: str,
    source_mode: str,
    cache_hit: bool,
    store: str = "both",
    language: str = "ar",
    total_candidates: int = 0,
    returned_offers_count: int = 0,
    filtered_accessories_count: int = 0,
    filtered_outliers_count: int = 0,
    degraded_fewer_than_k: bool = False,
    latency_ms: float = 0.0,
    cost_usd: Decimal | float = 0.0,
    scoring_version: str = SCORING_VERSION,
    catalog_version: str | None = None,
    stage_latencies_ms: Mapping[str, float] | None = None,
    breaker_open: bool | None = None,
    breaker_states: Mapping[str, str] | None = None,
    settings: AppSettings | None = None,
    app_env: str | None = None,
    release: str | None = None,
) -> None:
    """Emit sanitized direct_search_completed event for zero-LLM /api/v1/search requests."""
    normalized_states = {str(key): str(val) for key, val in (breaker_states or {}).items()}
    resolved_breaker_open = (
        bool(breaker_open)
        if breaker_open is not None
        else any(state == "open" for state in normalized_states.values())
    )
    resolved_catalog_version = (
        str(catalog_version)
        if catalog_version is not None
        else (settings.catalog_version if settings is not None else "1")
    )
    resolved_env, resolved_release = _resolve_env_and_release(
        settings=settings,
        app_env=app_env,
        release=release,
    )
    _TURN_LOGGER.info(
        "direct_search_completed",
        endpoint="search",
        request_id=str(request_id),
        country=str(country),
        store=str(store),
        language=str(language),
        source_mode=str(source_mode),
        cache_hit=bool(cache_hit),
        cache_hit_type="l1" if cache_hit else "none",
        total_candidates=max(0, int(total_candidates)),
        returned_offers_count=max(0, int(returned_offers_count)),
        top_offers_count=max(0, int(returned_offers_count)),
        filtered_accessories_count=max(0, int(filtered_accessories_count)),
        filtered_outliers_count=max(0, int(filtered_outliers_count)),
        degraded_fewer_than_k=bool(degraded_fewer_than_k),
        latency_ms=round(max(0.0, float(latency_ms)), 3),
        stage_latencies_ms=_normalize_stage_latencies(stage_latencies_ms),
        cost_usd=_to_json_usd(cost_usd),
        scoring_version=str(scoring_version),
        catalog_version=resolved_catalog_version,
        breaker_open=resolved_breaker_open,
        breaker_states=normalized_states,
        app_env=resolved_env,
        release=resolved_release,
    )


def emit_spend_recorded_log(
    *,
    request_id: str,
    cost_usd: Decimal | float,
    source: Literal["chat", "chat_stream", "search", "warm_cache"],
    llm_model: str | None = None,
    cached_input_tokens: int = 0,
    reasoning_tokens: int = 0,
    scoring_version: str = SCORING_VERSION,
    catalog_version: str | None = None,
    settings: AppSettings | None = None,
    app_env: str | None = None,
    release: str | None = None,
) -> None:
    """Emit standardized spend_recorded event whenever the spend ledger is charged."""
    resolved_catalog_version = (
        str(catalog_version)
        if catalog_version is not None
        else (settings.catalog_version if settings is not None else "1")
    )
    resolved_env, resolved_release = _resolve_env_and_release(
        settings=settings,
        app_env=app_env,
        release=release,
    )
    _TURN_LOGGER.info(
        "spend_recorded",
        request_id=str(request_id),
        cost_usd=_to_json_usd(cost_usd),
        source=source,
        llm_model=str(llm_model) if llm_model is not None else None,
        cached_input_tokens=max(0, int(cached_input_tokens)),
        reasoning_tokens=max(0, int(reasoning_tokens)),
        scoring_version=str(scoring_version),
        catalog_version=resolved_catalog_version,
        app_env=resolved_env,
        release=resolved_release,
    )


def emit_feedback_recorded_log(
    *,
    request_id: str,
    session_hash: str = "",
    rating: str,
    session_id: str | None = None,
    settings: AppSettings | None = None,
    app_env: str | None = None,
    release: str | None = None,
) -> None:
    """Emit sanitized feedback_recorded event containing only request_id, session_hash, rating."""
    resolved_session_hash = _resolve_session_hash(
        session_hash=session_hash,
        session_id=session_id,
        settings=settings,
    )
    resolved_env, resolved_release = _resolve_env_and_release(
        settings=settings,
        app_env=app_env,
        release=release,
    )
    _TURN_LOGGER.info(
        "feedback_recorded",
        request_id=str(request_id),
        session_hash=resolved_session_hash,
        rating=str(rating),
        app_env=resolved_env,
        release=resolved_release,
    )
