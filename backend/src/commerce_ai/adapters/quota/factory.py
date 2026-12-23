"""Factories resolving DailyQuotaStore (fail-open) and SpendLedger (fail-closed)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

import structlog
from redis.asyncio import Redis
from redis.exceptions import RedisError

from commerce_ai.adapters.cache.redis_store import (
    DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS,
    extract_secret_password,
    namespace_redis_key_prefix,
    sanitize_redis_text,
)
from commerce_ai.adapters.quota.memory import (
    InMemoryDailyQuotaStore,
    InMemorySpendLedger,
)
from commerce_ai.adapters.quota.redis_store import (
    FailClosedSpendLedger,
    RedisDailyQuotaStore,
    RedisSpendLedger,
)
from commerce_ai.config.settings import (
    AppSettings,
    redact_url_password,
    scrub_sensitive_text,
)
from commerce_ai.domain.ports import DailyQuotaStore, SpendLedger
from commerce_ai.domain.telemetry import derive_telemetry_hmac_key_from_settings

logger = logging.getLogger(__name__)
_SPEND_LOGGER = structlog.get_logger("commerce_ai.adapters.quota")


async def create_quota_store(
    settings: AppSettings,
    redis_client: Redis | None = None,
    *,
    ping_timeout_seconds: float = DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS,
    operation_timeout_seconds: float = DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS,
    clock: Callable[[], float] | None = None,
) -> DailyQuotaStore:
    """Return RedisDailyQuotaStore when configured, failing open to memory on outages."""
    secret_pw = extract_secret_password(settings.redis_url)
    hmac_key = derive_telemetry_hmac_key_from_settings(settings)
    namespaced_prefix = namespace_redis_key_prefix(settings.quota_key_prefix, settings.app_env)
    op_timeout = min(operation_timeout_seconds, DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS)

    if redis_client is not None:
        injected_store = RedisDailyQuotaStore(
            client=redis_client,
            redis_url=settings.redis_url,
            key_prefix=namespaced_prefix,
            cooldown_seconds=settings.quota_redis_cooldown_seconds,
            operation_timeout_seconds=op_timeout,
            clock=clock,
            hmac_key=hmac_key,
        )
        try:
            await asyncio.wait_for(injected_store.ping(), timeout=ping_timeout_seconds)
            return injected_store
        except (RedisError, OSError, TimeoutError, RuntimeError) as exc:
            redacted = redact_url_password(settings.redis_url) or "injected Redis client"
            safe_reason = sanitize_redis_text(str(exc), secret_pw) or type(exc).__name__
            injected_store.open_circuit()
            logger.warning(
                "Redis daily quota store unavailable at startup (%s); starting with %.1fs "
                "circuit-breaker cooldown to in-memory counter: %s",
                redacted,
                settings.quota_redis_cooldown_seconds,
                safe_reason,
            )
            return injected_store

    if not settings.redis_url:
        return InMemoryDailyQuotaStore(clock=clock, hmac_key=hmac_key)

    redacted_url = redact_url_password(settings.redis_url)
    try:
        owned_store = RedisDailyQuotaStore(
            redis_url=settings.redis_url,
            key_prefix=namespaced_prefix,
            cooldown_seconds=settings.quota_redis_cooldown_seconds,
            operation_timeout_seconds=op_timeout,
            clock=clock,
            hmac_key=hmac_key,
        )
    except ValueError as exc:
        safe_reason = sanitize_redis_text(str(exc), secret_pw) or type(exc).__name__
        logger.warning(
            "Invalid Redis daily quota configuration at %s; failing open to "
            "InMemoryDailyQuotaStore (%s)",
            redacted_url,
            safe_reason,
        )
        return InMemoryDailyQuotaStore(clock=clock, hmac_key=hmac_key)

    try:
        await asyncio.wait_for(owned_store.ping(), timeout=ping_timeout_seconds)
        return owned_store
    except (RedisError, OSError, TimeoutError, RuntimeError) as exc:
        safe_reason = sanitize_redis_text(str(exc), secret_pw) or type(exc).__name__
        owned_store.open_circuit()
        logger.warning(
            "Redis daily quota store unreachable at startup (%s); starting with %.1fs "
            "circuit-breaker cooldown to in-memory counter: %s",
            redacted_url,
            settings.quota_redis_cooldown_seconds,
            safe_reason,
        )
        return owned_store


async def create_spend_ledger(
    settings: AppSettings,
    redis_client: Redis | None = None,
    *,
    ping_timeout_seconds: float = DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS,
    operation_timeout_seconds: float = DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS,
    clock: Callable[[], float] | None = None,
) -> SpendLedger:
    """Return InMemorySpendLedger only in development without redis_url; fail closed otherwise."""
    secret_pw = extract_secret_password(settings.redis_url)
    namespaced_prefix = namespace_redis_key_prefix(
        settings.spend_ledger_key_prefix,
        settings.app_env,
    )
    op_timeout = min(operation_timeout_seconds, DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS)

    def _scrub_reason(exc: Exception) -> str:
        sanitized = sanitize_redis_text(str(exc), secret_pw)
        sanitized = scrub_sensitive_text(sanitized)
        return sanitized if sanitized else type(exc).__name__

    if redis_client is not None:
        injected_ledger = RedisSpendLedger(
            client=redis_client,
            redis_url=settings.redis_url,
            key_prefix=namespaced_prefix,
            cooldown_seconds=settings.quota_redis_cooldown_seconds,
            operation_timeout_seconds=op_timeout,
            clock=clock,
        )
        try:
            await asyncio.wait_for(injected_ledger.ping(), timeout=ping_timeout_seconds)
        except (RedisError, OSError, TimeoutError, RuntimeError) as exc:
            redacted = redact_url_password(settings.redis_url) or "injected Redis client"
            safe_reason = _scrub_reason(exc)
            injected_ledger.open_circuit()
            _SPEND_LOGGER.error(
                "spend_ledger_unavailable",
                stage="startup_ping",
                app_env=settings.app_env,
                target=redacted,
                reason=safe_reason,
                detail="Spend ledger unavailable at startup; spend checks will fail closed",
            )
        return injected_ledger

    if not settings.redis_url:
        if settings.app_env in {"staging", "production"}:
            reason = f"redis_url not configured in {settings.app_env}"
            _SPEND_LOGGER.error(
                "spend_ledger_unavailable",
                stage="startup_config",
                app_env=settings.app_env,
                target="unconfigured",
                reason=reason,
                detail=(
                    "Spend ledger unavailable: redis_url unset in staging/production; "
                    "failing closed"
                ),
            )
            return FailClosedSpendLedger(reason=reason)
        return InMemorySpendLedger(clock=clock)

    redacted_url = redact_url_password(settings.redis_url)
    try:
        owned_ledger = RedisSpendLedger(
            redis_url=settings.redis_url,
            key_prefix=namespaced_prefix,
            cooldown_seconds=settings.quota_redis_cooldown_seconds,
            operation_timeout_seconds=op_timeout,
            clock=clock,
        )
    except ValueError as exc:
        safe_reason = _scrub_reason(exc)
        _SPEND_LOGGER.error(
            "spend_ledger_unavailable",
            stage="startup_config",
            app_env=settings.app_env,
            target=redacted_url,
            reason=safe_reason,
            detail="Spend ledger unavailable due to invalid Redis configuration; failing closed",
        )
        return FailClosedSpendLedger(reason=f"invalid config ({redacted_url}): {safe_reason}")

    try:
        await asyncio.wait_for(owned_ledger.ping(), timeout=ping_timeout_seconds)
    except (RedisError, OSError, TimeoutError, RuntimeError) as exc:
        safe_reason = _scrub_reason(exc)
        owned_ledger.open_circuit()
        _SPEND_LOGGER.error(
            "spend_ledger_unavailable",
            stage="startup_ping",
            app_env=settings.app_env,
            target=redacted_url,
            reason=safe_reason,
            detail="Spend ledger unavailable at startup; spend checks will fail closed",
        )
    return owned_ledger
