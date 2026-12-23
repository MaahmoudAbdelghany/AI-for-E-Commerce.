"""Async Redis cache adapter with circuit breaker, deadline cap, and runtime memory fallback."""

from __future__ import annotations

import asyncio
import inspect
import logging
import math
import re
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import quote, unquote, urlsplit

import redis.asyncio as aioredis
from pydantic import SecretStr
from redis.asyncio import Redis
from redis.exceptions import RedisError

from commerce_ai.adapters.cache.memory import InMemoryTTLCache
from commerce_ai.config.settings import redact_url_password
from commerce_ai.domain.errors import CacheStoreError
from commerce_ai.domain.resilience import CircuitBreaker, get_current_deadline_budget

logger = logging.getLogger(__name__)

DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS: float = 0.25
DEFAULT_REDIS_MAX_CONNECTIONS: int = 50
DEFAULT_REDIS_COOLDOWN_SECONDS: float = 30.0

_URL_CREDENTIALS_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://[^:/?#\s]*):([^\s/?#]+)@")
_QUERY_SECRET_RE = re.compile(
    r"([?&](?:password|passwd|pwd|pass|token|secret|api[_-]?key)=)([^&#\s]+)",
    re.IGNORECASE,
)
_PASSWORD_KWARG_RE = re.compile(r"(password\s*=\s*['\"]?)([^'\",\s\)]+)(['\"]?)", re.IGNORECASE)


def extract_secret_password(redis_url: str | None) -> SecretStr | None:
    """Extract an optional URL password wrapped in SecretStr without exposing raw text."""
    if not redis_url:
        return None
    raw_password: str | None = None
    try:
        parsed = urlsplit(redis_url)
        raw_password = parsed.password
        _ = parsed.username
        _ = parsed.hostname
        _ = parsed.port
        _ = parsed.query
    except ValueError:
        if raw_password is None:
            match = _URL_CREDENTIALS_RE.search(redis_url)
            if match is not None:
                raw_password = match.group(2)
    if not raw_password:
        return None
    decoded = unquote(raw_password)
    return SecretStr(decoded) if decoded else None


def sanitize_redis_text(text: str, secret_password: SecretStr | None = None) -> str:
    """Strip any URL credentials, query secrets, or password arguments from Redis diagnostics."""
    sanitized = _URL_CREDENTIALS_RE.sub(r"\1:***@", text)
    sanitized = _QUERY_SECRET_RE.sub(r"\1***", sanitized)
    sanitized = _PASSWORD_KWARG_RE.sub(r"\1***\3", sanitized)
    if secret_password is not None:
        raw_secret = secret_password.get_secret_value()
        if raw_secret:
            sanitized = sanitized.replace(raw_secret, "***")
            encoded_secret = quote(raw_secret, safe="")
            if encoded_secret != raw_secret:
                sanitized = sanitized.replace(encoded_secret, "***")
    return sanitized


def namespace_redis_key_prefix(prefix: str, app_env: str) -> str:
    """Ensure Redis key prefix includes ``app_env`` once for staging/prod isolation (F-73)."""
    cleaned_prefix = prefix.strip().rstrip(":")
    cleaned_env = app_env.strip().lower()
    if not cleaned_prefix:
        return f"commerce_ai:{cleaned_env}" if cleaned_env else "commerce_ai"
    if not cleaned_env:
        return cleaned_prefix
    segments = [seg for seg in cleaned_prefix.split(":") if seg]
    if cleaned_env in segments:
        return ":".join(segments)
    return ":".join([segments[0], cleaned_env, *segments[1:]])


def create_shared_redis_client(
    redis_url: str,
    *,
    max_connections: int = DEFAULT_REDIS_MAX_CONNECTIONS,
    socket_connect_timeout: float = DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS,
    socket_timeout: float = DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS,
) -> Redis:
    """Construct one pooled async Redis client shared across all backend adapters (F-56)."""
    if not redis_url or not redis_url.strip():
        raise ValueError("redis_url must not be empty")
    if max_connections <= 0:
        raise ValueError("max_connections must be positive")
    secret_pw = extract_secret_password(redis_url)
    redacted_url = redact_url_password(redis_url)
    try:
        return aioredis.from_url(
            redis_url,
            decode_responses=True,
            max_connections=max_connections,
            socket_connect_timeout=socket_connect_timeout,
            socket_timeout=socket_timeout,
        )
    except (RedisError, ValueError, OSError) as exc:
        sanitized = sanitize_redis_text(str(exc), secret_pw) or type(exc).__name__
        raise ValueError(
            f"Failed to initialize shared Redis pool for {redacted_url}: {sanitized}"
        ) from None


