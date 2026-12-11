"""Factory resolving Redis, in-memory, or disabled DistributedLock from AppSettings."""

from __future__ import annotations

from collections.abc import Callable

from redis.asyncio import Redis

from commerce_ai.adapters.lock.memory import InMemoryDistributedLock
from commerce_ai.adapters.lock.redis_lock import RedisDistributedLock
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.ports import DistributedLock


def create_distributed_lock(
    settings: AppSettings,
    *,
    redis_client: Redis | None = None,
    clock: Callable[[], float] | None = None,
) -> DistributedLock | None:
    """Resolve DistributedLock adapter: None when disabled, Redis when client given, else memory."""
    if not settings.distributed_lock_enabled:
        return None
    if redis_client is not None:
        return RedisDistributedLock(
            client=redis_client,
            redis_url=settings.redis_url,
            key_prefix=settings.distributed_lock_key_prefix,
            operation_timeout_seconds=settings.distributed_lock_operation_timeout_seconds,
            cooldown_seconds=settings.distributed_lock_redis_cooldown_seconds,
            clock=clock,
        )
    return InMemoryDistributedLock(clock=clock)
