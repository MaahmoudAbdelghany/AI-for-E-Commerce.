"""Cache factory resolving RedisCacheStore with runtime fallback and recovery probing."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable

from redis.asyncio import Redis
from redis.exceptions import RedisError

from commerce_ai.adapters.cache.memory import InMemoryTTLCache
from commerce_ai.adapters.cache.redis_store import (
    DEFAULT_REDIS_COOLDOWN_SECONDS,
    DEFAULT_REDIS_MAX_CONNECTIONS,
    DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS,
    RedisCacheStore,
    extract_secret_password,
    sanitize_redis_text,
)
from commerce_ai.config.settings import AppSettings, redact_url_password
from commerce_ai.domain.errors import CacheStoreError
from commerce_ai.domain.ports import CacheStore

logger = logging.getLogger(__name__)


async def create_cache_store(
    settings: AppSettings,
    redis_client: Redis | None = None,
    *,
    ping_timeout_seconds: float = DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS,
    operation_timeout_seconds: float = DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS,
    allow_degraded_redis: bool = False,
    enable_memory_fallback: bool = False,
    key_prefix: str | None = None,
    fallback_max_entries: int = 1024,
    cooldown_seconds: float = DEFAULT_REDIS_COOLDOWN_SECONDS,
    clock: Callable[[], float] | None = None,
) -> CacheStore:
    """Return RedisCacheStore when configured; supports degraded recovery probing (F-50)."""
    secret_pw = extract_secret_password(settings.redis_url)
    resolved_prefix = key_prefix if key_prefix is not None else f"commerce_ai:{settings.app_env}"
    use_runtime_fallback = enable_memory_fallback or allow_degraded_redis

    if redis_client is not None:
        injected_store = RedisCacheStore(
            client=redis_client,
            redis_url=settings.redis_url,
            socket_connect_timeout=min(ping_timeout_seconds, operation_timeout_seconds),
            socket_timeout=operation_timeout_seconds,
            operation_timeout_seconds=operation_timeout_seconds,
            key_prefix=resolved_prefix,
            cooldown_seconds=cooldown_seconds,
            enable_memory_fallback=use_runtime_fallback,
            fallback_max_entries=fallback_max_entries,
            clock=clock,
        )
        try:
            await asyncio.wait_for(injected_store.ping(), timeout=ping_timeout_seconds)
            return injected_store
        except (CacheStoreError, RedisError, OSError, TimeoutError) as exc:
            redacted = redact_url_password(settings.redis_url) or "injected Redis client"
            safe_reason = sanitize_redis_text(str(exc), secret_pw)
            if allow_degraded_redis:
                injected_store.open_circuit()
                logger.warning(
                    "Redis cache unavailable at startup (%s); starting degraded with %.1fs "
                    "circuit-breaker cooldown and runtime memory fallback: %s",
                    redacted,
                    cooldown_seconds,
                    safe_reason,
                )
                return injected_store
            logger.warning(
                "Redis cache unavailable (%s); falling back to InMemoryTTLCache: %s",
                redacted,
                safe_reason,
            )
            return InMemoryTTLCache(clock=clock, max_entries=fallback_max_entries)

    if not settings.redis_url:
        return InMemoryTTLCache(clock=clock, max_entries=fallback_max_entries)

    redacted_url: str | None = None
    owned_store: RedisCacheStore | None = None
    try:
        redacted_url = redact_url_password(settings.redis_url)
        owned_store = RedisCacheStore(
            redis_url=settings.redis_url,
            socket_connect_timeout=min(ping_timeout_seconds, operation_timeout_seconds),
            socket_timeout=operation_timeout_seconds,
            operation_timeout_seconds=operation_timeout_seconds,
            max_connections=DEFAULT_REDIS_MAX_CONNECTIONS,
            key_prefix=resolved_prefix,
            cooldown_seconds=cooldown_seconds,
            enable_memory_fallback=use_runtime_fallback,
            fallback_max_entries=fallback_max_entries,
            clock=clock,
        )
    except (CacheStoreError, RedisError, OSError, ValueError) as exc:
        if redacted_url is None:
            redacted_url = redact_url_password(settings.redis_url)
        safe_reason = sanitize_redis_text(str(exc), secret_pw)
        logger.warning(
            "Invalid Redis cache configuration at %s; falling back to InMemoryTTLCache (%s)",
            redacted_url,
            safe_reason,
        )
        return InMemoryTTLCache(clock=clock, max_entries=fallback_max_entries)

    try:
        await asyncio.wait_for(owned_store.ping(), timeout=ping_timeout_seconds)
        return owned_store
    except (CacheStoreError, RedisError, OSError, TimeoutError) as exc:
        safe_reason = sanitize_redis_text(str(exc), secret_pw)
        if allow_degraded_redis:
            owned_store.open_circuit()
            logger.warning(
                "Redis cache unreachable at startup (%s); starting degraded with %.1fs "
                "circuit-breaker cooldown and runtime memory fallback (%s)",
                redacted_url,
                cooldown_seconds,
                safe_reason,
            )
            return owned_store
        with contextlib.suppress(RedisError, OSError, CacheStoreError):
            await owned_store.aclose()
        logger.warning(
            "Redis cache unreachable at %s; falling back to InMemoryTTLCache (%s)",
            redacted_url,
            safe_reason,
        )
        return InMemoryTTLCache(clock=clock, max_entries=fallback_max_entries)
