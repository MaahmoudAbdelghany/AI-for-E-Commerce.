"""Factories resolving DailyQuotaStore (fail-open) and SpendLedger (fail-closed)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

from redis.asyncio import Redis
from redis.exceptions import RedisError

from commerce_ai.adapters.cache.redis_store import (
    extract_secret_password,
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
from commerce_ai.config.settings import AppSettings, redact_url_password
from commerce_ai.domain.ports import DailyQuotaStore, SpendLedger

logger = logging.getLogger(__name__)


async def create_quota_store(
    settings: AppSettings,
    redis_client: Redis | None = None,
    *,
    ping_timeout_seconds: float = 1.0,
    clock: Callable[[], float] | None = None,
) -> DailyQuotaStore:
    """Return RedisDailyQuotaStore when configured, failing open to memory on outages."""
    secret_pw = extract_secret_password(settings.redis_url)

    if redis_client is not None:
        injected_store = RedisDailyQuotaStore(
            client=redis_client,
            redis_url=settings.redis_url,
            key_prefix=settings.quota_key_prefix,
            cooldown_seconds=settings.quota_redis_cooldown_seconds,
            operation_timeout_seconds=ping_timeout_seconds,
            clock=clock,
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
        return InMemoryDailyQuotaStore(clock=clock)

    redacted_url = redact_url_password(settings.redis_url)
    try:
        owned_store = RedisDailyQuotaStore(
            redis_url=settings.redis_url,
            key_prefix=settings.quota_key_prefix,
            cooldown_seconds=settings.quota_redis_cooldown_seconds,
            operation_timeout_seconds=ping_timeout_seconds,
            clock=clock,
        )
    except ValueError as exc:
        safe_reason = sanitize_redis_text(str(exc), secret_pw) or type(exc).__name__
        logger.warning(
            "Invalid Redis daily quota configuration at %s; failing open to "
            "InMemoryDailyQuotaStore (%s)",
            redacted_url,
            safe_reason,
        )
        return InMemoryDailyQuotaStore(clock=clock)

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
    ping_timeout_seconds: float = 1.0,
    clock: Callable[[], float] | None = None,
) -> SpendLedger:
    """Return InMemorySpendLedger when redis_url is None; fail-closed RedisSpendLedger otherwise."""
    secret_pw = extract_secret_password(settings.redis_url)

    if redis_client is not None:
        injected_ledger = RedisSpendLedger(
            client=redis_client,
            redis_url=settings.redis_url,
            key_prefix=settings.spend_ledger_key_prefix,
            operation_timeout_seconds=ping_timeout_seconds,
            clock=clock,
        )
        try:
            await asyncio.wait_for(injected_ledger.ping(), timeout=ping_timeout_seconds)
        except (RedisError, OSError, TimeoutError, RuntimeError) as exc:
            redacted = redact_url_password(settings.redis_url) or "injected Redis client"
            safe_reason = sanitize_redis_text(str(exc), secret_pw) or type(exc).__name__
            logger.error(
                "Redis spend ledger unavailable at startup (%s); spend checks will fail closed: %s",
                redacted,
                safe_reason,
            )
        return injected_ledger

    if not settings.redis_url:
        return InMemorySpendLedger(clock=clock)

    redacted_url = redact_url_password(settings.redis_url)
    try:
        owned_ledger = RedisSpendLedger(
            redis_url=settings.redis_url,
            key_prefix=settings.spend_ledger_key_prefix,
            operation_timeout_seconds=ping_timeout_seconds,
            clock=clock,
        )
    except ValueError as exc:
        safe_reason = sanitize_redis_text(str(exc), secret_pw) or type(exc).__name__
        logger.error(
            "Invalid Redis spend ledger configuration (%s); failing closed: %s",
            redacted_url,
            safe_reason,
        )
        return FailClosedSpendLedger(reason=f"invalid config ({redacted_url}): {safe_reason}")

    try:
        await asyncio.wait_for(owned_ledger.ping(), timeout=ping_timeout_seconds)
    except (RedisError, OSError, TimeoutError, RuntimeError) as exc:
        safe_reason = sanitize_redis_text(str(exc), secret_pw) or type(exc).__name__
        logger.error(
            "Redis spend ledger unreachable at startup (%s); spend checks will fail closed: %s",
            redacted_url,
            safe_reason,
        )
    return owned_ledger
