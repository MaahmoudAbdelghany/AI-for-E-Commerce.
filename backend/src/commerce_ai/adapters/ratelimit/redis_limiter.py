"""Atomic Redis ZSET sliding-window rate limiter with circuit-breaker in-memory fallback."""

import asyncio
import inspect
import logging
import math
import random
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import redis.asyncio as aioredis
from pydantic import SecretStr
from redis.asyncio import Redis
from redis.exceptions import RedisError, WatchError

from commerce_ai.adapters.cache.redis_store import (
    DEFAULT_REDIS_MAX_CONNECTIONS,
    DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS,
    extract_secret_password,
    sanitize_redis_text,
)
from commerce_ai.api.middleware import SlidingWindowRateLimiter
from commerce_ai.config.settings import redact_url_password
from commerce_ai.domain.resilience import get_current_deadline_budget
from commerce_ai.domain.telemetry import (
    SecretInput,
    hash_client_ip,
    tag_hmac_digest,
    unwrap_hmac_tag,
)

logger = logging.getLogger(__name__)


async def _resolve_awaitable(value: Any) -> Any:
    """Await Redis client method outputs whether typed as Awaitable or direct value."""
    if inspect.isawaitable(value):
        return await value
    return value


class RedisSlidingWindowRateLimiter:
    """Distributed per-client sliding-window rate limiter backed by Redis ZSET transactions.

    Uses atomic ``WATCH``/``MULTI``/``EXEC`` transactions with bounded jittered ``WatchError``
    retries so it runs identically on real Redis and ``fakeredis`` without requiring Lua/``lupa``.
    Per-key ``WatchError`` exhaustion falls back for that request without opening the container-wide
    circuit breaker. Transport errors/timeouts open a bounded circuit-breaker cooldown with a
    half-open single-flight probe gate and delegate seamlessly to an in-memory
    ``SlidingWindowRateLimiter`` (INV-08).
    """

    def __init__(
        self,
        client: Redis | None = None,
        *,
        redis_url: str | None = None,
        limit_rpm: int = 60,
        window_seconds: float = 60.0,
        key_prefix: str = "commerce_ai:rl",
        cooldown_seconds: float = 30.0,
        max_retries: int = 5,
        retry_backoff_base_seconds: float = 0.005,
        operation_timeout_seconds: float = DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS,
        max_connections: int = DEFAULT_REDIS_MAX_CONNECTIONS,
        max_fallback_clients: int = 10_000,
        initial_circuit_open: bool = False,
        clock: Callable[[], float] | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] | None = None,
        fallback_limiter: SlidingWindowRateLimiter | None = None,
        hmac_key: SecretInput | bytes = None,
    ) -> None:
        if limit_rpm < 0:
            raise ValueError("limit_rpm must be >= 0")
        if window_seconds <= 0.0 or math.isnan(window_seconds) or math.isinf(window_seconds):
            raise ValueError("window_seconds must be positive")
        cleaned_prefix = key_prefix.strip().rstrip(":")
        if not cleaned_prefix:
            raise ValueError("key_prefix must not be empty")
        if cooldown_seconds <= 0.0 or math.isnan(cooldown_seconds) or math.isinf(cooldown_seconds):
            raise ValueError("cooldown_seconds must be positive")
        if max_retries <= 0:
            raise ValueError("max_retries must be positive")
        if (
            retry_backoff_base_seconds < 0.0
            or math.isnan(retry_backoff_base_seconds)
            or math.isinf(retry_backoff_base_seconds)
        ):
            raise ValueError("retry_backoff_base_seconds must be >= 0")
        if (
            operation_timeout_seconds <= 0.0
            or math.isnan(operation_timeout_seconds)
            or math.isinf(operation_timeout_seconds)
        ):
            raise ValueError("operation_timeout_seconds must be positive")

        self._limit_rpm = limit_rpm
        self._window_seconds = window_seconds
        self._window_ms = max(1, int(math.ceil(window_seconds * 1000.0)))
        self._key_prefix = cleaned_prefix
        self._cooldown_seconds = cooldown_seconds
        self._max_retries = max_retries
        self._retry_backoff_base_seconds = retry_backoff_base_seconds
        self._operation_timeout_seconds = operation_timeout_seconds

        # Production uses wall-clock time.time for cross-container ZSET scores and
        # time.monotonic for local circuit-breaker cooldown; tests can pass one deterministic clock.
        self._wall_clock: Callable[[], float] = clock if clock is not None else time.time
        self._monotonic_clock: Callable[[], float] = clock if clock is not None else time.monotonic
        self._sleep_fn: Callable[[float], Awaitable[None]] = (
            sleep_fn if sleep_fn is not None else asyncio.sleep
        )

        self._hmac_key = hmac_key
        self._fallback: SlidingWindowRateLimiter = (
            fallback_limiter
            if fallback_limiter is not None
            else SlidingWindowRateLimiter(
                limit_rpm=limit_rpm,
                window_seconds=window_seconds,
                max_clients=max_fallback_clients,
                clock=clock,
                hmac_key=hmac_key,
            )
        )
        self._circuit_open_until: float | None = (
            self._monotonic_clock() + self._cooldown_seconds if initial_circuit_open else None
        )
        self._probe_in_flight: bool = False

        self._redacted_url: str | None = redact_url_password(redis_url)
        self._secret_password: SecretStr | None = extract_secret_password(redis_url)

        if client is not None:
            self._client: Redis = client
            self._owns_client = False
            return

        if redis_url is None or not redis_url.strip():
            raise ValueError("Either a Redis client or a non-empty redis_url is required")

        socket_timeout = min(operation_timeout_seconds, 1.0)
        try:
            self._client = aioredis.from_url(
                redis_url,
                decode_responses=True,
                max_connections=max_connections,
                socket_connect_timeout=socket_timeout,
                socket_timeout=socket_timeout,
            )
        except (RedisError, ValueError, OSError) as exc:
            sanitized = sanitize_redis_text(str(exc), self._secret_password) or type(exc).__name__
            raise ValueError(
                f"Failed to initialize Redis rate limiter for {self._redacted_url}: {sanitized}"
            ) from None
        self._owns_client = True

    @property
    def limit_rpm(self) -> int:
        """Return configured requests-per-minute limit (0 disables limiting)."""
        return self._limit_rpm

    @property
    def window_seconds(self) -> float:
        """Return sliding window duration in seconds."""
        return self._window_seconds

    @property
    def key_prefix(self) -> str:
        """Return Redis key namespace prefix."""
        return self._key_prefix

    @property
    def cooldown_seconds(self) -> float:
        """Return circuit-breaker cooldown duration in seconds."""
        return self._cooldown_seconds

    @property
    def is_circuit_open(self) -> bool:
        """Return True while the Redis circuit-breaker cooldown is currently active."""
        if self._circuit_open_until is None:
            return False
        return self._monotonic_clock() < self._circuit_open_until

    @property
    def is_degraded(self) -> bool:
        """Return True while degraded to the in-memory fallback limiter."""
        return self.is_circuit_open

    def open_circuit(self) -> None:
        """Open the circuit breaker for one full cooldown interval."""
        self._circuit_open_until = self._monotonic_clock() + self._cooldown_seconds

    def _hash_client_key(self, client_key: str) -> str:
        prehashed = unwrap_hmac_tag(client_key)
        if prehashed is not None:
            return prehashed
        return hash_client_ip(client_key, self._hmac_key, namespace="rl")

    def _redis_key(self, hashed_client_key: str) -> str:
        return f"{self._key_prefix}:{hashed_client_key}"

    def _format_error(self, exc: Exception) -> str:
        sanitized = sanitize_redis_text(str(exc), self._secret_password)
        return sanitized if sanitized else type(exc).__name__

    async def ping(self) -> bool:
        """Check Redis reachability with credential-scrubbed error wrapping."""
        try:
            return bool(await _resolve_awaitable(self._client.ping()))
        except (RedisError, OSError, TimeoutError) as exc:
            target = self._redacted_url or "injected Redis client"
            safe_reason = self._format_error(exc)
            raise RuntimeError(
                f"Redis rate limiter ping failed ({target}): {safe_reason}"
            ) from None

    async def _check_redis(self, client_key: str) -> tuple[bool, int]:
        """Execute an atomic WATCH/MULTI/EXEC ZSET sliding-window check in Redis."""
        redis_key = self._redis_key(client_key)
        max_retry = max(1, int(math.ceil(self._window_seconds)))

        for attempt in range(self._max_retries):
            try:
                async with self._client.pipeline(transaction=True) as pipe:
                    await _resolve_awaitable(pipe.watch(redis_key))
                    now = self._wall_clock()
                    cutoff = now - self._window_seconds
                    exclusive_cutoff = f"({cutoff}"

                    active_count = int(
                        await _resolve_awaitable(pipe.zcount(redis_key, exclusive_cutoff, "+inf"))
                    )
                    if active_count >= self._limit_rpm:
                        oldest_entries: Any = await _resolve_awaitable(
                            pipe.zrangebyscore(
                                redis_key,
                                exclusive_cutoff,
                                "+inf",
                                start=0,
                                num=1,
                                withscores=True,
                            )
                        )
                        await _resolve_awaitable(pipe.unwatch())  # type: ignore[no-untyped-call]
                        if not oldest_entries:
                            continue
                        oldest_score = float(oldest_entries[0][1])
                        remaining = max(0.0, (oldest_score + self._window_seconds) - now)
                        retry_after = max(1, min(max_retry, math.ceil(remaining)))
                        return False, retry_after

                    member = f"{now:.6f}:{uuid.uuid4().hex}"
                    pipe.multi()  # type: ignore[no-untyped-call]
                    pipe.zremrangebyscore(redis_key, "-inf", cutoff)
                    pipe.zadd(redis_key, {member: now})
                    pipe.pexpire(redis_key, self._window_ms)
                    await _resolve_awaitable(pipe.execute())
                    return True, 0
            except WatchError:
                if attempt + 1 < self._max_retries and self._retry_backoff_base_seconds > 0.0:
                    upper = min(0.05, self._retry_backoff_base_seconds * (attempt + 1))
                    delay = random.uniform(upper * 0.5, upper)
                    await self._sleep_fn(delay)
                continue

        raise WatchError(
            f"Redis sliding-window WATCH retries exhausted after {self._max_retries} attempts"
        )

    async def check(self, client_key: str) -> tuple[bool, int]:
        """Record a request if under limit; degrade cleanly to memory on Redis failures."""
        if self._limit_rpm <= 0:
            return True, 0

        hashed_key = self._hash_client_key(client_key)
        tagged_key = tag_hmac_digest(hashed_key)

        is_half_open_probe = False
        if self._circuit_open_until is not None:
            now_mono = self._monotonic_clock()
            if now_mono < self._circuit_open_until:
                return await self._fallback.check(tagged_key)
            # Half-open single-flight gate: only one coroutine probes Redis at cooldown expiry.
            if self._probe_in_flight:
                return await self._fallback.check(tagged_key)
            self._probe_in_flight = True
            is_half_open_probe = True

        budget = get_current_deadline_budget()
        effective_timeout = self._operation_timeout_seconds
        if budget is not None:
            remaining = budget.remaining()
            if remaining <= 0.0:
                if is_half_open_probe:
                    self._probe_in_flight = False
                return await self._fallback.check(tagged_key)
            effective_timeout = min(effective_timeout, remaining)

        try:
            result = await asyncio.wait_for(
                self._check_redis(hashed_key),
                timeout=effective_timeout,
            )
        except WatchError as exc:
            # Per-key contention proves Redis responded; degrade only this request without
            # opening the container-wide circuit breaker.
            if is_half_open_probe:
                self._circuit_open_until = None
            target = self._redacted_url or "injected Redis client"
            safe_reason = self._format_error(exc)
            logger.warning(
                "Redis rate limiter WATCH contention exhausted (%s); falling back to "
                "in-memory limiter for this request: %s",
                target,
                safe_reason,
            )
            return await self._fallback.check(tagged_key)
        except (RedisError, OSError, TimeoutError) as exc:
            self.open_circuit()
            target = self._redacted_url or "injected Redis client"
            safe_reason = self._format_error(exc)
            logger.warning(
                "Redis rate limiter unavailable (%s); opening %.1fs circuit breaker and "
                "falling back to in-memory limiter: %s",
                target,
                self._cooldown_seconds,
                safe_reason,
            )
            return await self._fallback.check(tagged_key)
        finally:
            if is_half_open_probe:
                self._probe_in_flight = False

        if is_half_open_probe:
            self._circuit_open_until = None
            target = self._redacted_url or "injected Redis client"
            logger.info("Redis rate limiter recovered (%s); closing circuit breaker", target)
        return result

    async def aclose(self) -> None:
        """Close underlying Redis client connections when owned by this limiter."""
        if self._owns_client:
            await _resolve_awaitable(self._client.aclose())
