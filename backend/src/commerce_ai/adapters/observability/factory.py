"""Factory selecting LangfuseTracer or NoOpTracer from AppSettings."""

import logging

import httpx
from pydantic import SecretStr

from commerce_ai.adapters.observability.langfuse import LangfuseTracer
from commerce_ai.adapters.observability.noop import NoOpTracer
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.ports import TelemetryTracer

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
    return LangfuseTracer(
        public_key=settings.langfuse_public_key,
        secret_key=settings.langfuse_secret_key,
        host=settings.langfuse_host,
        timeout_seconds=settings.langfuse_timeout_seconds,
        http_client=http_client,
        settings=settings,
    )
