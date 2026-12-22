"""Factory selecting LangfuseTracer or NoOpTracer from AppSettings."""

import logging

import httpx
from pydantic import SecretStr

from commerce_ai.adapters.observability.langfuse import LangfuseTracer
from commerce_ai.adapters.observability.noop import NoOpTracer
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.ports import TelemetryTracer
from commerce_ai.domain.resilience import CircuitBreaker

logger = logging.getLogger(__name__)


def _has_secret(value: SecretStr | None) -> bool:
    return value is not None and bool(value.get_secret_value().strip())


def create_telemetry_tracer(
    settings: AppSettings,
    *,
    http_client: httpx.AsyncClient | None = None,
) -> TelemetryTracer:
    """Create LangfuseTracer when enabled and keyed; otherwise fall back safely to NoOpTracer."""
    if settings.observability_mode == "noop":
        return NoOpTracer()

    has_keys = _has_secret(settings.langfuse_public_key) and _has_secret(
        settings.langfuse_secret_key
    )
    if not has_keys:
        if settings.observability_mode == "langfuse":
            logger.warning(
                "OBSERVABILITY_MODE=langfuse requested without Langfuse keys; "
                "falling back to NoOpTracer."
            )
        return NoOpTracer()

    assert settings.langfuse_public_key is not None
    assert settings.langfuse_secret_key is not None
    breaker = CircuitBreaker(
        name="langfuse",
        consecutive_failures=settings.circuit_breaker_consecutive_failures,
        error_rate_threshold=settings.circuit_breaker_error_rate_threshold,
        window_seconds=settings.circuit_breaker_window_seconds,
        open_seconds=settings.circuit_breaker_open_seconds,
        min_samples=settings.circuit_breaker_min_samples,
    )
    return LangfuseTracer(
        public_key=settings.langfuse_public_key,
        secret_key=settings.langfuse_secret_key,
        host=settings.langfuse_host,
        timeout_seconds=settings.langfuse_timeout_seconds,
        serper_cost_per_call_usd=settings.serper_cost_per_call_usd,
        sample_rate=settings.langfuse_sample_rate,
        circuit_breaker=breaker,
        http_client=http_client,
        settings=settings,
    )