async def _resolve_awaitable(value: Any) -> Any:
    """Await Redis client method outputs whether typed as Awaitable or direct value."""
    if inspect.isawaitable(value):
        return await value
    return value


class RedisCacheStore:
    """Async Redis CacheStore with CircuitBreaker, DeadlineBudget cap, and runtime fallback."""

    def __init__(
        self,
        client: Redis | None = None,
        *,
        redis_url: str | None = None,
        socket_connect_timeout: float = DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS,
        socket_timeout: float = DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS,
        operation_timeout_seconds: float = DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS,
        max_connections: int = DEFAULT_REDIS_MAX_CONNECTIONS,
        key_prefix: str | None = None,
        cooldown_seconds: float = DEFAULT_REDIS_COOLDOWN_SECONDS,
        consecutive_failures: int = 1,
        initial_circuit_open: bool = False,
        enable_memory_fallback: bool = False,
        fallback_cache: InMemoryTTLCache | None = None,
        fallback_max_entries: int = 1024,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if not math.isfinite(operation_timeout_seconds) or operation_timeout_seconds <= 0.0:
            raise ValueError("operation_timeout_seconds must be positive")
        if not math.isfinite(cooldown_seconds) or cooldown_seconds <= 0.0:
            raise ValueError("cooldown_seconds must be positive")
        if max_connections <= 0:
            raise ValueError("max_connections must be positive")

        self._redacted_url: str | None = redact_url_password(redis_url)
        self._secret_password: SecretStr | None = extract_secret_password(redis_url)
        self._operation_timeout_seconds = float(operation_timeout_seconds)
        self._cooldown_seconds = float(cooldown_seconds)
        self._key_prefix: str | None = (
            key_prefix.strip().rstrip(":") if key_prefix and key_prefix.strip() else None
        )
        self._monotonic_clock: Callable[[], float] = clock if clock is not None else time.monotonic
        self._breaker = CircuitBreaker(
            "redis_cache",
            consecutive_failures=max(1, consecutive_failures),
            error_rate_threshold=0.5,
            window_seconds=30.0,
            open_seconds=self._cooldown_seconds,
            min_samples=max(1, consecutive_failures),
            clock=self._monotonic_clock,
        )
        if initial_circuit_open:
            self.open_circuit()

        self._fallback: InMemoryTTLCache | None = (
            fallback_cache
            if fallback_cache is not None
            else (
                InMemoryTTLCache(clock=self._monotonic_clock, max_entries=fallback_max_entries)
                if enable_memory_fallback
                else None
            )
        )
        self._fallback_lock = asyncio.Lock()

        if client is not None:
            self._client: Redis = client
            self._owns_client = False
            return

        if redis_url is None or not redis_url.strip():
            raise CacheStoreError("Either a Redis client or a non-empty redis_url is required")

        try:
            self._client = aioredis.from_url(
                redis_url,
                decode_responses=True,
                max_connections=max_connections,
                socket_connect_timeout=socket_connect_timeout,
                socket_timeout=socket_timeout,
            )
        except (RedisError, ValueError, OSError) as exc:
            sanitized = sanitize_redis_text(str(exc), self._secret_password)
            raise CacheStoreError(
                f"Failed to initialize Redis client for {self._redacted_url}: {sanitized}"
            ) from exc
        self._owns_client = True

    @property
    def key_prefix(self) -> str | None:
        """Return optional env-scoped Redis key prefix."""
        return self._key_prefix

    @property
    def operation_timeout_seconds(self) -> float:
        """Return per-operation Redis timeout ceiling in seconds."""
        return self._operation_timeout_seconds

    @property
    def is_circuit_open(self) -> bool:
        """Return True while the Redis cache circuit breaker is open."""
        return self._breaker.snapshot() == "open"

    @property
    def is_degraded(self) -> bool:
        """Return True while degraded away from healthy closed Redis state."""
        return self._breaker.snapshot() != "closed"

    def open_circuit(self) -> None:
        """Open the cache circuit breaker immediately for one cooldown window."""
        for _ in range(5):
            if self._breaker.snapshot() == "open":
                return
            self._breaker.record_failure()

    def _redis_key(self, key: str) -> str:
        if not self._key_prefix:
            return key
        prefix_with_sep = f"{self._key_prefix}:"
        if key.startswith(prefix_with_sep):
            return key
        if self._key_prefix.startswith("commerce_ai:") and key.startswith("commerce_ai:"):
            return f"{self._key_prefix}:{key[len('commerce_ai:') :]}"
        return f"{prefix_with_sep}{key}"

    def _target_label(self) -> str:
        return self._redacted_url or "injected Redis client"

    def _wrap_error(self, operation: str, exc: Exception) -> CacheStoreError:
        sanitized = sanitize_redis_text(str(exc), self._secret_password)
        target = f" ({self._redacted_url})" if self._redacted_url else ""
        return CacheStoreError(f"Redis {operation} failed{target}: {sanitized}")

    def _circuit_open_error(self, operation: str) -> CacheStoreError:
        target = f" ({self._redacted_url})" if self._redacted_url else ""
        return CacheStoreError(f"Redis {operation} skipped: circuit open{target}")

    def _effective_timeout(self) -> float | None:
        budget = get_current_deadline_budget()
        if budget is None:
            return self._operation_timeout_seconds
        remaining = budget.remaining()
        if remaining <= 0.0:
            return None
        return min(self._operation_timeout_seconds, remaining)

    async def ping(self) -> bool:
        """Check Redis server reachability bounded by operation timeout."""
        try:
            return bool(
                await asyncio.wait_for(
                    _resolve_awaitable(self._client.ping()),
                    timeout=self._operation_timeout_seconds,
                )
            )
        except (RedisError, OSError, TimeoutError) as exc:
            raise self._wrap_error("ping", exc) from exc

    async def get(self, key: str) -> str | None:
        """Fetch UTF-8 string value with circuit-breaker fast-fail and runtime memory fallback."""
        lease = self._breaker.acquire_lease()
        if not lease.allowed:
            if self._fallback is not None:
                return await self._fallback.get(key)
            raise self._circuit_open_error("get")

        timeout_seconds = self._effective_timeout()
        if timeout_seconds is None:
            if lease.is_probe:
                self._breaker.release_probe(lease)
            if self._fallback is not None:
                return await self._fallback.get(key)
            raise CacheStoreError(
                f"Redis get skipped ({self._target_label()}): request deadline exhausted"
            )

        redis_key = self._redis_key(key)
        try:
            raw: Any = await asyncio.wait_for(
                _resolve_awaitable(self._client.get(redis_key)),
                timeout=timeout_seconds,
            )
        except asyncio.CancelledError:
            if lease.is_probe:
                self._breaker.release_probe(lease)
            raise
        except (RedisError, OSError, TimeoutError) as exc:
            self._breaker.record_failure(lease)
            if self._fallback is not None:
                logger.warning(
                    "Redis cache get unavailable (%s); serving runtime memory fallback: %s",
                    self._target_label(),
                    sanitize_redis_text(str(exc), self._secret_password) or type(exc).__name__,
                )
                return await self._fallback.get(key)
            raise self._wrap_error("get", exc) from exc

        if isinstance(raw, (bytes, bytearray)):
            try:
                decoded = bytes(raw).decode("utf-8")
            except UnicodeDecodeError as exc:
                if lease.is_probe:
                    self._breaker.release_probe(lease)
                raise CacheStoreError(
                    f"Redis get failed for key {key!r}: invalid UTF-8 payload"
                ) from exc
            self._breaker.record_success(lease)
            return decoded

        self._breaker.record_success(lease)
        if raw is None:
            return None
        return str(raw)

    async def set(self, key: str, value: str, ttl_seconds: int) -> None:
        """Store UTF-8 string value with EX TTL, circuit breaker, and runtime memory fallback."""
        lease = self._breaker.acquire_lease()
        if not lease.allowed:
            if self._fallback is not None:
                await self._fallback.set(key, value, ttl_seconds)
                return
            raise self._circuit_open_error("set")

        timeout_seconds = self._effective_timeout()
        if timeout_seconds is None:
            if lease.is_probe:
                self._breaker.release_probe(lease)
            if self._fallback is not None:
                await self._fallback.set(key, value, ttl_seconds)
                return
            raise CacheStoreError(
                f"Redis set skipped ({self._target_label()}): request deadline exhausted"
            )

        redis_key = self._redis_key(key)
        try:
            if ttl_seconds <= 0:
                await asyncio.wait_for(
                    _resolve_awaitable(self._client.delete(redis_key)),
                    timeout=timeout_seconds,
                )
            else:
                await asyncio.wait_for(
                    _resolve_awaitable(self._client.set(redis_key, value, ex=ttl_seconds)),
                    timeout=timeout_seconds,
                )
        except asyncio.CancelledError:
            if lease.is_probe:
                self._breaker.release_probe(lease)
            raise
        except (RedisError, OSError, TimeoutError) as exc:
            self._breaker.record_failure(lease)
            if self._fallback is not None:
                logger.warning(
                    "Redis cache set unavailable (%s); writing runtime memory fallback: %s",
                    self._target_label(),
                    sanitize_redis_text(str(exc), self._secret_password) or type(exc).__name__,
                )
                await self._fallback.set(key, value, ttl_seconds)
                return
            raise self._wrap_error("set", exc) from exc

        self._breaker.record_success(lease)

    async def _fallback_set_if_absent(self, key: str, value: str, ttl_seconds: int) -> bool:
        assert self._fallback is not None
        async with self._fallback_lock:
            existing = await self._fallback.get(key)
            if existing is not None:
                return False
            await self._fallback.set(key, value, ttl_seconds)
            return True

    async def set_if_absent(self, key: str, value: str, ttl_seconds: int) -> bool:
        """Atomically store value with EX TTL only when key does not exist (Redis SET NX EX)."""
        if ttl_seconds <= 0:
            return False

        lease = self._breaker.acquire_lease()
        if not lease.allowed:
            if self._fallback is not None:
                return await self._fallback_set_if_absent(key, value, ttl_seconds)
            raise self._circuit_open_error("set_if_absent")

        timeout_seconds = self._effective_timeout()
        if timeout_seconds is None:
            if lease.is_probe:
                self._breaker.release_probe(lease)
            if self._fallback is not None:
                return await self._fallback_set_if_absent(key, value, ttl_seconds)
            raise CacheStoreError(
                f"Redis set_if_absent skipped ({self._target_label()}): request deadline exhausted"
            )

        redis_key = self._redis_key(key)
        try:
            created = await asyncio.wait_for(
                _resolve_awaitable(self._client.set(redis_key, value, ex=ttl_seconds, nx=True)),
                timeout=timeout_seconds,
            )
        except asyncio.CancelledError:
            if lease.is_probe:
                self._breaker.release_probe(lease)
            raise
        except (RedisError, OSError, TimeoutError) as exc:
            self._breaker.record_failure(lease)
            if self._fallback is not None:
                logger.warning(
                    "Redis cache set_if_absent unavailable (%s); using memory fallback: %s",
                    self._target_label(),
                    sanitize_redis_text(str(exc), self._secret_password) or type(exc).__name__,
                )
                return await self._fallback_set_if_absent(key, value, ttl_seconds)
            raise self._wrap_error("set_if_absent", exc) from exc

        self._breaker.record_success(lease)
        return bool(created)

    async def delete(self, key: str) -> None:
        """Delete key from Redis idempotently with circuit breaker and runtime fallback."""
        lease = self._breaker.acquire_lease()
        if not lease.allowed:
            if self._fallback is not None:
                await self._fallback.delete(key)
                return
            raise self._circuit_open_error("delete")

        timeout_seconds = self._effective_timeout()
        if timeout_seconds is None:
            if lease.is_probe:
                self._breaker.release_probe(lease)
            if self._fallback is not None:
                await self._fallback.delete(key)
                return
            raise CacheStoreError(
                f"Redis delete skipped ({self._target_label()}): request deadline exhausted"
            )

        redis_key = self._redis_key(key)
        try:
            await asyncio.wait_for(
                _resolve_awaitable(self._client.delete(redis_key)),
                timeout=timeout_seconds,
            )
        except asyncio.CancelledError:
            if lease.is_probe:
                self._breaker.release_probe(lease)
            raise
        except (RedisError, OSError, TimeoutError) as exc:
            self._breaker.record_failure(lease)
            if self._fallback is not None:
                await self._fallback.delete(key)
                return
            raise self._wrap_error("delete", exc) from exc

        self._breaker.record_success(lease)

    async def aclose(self) -> None:
        """Close underlying Redis client connections when owned by this store."""
        if self._owns_client:
            await _resolve_awaitable(self._client.aclose())
