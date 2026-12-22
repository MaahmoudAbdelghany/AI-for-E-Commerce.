"""Redis DistributedLock adapter using SET NX PX, WATCH/MULTI/EXEC release, and circuit."""

from __future__ import annotations

import asyncio
import inspect
import logging
import math
import secrets
import time
from collections.abc import Callable
from typing import Any

import redis.asyncio as aioredis
from pydantic import SecretStr
from redis.asyncio import Redis
from redis.exceptions import RedisError, WatchError

from commerce_ai.adapters.cache.redis_store import (
    extract_secret_password,
    sanitize_redis_text,
)
from commerce_ai.config.settings import redact_url_password
from commerce_ai.domain.errors import DistributedLockError
from commerce_ai.domain.resilience import get_current_deadline_budget

logger = logging.getLogger(__name__)


async def _resolve_awaitable(value: Any) -> Any:
    """Await Redis client method outputs whether typed as Awaitable or direct value."""
    if inspect.isawaitable(value):
        return await value
    return value


class RedisDistributedLock:
    """Distributed lock backed by Redis SET NX PX and compare-and-delete via WATCH/MULTI/EXEC.

    Uses atomic ``WATCH``/``MULTI``/``EXEC`` without Lua so it runs identically on real Redis
    and ``fakeredis`` without requiring ``lupa``. Every Redis operation is bounded by
    ``min(operation_timeout_seconds, DeadlineBudget.remaining())`` and protected by a cooldown
    circuit with a single half-open probe.
    """

    def __init__(
        self,
        client: Redis | None = None,
        *,
        redis_url: str | None = None,
        key_prefix: str = "commerce_ai:lock:catalog",
        operation_timeout_seconds: float = 0.25,
        cooldown_seconds: float = 30.0,
        max_release_retries: int = 3,
        initial_circuit_open: bool = False,
        clock: Callable[[], float] | None = None,
    ) -> None:
        cleaned_prefix = key_prefix.strip().rstrip(":")
        if not cleaned_prefix:
            raise ValueError("key_prefix must not be empty")
        if (
            operation_timeout_seconds <= 0.0
            or math.isnan(operation_timeout_seconds)
            or math.isinf(operation_timeout_seconds)
        ):
            raise ValueError("operation_timeout_seconds must be positive")
        if cooldown_seconds <= 0.0 or math.isnan(cooldown_seconds) or math.isinf(cooldown_seconds):
            raise ValueError("cooldown_seconds must be positive")
        if max_release_retries <= 0:
            raise ValueError("max_release_retries must be positive")

        self._key_prefix = cleaned_prefix
        self._operation_timeout_seconds = float(operation_timeout_seconds)
        self._cooldown_seconds = float(cooldown_seconds)
        self._max_release_retries = max_release_retries
        self._monotonic_clock: Callable[[], float] = clock if clock is not None else time.monotonic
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

        socket_timeout = min(self._operation_timeout_seconds, 1.0)
        try:
            self._client = aioredis.from_url(
                redis_url,
                decode_responses=True,
                socket_connect_timeout=socket_timeout,
                socket_timeout=socket_timeout,
            )
        except (RedisError, ValueError, OSError) as exc:
            sanitized = sanitize_redis_text(str(exc), self._secret_password) or type(exc).__name__
            raise DistributedLockError(
                f"Failed to initialize Redis distributed lock ({self._redacted_url}): {sanitized}"
            ) from None
        self._owns_client = True

    @property
    def key_prefix(self) -> str:
        """Return Redis lock key namespace prefix."""
        return self._key_prefix

    @property
    def operation_timeout_seconds(self) -> float:
        """Return per-operation Redis timeout ceiling in seconds."""
        return self._operation_timeout_seconds

    @property
    def cooldown_seconds(self) -> float:
        """Return cooldown circuit duration in seconds."""
        return self._cooldown_seconds

    @property
    def is_circuit_open(self) -> bool:
        """Return True while the Redis cooldown circuit is open."""
        if self._circuit_open_until is None:
            return False
        return self._monotonic_clock() < self._circuit_open_until

    @property
    def is_degraded(self) -> bool:
        """Return True while the lock circuit breaker is open."""
        return self.is_circuit_open

    def open_circuit(self) -> None:
        """Open the cooldown circuit for one full cooldown interval."""
        self._circuit_open_until = self._monotonic_clock() + self._cooldown_seconds

    def _target_label(self) -> str:
        return self._redacted_url or "injected Redis client"

    def _redis_key(self, key: str) -> str:
        prefix_with_sep = f"{self._key_prefix}:"
        if key.startswith(prefix_with_sep):
            return key
        return f"{prefix_with_sep}{key}"

    def _format_error(self, exc: Exception) -> str:
        sanitized = sanitize_redis_text(str(exc), self._secret_password)
        return sanitized if sanitized else type(exc).__name__

    def _effective_timeout(self, *, ignore_deadline_budget: bool = False) -> float:
        if ignore_deadline_budget:
            return self._operation_timeout_seconds
        budget = get_current_deadline_budget()
        if budget is None:
            return self._operation_timeout_seconds
        remaining = budget.remaining()
        if remaining <= 0.0:
            raise DistributedLockError(
                f"Redis distributed lock skipped ({self._target_label()}): "
                "request deadline budget exhausted"
            )
        return min(self._operation_timeout_seconds, remaining)

    async def _run_guarded(
        self,
        operation: str,
        coro_fn: Callable[[], Any],
        *,
        ignore_deadline_budget: bool = False,
    ) -> Any:
        is_half_open_probe = False
        if self._circuit_open_until is not None:
            now_mono = self._monotonic_clock()
            if now_mono < self._circuit_open_until:
                raise DistributedLockError(
                    f"Redis distributed lock circuit open during {operation} "
                    f"({self._target_label()})"
                )
            if self._probe_in_flight:
                raise DistributedLockError(
                    f"Redis distributed lock half-open probe in flight during {operation} "
                    f"({self._target_label()})"
                )
            self._probe_in_flight = True
            is_half_open_probe = True

        try:
            timeout_seconds = self._effective_timeout(
                ignore_deadline_budget=ignore_deadline_budget,
            )
            result = await asyncio.wait_for(coro_fn(), timeout=timeout_seconds)
        except DistributedLockError:
            raise
        except (RedisError, OSError, TimeoutError, TypeError, AttributeError) as exc:
            self.open_circuit()
            safe_reason = self._format_error(exc)
            raise DistributedLockError(
                f"Redis distributed lock {operation} failed ({self._target_label()}): {safe_reason}"
            ) from None
        finally:
            if is_half_open_probe:
                self._probe_in_flight = False

        if is_half_open_probe:
            self._circuit_open_until = None
            logger.info(
                "Redis distributed lock recovered (%s); closing cooldown circuit",
                self._target_label(),
            )
        return result

    async def acquire(self, key: str, *, ttl_ms: int) -> str | None:
        """Acquire lock via SET <prefix>:<key> <token> NX PX <ttl_ms>."""
        if not key or not key.strip():
            raise ValueError("key must not be empty")
        if ttl_ms <= 0:
            raise ValueError("ttl_ms must be positive")

        redis_key = self._redis_key(key)
        token = secrets.token_urlsafe(24)

        async def _op() -> str | None:
            acquired = await _resolve_awaitable(
                self._client.set(redis_key, token, nx=True, px=ttl_ms)
            )
            return token if acquired else None

        result: str | None = await self._run_guarded("acquire", _op)
        return result

    async def release(self, key: str, token: str) -> bool:
        """Release lock only if stored value matches token using WATCH/MULTI/EXEC."""
        if not key or not key.strip():
            raise ValueError("key must not be empty")
        if not token:
            return False

        redis_key = self._redis_key(key)

        async def _op() -> bool:
            for _ in range(self._max_release_retries):
                try:
                    async with self._client.pipeline(transaction=True) as pipe:
                        await _resolve_awaitable(pipe.watch(redis_key))
                        raw_val = await _resolve_awaitable(pipe.get(redis_key))
                        current_token = (
                            raw_val.decode("utf-8")
                            if isinstance(raw_val, (bytes, bytearray))
                            else raw_val
                        )
                        if current_token is None or not secrets.compare_digest(
                            str(current_token), token
                        ):
                            await _resolve_awaitable(pipe.unwatch())  # type: ignore[no-untyped-call]
                            return False
                        pipe.multi()  # type: ignore[no-untyped-call]
                        pipe.delete(redis_key)
                        exec_results = await _resolve_awaitable(pipe.execute())
                        if isinstance(exec_results, (list, tuple)) and exec_results:
                            return bool(int(exec_results[0]) > 0)
                        return False
                except WatchError:
                    continue
            return False

        released: bool = await self._run_guarded(
            "release",
            _op,
            ignore_deadline_budget=True,
        )
        return released

    async def aclose(self) -> None:
        """Close underlying Redis client connections only when owned by this lock."""
        if self._owns_client:
            await _resolve_awaitable(self._client.aclose())
