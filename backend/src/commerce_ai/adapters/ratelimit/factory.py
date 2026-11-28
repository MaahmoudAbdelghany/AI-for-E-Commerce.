"""Rate-limiter factory resolving RedisSlidingWindowRateLimiter with memory fallback."""

import asyncio
import logging
from collections.abc import Awaitable, Callable

from redis.asyncio import Redis
from redis.exceptions import RedisError

from commerce_ai.adapters.cache.redis_store import (
    extract_secret_password,
    sanitize_redis_text,
)
from commerce_ai.adapters.ratelimit.redis_limiter import RedisSlidingWindowRateLimiter
from commerce_ai.api.middleware import SlidingWindowRateLimiter
from commerce_ai.config.settings import AppSettings, redact_url_password
from commerce_ai.domain.ports import RateLimiter

logger = logging.getLogger(__name__)


async def create_rate_limiter(
    settings: AppSettings,
    redis_client: Redis | None = None,
    *,
    ping_timeout_seconds: float = 1.0,
    window_seconds: float = 60.0,
    clock: Callable[[], float] | None = None,
    sleep_fn: Callable[[float], Awaitable[None]] | None = None,
) -> RateLimiter:
    """Return RedisSlidingWindowRateLimiter when configured, degrading gracefully on outages.

    - When ``rate_limit_rpm <= 0`` or ``redis_url`` is unset/syntactically invalid, returns a
      plain in-memory ``SlidingWindowRateLimiter``.
    - When ``redis_url`` is syntactically valid (or ``redis_client`` is injected) and startup
      ``ping()`` fails transiently, returns ``RedisSlidingWindowRateLimiter`` with its circuit
      breaker pre-opened (``is_degraded=True``) so requests use in-memory limiting during
      ``cooldown_seconds`` and automatically probe & recover Redis after cooldown expires (R3).
    """
    if settings.rate_limit_rpm <= 0:
        return SlidingWindowRateLimiter(
            limit_rpm=0,
            window_seconds=window_seconds,
            clock=clock,
        )

    secret_pw = extract_secret_password(settings.redis_url)

    if redis_client is not None:
        injected_limiter = RedisSlidingWindowRateLimiter(
            client=redis_client,
            redis_url=settings.redis_url,
            limit_rpm=settings.rate_limit_rpm,
            window_seconds=window_seconds,
            key_prefix=settings.rate_limit_key_prefix,
            cooldown_seconds=settings.rate_limit_redis_cooldown_seconds,
            operation_timeout_seconds=ping_timeout_seconds,
            clock=clock,
            sleep_fn=sleep_fn,
        )
        try:
            await asyncio.wait_for(injected_limiter.ping(), timeout=ping_timeout_seconds)
            return injected_limiter
        except (RedisError, OSError, TimeoutError, RuntimeError) as exc:
            redacted = redact_url_password(settings.redis_url) or "injected Redis client"
            safe_reason = sanitize_redis_text(str(exc), secret_pw) or type(exc).__name__
            injected_limiter.open_circuit()
            logger.warning(
                "Redis rate limiter unavailable at startup (%s); starting degraded with %.1fs "
                "circuit-breaker cooldown to in-memory limiter: %s",
                redacted,
                settings.rate_limit_redis_cooldown_seconds,
                safe_reason,
            )
            return injected_limiter

    if not settings.redis_url:
        return SlidingWindowRateLimiter(
            limit_rpm=settings.rate_limit_rpm,
            window_seconds=window_seconds,
            clock=clock,
        )

    redacted_url = redact_url_password(settings.redis_url)
    try:
        owned_limiter = RedisSlidingWindowRateLimiter(
            redis_url=settings.redis_url,
            limit_rpm=settings.rate_limit_rpm,
            window_seconds=window_seconds,
            key_prefix=settings.rate_limit_key_prefix,
            cooldown_seconds=settings.rate_limit_redis_cooldown_seconds,
            operation_timeout_seconds=ping_timeout_seconds,
            clock=clock,
            sleep_fn=sleep_fn,
        )
    except ValueError as exc:
        safe_reason = sanitize_redis_text(str(exc), secret_pw) or type(exc).__name__
        logger.warning(
            "Invalid Redis rate limiter configuration at %s; falling back to "
            "SlidingWindowRateLimiter (%s)",
            redacted_url,
            safe_reason,
        )
        return SlidingWindowRateLimiter(
            limit_rpm=settings.rate_limit_rpm,
            window_seconds=window_seconds,
            clock=clock,
        )

    try:
        await asyncio.wait_for(owned_limiter.ping(), timeout=ping_timeout_seconds)
        return owned_limiter
    except (RedisError, OSError, TimeoutError, RuntimeError) as exc:
        safe_reason = sanitize_redis_text(str(exc), secret_pw) or type(exc).__name__
        owned_limiter.open_circuit()
        logger.warning(
            "Redis rate limiter unreachable at startup (%s); starting degraded with %.1fs "
            "circuit-breaker cooldown to in-memory limiter: %s",
            redacted_url,
            settings.rate_limit_redis_cooldown_seconds,
            safe_reason,
        )
        return owned_limiter
