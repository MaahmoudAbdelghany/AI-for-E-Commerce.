"""Redis UTC-daily quota store (fail-open) and global daily spend ledger (fail-closed)."""

from __future__ import annotations

import asyncio
import inspect
import logging
import math
import time
from collections.abc import Callable
from decimal import Decimal
from typing import Any, Literal

import redis.asyncio as aioredis
import structlog
from pydantic import SecretStr
from redis.asyncio import Redis
from redis.exceptions import RedisError

from commerce_ai.adapters.cache.redis_store import (
    DEFAULT_REDIS_COOLDOWN_SECONDS,
    DEFAULT_REDIS_MAX_CONNECTIONS,
    DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS,
    extract_secret_password,
    sanitize_redis_text,
)
from commerce_ai.adapters.quota.memory import (
    InMemoryDailyQuotaStore,
    microdollars_to_usd,
    usd_to_microdollars,
    utc_day_and_seconds_to_midnight,
)
from commerce_ai.config.settings import redact_url_password, scrub_sensitive_text
from commerce_ai.domain.models import QuotaCheckResult, SpendCheckResult
from commerce_ai.domain.resilience import CircuitBreaker, get_current_deadline_budget
from commerce_ai.domain.telemetry import (
    SecretInput,
    hash_client_ip,
    hash_quota_session_id,
    tag_hmac_digest,
    unwrap_hmac_tag,
)

logger = logging.getLogger(__name__)
_SPEND_LOGGER = structlog.get_logger("commerce_ai.adapters.quota")


async def _resolve_awaitable(value: Any) -> Any:
    """Await Redis client method outputs whether typed as Awaitable or direct value."""
    if inspect.isawaitable(value):
        return await value
    return value


def _bounded_redis_timeout(operation_cap: float) -> float | None:
    """Return min(operation_cap, DeadlineBudget.remaining()) or None when expired."""
    budget = get_current_deadline_budget()
    if budget is None:
        return operation_cap
    remaining = budget.remaining()
    if remaining <= 0.0:
        return None
    return min(operation_cap, remaining)


class RedisDailyQuotaStore:
    """Redis INCR + UTC-midnight TTL quota counter with CircuitBreaker & DeadlineBudget cap."""

    def __init__(
        self,
        client: Redis | None = None,
        *,
        redis_url: str | None = None,
        key_prefix: str = "commerce_ai:quota",
        cooldown_seconds: float = DEFAULT_REDIS_COOLDOWN_SECONDS,
        operation_timeout_seconds: float = DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS,
        max_connections: int = DEFAULT_REDIS_MAX_CONNECTIONS,
        max_fallback_entries: int = 10_000,
        initial_circuit_open: bool = False,
        clock: Callable[[], float] | None = None,
        fallback_store: InMemoryDailyQuotaStore | None = None,
        hmac_key: SecretInput | bytes = None,
    ) -> None:
        cleaned_prefix = key_prefix.strip().rstrip(":")
        if not cleaned_prefix:
            raise ValueError("key_prefix must not be empty")
        if cooldown_seconds <= 0.0 or math.isnan(cooldown_seconds) or math.isinf(cooldown_seconds):
            raise ValueError("cooldown_seconds must be positive")
        if (
            operation_timeout_seconds <= 0.0
            or math.isnan(operation_timeout_seconds)
            or math.isinf(operation_timeout_seconds)
        ):
            raise ValueError("operation_timeout_seconds must be positive")
        if max_connections <= 0:
            raise ValueError("max_connections must be positive")

        self._key_prefix = cleaned_prefix
        self._cooldown_seconds = float(cooldown_seconds)
        self._operation_timeout_seconds = float(operation_timeout_seconds)

        self._wall_clock: Callable[[], float] = clock if clock is not None else time.time
        self._monotonic_clock: Callable[[], float] = clock if clock is not None else time.monotonic

        self._hmac_key = hmac_key
        self._fallback = (
            fallback_store
            if fallback_store is not None
            else InMemoryDailyQuotaStore(
                max_entries=max_fallback_entries,
                clock=self._wall_clock,
                hmac_key=hmac_key,
            )
        )
        self._breaker = CircuitBreaker(
            "redis_quota",
            consecutive_failures=1,
            error_rate_threshold=0.5,
            window_seconds=30.0,
            open_seconds=self._cooldown_seconds,
            min_samples=1,
            clock=self._monotonic_clock,
        )
        if initial_circuit_open:
            self.open_circuit()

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
                max_connections=max_connections,
                socket_connect_timeout=socket_timeout,
                socket_timeout=socket_timeout,
            )
        except (RedisError, ValueError, OSError) as exc:
            sanitized = sanitize_redis_text(str(exc), self._secret_password) or type(exc).__name__
            raise ValueError(
                f"Failed to initialize Redis daily quota store for {self._redacted_url}: "
                f"{sanitized}"
            ) from None
        self._owns_client = True

    @property
    def key_prefix(self) -> str:
        """Return Redis key namespace prefix."""
        return self._key_prefix

    @property
    def operation_timeout_seconds(self) -> float:
        """Return per-operation Redis timeout ceiling in seconds."""
        return self._operation_timeout_seconds

    @property
    def is_circuit_open(self) -> bool:
        """Return True while the Redis circuit-breaker cooldown is active."""
        return self._breaker.snapshot() == "open"

    @property
    def is_degraded(self) -> bool:
        """Return True while failing open to the local in-memory quota counter."""
        return self._breaker.snapshot() != "closed"

    def open_circuit(self) -> None:
        """Open the circuit breaker for one full cooldown interval."""
        for _ in range(5):
            if self._breaker.snapshot() == "open":
                return
            self._breaker.record_failure()

    def _hash_identifier(
        self,
        scope: Literal["session", "ip"],
        identifier: str,
        *,
        day_key: str,
    ) -> str:
        prehashed = unwrap_hmac_tag(identifier)
        if prehashed is not None:
            return prehashed
        if scope == "ip":
            return hash_client_ip(identifier, self._hmac_key, namespace="quota_ip", day_key=day_key)
        return hash_quota_session_id(identifier, self._hmac_key)

    def _redis_key(self, scope: str, day_key: str, hashed_identifier: str) -> str:
        return f"{self._key_prefix}:{scope}:{day_key}:{hashed_identifier}"

    def _format_error(self, exc: Exception) -> str:
        sanitized = sanitize_redis_text(str(exc), self._secret_password)
        return sanitized if sanitized else type(exc).__name__

    async def ping(self) -> bool:
        """Check Redis reachability with credential-scrubbed error wrapping."""
        try:
            return bool(
                await asyncio.wait_for(
                    _resolve_awaitable(self._client.ping()),
                    timeout=self._operation_timeout_seconds,
                )
            )
        except (RedisError, OSError, TimeoutError) as exc:
            target = self._redacted_url or "injected Redis client"
            safe_reason = self._format_error(exc)
            raise RuntimeError(
                f"Redis daily quota store ping failed ({target}): {safe_reason}"
            ) from None

    async def _increment_redis(
        self,
        scope: Literal["session", "ip"],
        identifier: str,
        *,
        limit: int,
    ) -> QuotaCheckResult:
        day_key, retry_after = utc_day_and_seconds_to_midnight(self._wall_clock())
        hashed_id = self._hash_identifier(scope, identifier, day_key=day_key)
        redis_key = self._redis_key(scope, day_key, hashed_id)

        async with self._client.pipeline(transaction=False) as pipe:
            pipe.incr(redis_key)
            pipe.ttl(redis_key)
            results = await _resolve_awaitable(pipe.execute())

        count = int(results[0])
        ttl = int(results[1])
        if count == 1 or ttl < 0:
            await _resolve_awaitable(self._client.expire(redis_key, retry_after))

        allowed = count <= limit
        return QuotaCheckResult(
            allowed=allowed,
            current_count=count,
            limit=limit,
            retry_after_seconds=retry_after,
            degraded=False,
        )

    async def _fallback_result(
        self,
        scope: Literal["session", "ip"],
        identifier: str,
        *,
        limit: int,
    ) -> QuotaCheckResult:
        day_key, _ = utc_day_and_seconds_to_midnight(self._wall_clock())
        hashed_id = self._hash_identifier(scope, identifier, day_key=day_key)
        result = await self._fallback.check_and_increment(
            scope,
            tag_hmac_digest(hashed_id),
            limit=limit,
        )
        return result.model_copy(update={"degraded": True})

    async def check_and_increment(
        self,
        scope: Literal["session", "ip"],
        identifier: str,
        *,
        limit: int,
    ) -> QuotaCheckResult:
        """Increment Redis UTC-daily quota or fail open to InMemoryDailyQuotaStore."""
        if limit <= 0:
            return QuotaCheckResult(
                allowed=True,
                current_count=0,
                limit=0,
                retry_after_seconds=0,
                degraded=False,
            )

        lease = self._breaker.acquire_lease()
        if not lease.allowed:
            return await self._fallback_result(scope, identifier, limit=limit)

        timeout_seconds = _bounded_redis_timeout(self._operation_timeout_seconds)
        if timeout_seconds is None:
            if lease.is_probe:
                self._breaker.release_probe(lease)
            return await self._fallback_result(scope, identifier, limit=limit)

        try:
            result = await asyncio.wait_for(
                self._increment_redis(scope, identifier, limit=limit),
                timeout=timeout_seconds,
            )
        except asyncio.CancelledError:
            if lease.is_probe:
                self._breaker.release_probe(lease)
            raise
        except (RedisError, OSError, TimeoutError) as exc:
            self._breaker.record_failure(lease)
            target = self._redacted_url or "injected Redis client"
            safe_reason = self._format_error(exc)
            logger.warning(
                "Redis daily quota store unavailable (%s); opening %.1fs circuit breaker and "
                "failing open to in-memory counter: %s",
                target,
                self._cooldown_seconds,
                safe_reason,
            )
            return await self._fallback_result(scope, identifier, limit=limit)

        self._breaker.record_success(lease)
        if lease.is_probe:
            target = self._redacted_url or "injected Redis client"
            logger.info("Redis daily quota store recovered (%s); closing circuit breaker", target)
        return result

    async def aclose(self) -> None:
        """Close underlying Redis client connections when owned by this store."""
        if self._owns_client:
            await _resolve_awaitable(self._client.aclose())


class RedisSpendLedger:
    """Redis micro-dollar UTC-daily spend ledger with CircuitBreaker & DeadlineBudget cap."""

    def __init__(
        self,
        client: Redis | None = None,
        *,
        redis_url: str | None = None,
        key_prefix: str = "commerce_ai:spend",
        cooldown_seconds: float = DEFAULT_REDIS_COOLDOWN_SECONDS,
        operation_timeout_seconds: float = DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS,
        max_connections: int = DEFAULT_REDIS_MAX_CONNECTIONS,
        initial_circuit_open: bool = False,
        clock: Callable[[], float] | None = None,
    ) -> None:
        cleaned_prefix = key_prefix.strip().rstrip(":")
        if not cleaned_prefix:
            raise ValueError("key_prefix must not be empty")
        if cooldown_seconds <= 0.0 or math.isnan(cooldown_seconds) or math.isinf(cooldown_seconds):
            raise ValueError("cooldown_seconds must be positive")
        if (
            operation_timeout_seconds <= 0.0
            or math.isnan(operation_timeout_seconds)
            or math.isinf(operation_timeout_seconds)
        ):
            raise ValueError("operation_timeout_seconds must be positive")
        if max_connections <= 0:
            raise ValueError("max_connections must be positive")

        self._key_prefix = cleaned_prefix
        self._cooldown_seconds = float(cooldown_seconds)
        self._operation_timeout_seconds = float(operation_timeout_seconds)
        self._wall_clock: Callable[[], float] = clock if clock is not None else time.time
        self._monotonic_clock: Callable[[], float] = clock if clock is not None else time.monotonic
        self._pending_unrecorded_micro_by_day: dict[str, int] = {}
        self._pending_lock = asyncio.Lock()
        self._breaker = CircuitBreaker(
            "redis_spend",
            consecutive_failures=1,
            error_rate_threshold=0.5,
            window_seconds=30.0,
            open_seconds=self._cooldown_seconds,
            min_samples=1,
            clock=self._monotonic_clock,
        )
        if initial_circuit_open:
            self.open_circuit()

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
                max_connections=max_connections,
                socket_connect_timeout=socket_timeout,
                socket_timeout=socket_timeout,
            )
        except (RedisError, ValueError, OSError) as exc:
            sanitized = sanitize_redis_text(str(exc), self._secret_password) or type(exc).__name__
            raise ValueError(
                f"Failed to initialize Redis spend ledger for {self._redacted_url}: {sanitized}"
            ) from None
        self._owns_client = True

    @property
    def key_prefix(self) -> str:
        """Return Redis key namespace prefix."""
        return self._key_prefix

    @property
    def operation_timeout_seconds(self) -> float:
        """Return per-operation Redis timeout ceiling in seconds."""
        return self._operation_timeout_seconds

    @property
    def is_circuit_open(self) -> bool:
        """Return True while the spend ledger circuit breaker is open."""
        return self._breaker.snapshot() == "open"

    @property
    def is_degraded(self) -> bool:
        """Return True when circuit is non-closed or unrecorded spend is latched."""
        return self._breaker.snapshot() != "closed" or bool(self._pending_unrecorded_micro_by_day)

    @property
    def is_fail_closed(self) -> bool:
        """Return True whenever spend checks are actively failing closed."""
        return self.is_degraded

    def open_circuit(self) -> None:
        """Open the spend ledger circuit breaker immediately for one cooldown window."""
        for _ in range(5):
            if self._breaker.snapshot() == "open":
                return
            self._breaker.record_failure()

    def _utc_day_key(self) -> str:
        day_key, _ = utc_day_and_seconds_to_midnight(self._wall_clock())
        return day_key

    def _prune_stale_pending_locked(self, active_day: str) -> None:
        stale_days = [day for day in self._pending_unrecorded_micro_by_day if day != active_day]
        for day in stale_days:
            del self._pending_unrecorded_micro_by_day[day]

    def _redis_key(self, day_key: str) -> str:
        return f"{self._key_prefix}:{day_key}"

    def _format_error(self, exc: Exception) -> str:
        sanitized = sanitize_redis_text(str(exc), self._secret_password)
        sanitized = scrub_sensitive_text(sanitized)
        return sanitized if sanitized else type(exc).__name__

    async def _incr_redis_micro(
        self,
        redis_key: str,
        delta_micro: int,
        seconds_to_midnight: int,
        *,
        timeout_seconds: float,
    ) -> int:
        async def _incr_and_expire() -> int:
            async with self._client.pipeline(transaction=False) as pipe:
                pipe.incrby(redis_key, delta_micro)
                pipe.ttl(redis_key)
                results = await _resolve_awaitable(pipe.execute())
            new_micro = int(results[0])
            ttl = int(results[1])
            if new_micro == delta_micro or ttl < 0:
                await _resolve_awaitable(self._client.expire(redis_key, seconds_to_midnight))
            return new_micro

        return await asyncio.wait_for(
            _incr_and_expire(),
            timeout=timeout_seconds,
        )

    async def ping(self) -> bool:
        """Check Redis reachability with credential-scrubbed error wrapping."""
        try:
            return bool(
                await asyncio.wait_for(
                    _resolve_awaitable(self._client.ping()),
                    timeout=self._operation_timeout_seconds,
                )
            )
        except (RedisError, OSError, TimeoutError) as exc:
            target = self._redacted_url or "injected Redis client"
            safe_reason = self._format_error(exc)
            raise RuntimeError(
                f"Redis spend ledger ping failed ({target}): {safe_reason}"
            ) from None

    async def check_spend_cap(self, *, cap_usd: Decimal) -> SpendCheckResult:
        """Read today's UTC spend total; fast-fail closed while breaker open or on outage."""
        day_key, seconds_to_midnight = utc_day_and_seconds_to_midnight(self._wall_clock())
        redis_key = self._redis_key(day_key)

        lease = self._breaker.acquire_lease()
        if not lease.allowed:
            async with self._pending_lock:
                self._prune_stale_pending_locked(day_key)
                pending_micro = self._pending_unrecorded_micro_by_day.get(day_key, 0)
            reason = "spend_record_failed" if pending_micro > 0 else "spend_ledger_unavailable"
            return SpendCheckResult(
                spend_cap_active=True,
                cap_exceeded=False,
                reason=reason,
                current_spend_usd=microdollars_to_usd(pending_micro),
                cap_usd=cap_usd,
                degraded=True,
            )

        timeout_seconds = _bounded_redis_timeout(self._operation_timeout_seconds)
        if timeout_seconds is None:
            if lease.is_probe:
                self._breaker.release_probe(lease)
            async with self._pending_lock:
                self._prune_stale_pending_locked(day_key)
                pending_micro = self._pending_unrecorded_micro_by_day.get(day_key, 0)
            return SpendCheckResult(
                spend_cap_active=True,
                cap_exceeded=False,
                reason="spend_ledger_unavailable",
                current_spend_usd=microdollars_to_usd(pending_micro),
                cap_usd=cap_usd,
                degraded=True,
            )

        flushed_micro: int | None = None
        async with self._pending_lock:
            self._prune_stale_pending_locked(day_key)
            pending_micro = self._pending_unrecorded_micro_by_day.get(day_key, 0)
            if pending_micro > 0:
                try:
                    flushed_micro = await self._incr_redis_micro(
                        redis_key,
                        pending_micro,
                        seconds_to_midnight,
                        timeout_seconds=timeout_seconds,
                    )
                except asyncio.CancelledError:
                    if lease.is_probe:
                        self._breaker.release_probe(lease)
                    raise
                except (RedisError, OSError, TimeoutError, ValueError, TypeError) as exc:
                    self._breaker.record_failure(lease)
                    target = self._redacted_url or "injected Redis client"
                    safe_reason = self._format_error(exc)
                    _SPEND_LOGGER.error(
                        "spend_record_failed",
                        stage="check_spend_cap_flush",
                        target=target,
                        reason=safe_reason,
                        pending_unrecorded_usd=float(microdollars_to_usd(pending_micro)),
                        utc_day=day_key,
                        detail=(
                            "Spend ledger failed flushing buffered USD spend; "
                            "staying fail-closed in spend_cap degraded mode"
                        ),
                    )
                    return SpendCheckResult(
                        spend_cap_active=True,
                        cap_exceeded=False,
                        reason="spend_record_failed",
                        current_spend_usd=microdollars_to_usd(pending_micro),
                        cap_usd=cap_usd,
                        degraded=True,
                    )
                self._pending_unrecorded_micro_by_day.pop(day_key, None)

        if flushed_micro is not None:
            current_micro = max(0, flushed_micro)
            self._breaker.record_success(lease)
        else:
            try:
                raw: Any = await asyncio.wait_for(
                    _resolve_awaitable(self._client.get(redis_key)),
                    timeout=timeout_seconds,
                )
                current_micro = max(0, int(raw)) if raw is not None else 0
            except asyncio.CancelledError:
                if lease.is_probe:
                    self._breaker.release_probe(lease)
                raise
            except (RedisError, OSError, TimeoutError, ValueError, TypeError) as exc:
                self._breaker.record_failure(lease)
                target = self._redacted_url or "injected Redis client"
                safe_reason = self._format_error(exc)
                _SPEND_LOGGER.error(
                    "spend_ledger_unavailable",
                    stage="check_spend_cap",
                    target=target,
                    reason=safe_reason,
                    utc_day=day_key,
                    detail="Spend ledger unavailable; failing closed into spend_cap degraded mode",
                )
                return SpendCheckResult(
                    spend_cap_active=True,
                    cap_exceeded=False,
                    reason="spend_ledger_unavailable",
                    current_spend_usd=Decimal("0"),
                    cap_usd=cap_usd,
                    degraded=True,
                )
            self._breaker.record_success(lease)

        current_usd = microdollars_to_usd(current_micro)
        cap_exceeded = current_usd >= cap_usd
        return SpendCheckResult(
            spend_cap_active=cap_exceeded,
            cap_exceeded=cap_exceeded,
            reason="spend_cap_exceeded" if cap_exceeded else None,
            current_spend_usd=current_usd,
            cap_usd=cap_usd,
            degraded=False,
        )

    async def record_spend(self, amount_usd: Decimal) -> Decimal:
        """Atomically increment today's UTC micro-dollar total, latching fail-closed on error."""
        delta_micro = usd_to_microdollars(amount_usd)
        if delta_micro <= 0:
            return Decimal("0")

        day_key, seconds_to_midnight = utc_day_and_seconds_to_midnight(self._wall_clock())
        redis_key = self._redis_key(day_key)

        lease = self._breaker.acquire_lease()
        if not lease.allowed:
            async with self._pending_lock:
                self._prune_stale_pending_locked(day_key)
                pending_micro = self._pending_unrecorded_micro_by_day.get(day_key, 0)
                total_buffered = pending_micro + delta_micro
                self._pending_unrecorded_micro_by_day[day_key] = total_buffered
            _SPEND_LOGGER.error(
                "spend_record_failed",
                stage="record_spend_circuit_open",
                target=self._redacted_url or "injected Redis client",
                reason="circuit_open",
                unrecorded_usd=float(microdollars_to_usd(delta_micro)),
                pending_unrecorded_usd=float(microdollars_to_usd(total_buffered)),
                utc_day=day_key,
                detail="Spend ledger circuit open; buffered USD spend fail-closed",
            )
            return Decimal("0")

        timeout_seconds = _bounded_redis_timeout(self._operation_timeout_seconds)
        if timeout_seconds is None:
            # Spend recording after a completed upstream call still uses a tight 0.25s cap
            # even if the HTTP request's overall DeadlineBudget just reached zero (F-104).
            timeout_seconds = self._operation_timeout_seconds

        async with self._pending_lock:
            self._prune_stale_pending_locked(day_key)
            pending_micro = self._pending_unrecorded_micro_by_day.get(day_key, 0)
            total_to_write = pending_micro + delta_micro
            try:
                updated_micro = await self._incr_redis_micro(
                    redis_key,
                    total_to_write,
                    seconds_to_midnight,
                    timeout_seconds=timeout_seconds,
                )
            except asyncio.CancelledError:
                if lease.is_probe:
                    self._breaker.release_probe(lease)
                raise
            except (RedisError, OSError, TimeoutError, ValueError, TypeError) as exc:
                self._breaker.record_failure(lease)
                self._pending_unrecorded_micro_by_day[day_key] = total_to_write
                target = self._redacted_url or "injected Redis client"
                safe_reason = self._format_error(exc)
                _SPEND_LOGGER.error(
                    "spend_record_failed",
                    stage="record_spend",
                    target=target,
                    reason=safe_reason,
                    unrecorded_usd=float(microdollars_to_usd(delta_micro)),
                    pending_unrecorded_usd=float(microdollars_to_usd(total_to_write)),
                    utc_day=day_key,
                    detail=(
                        "Spend ledger failed recording USD spend; latched fail-closed "
                        "until pending spend flushes"
                    ),
                )
                return Decimal("0")

            self._pending_unrecorded_micro_by_day.pop(day_key, None)
            self._breaker.record_success(lease)
            return microdollars_to_usd(updated_micro)

    async def aclose(self) -> None:
        """Close underlying Redis client connections when owned by this ledger."""
        if self._owns_client:
            await _resolve_awaitable(self._client.aclose())


class FailClosedSpendLedger:
    """SpendLedger used when Redis is misconfigured or unset in staging/production."""

    def __init__(self, *, reason: str) -> None:
        self._reason = scrub_sensitive_text(reason) or "spend_ledger_unavailable"

    async def check_spend_cap(self, *, cap_usd: Decimal) -> SpendCheckResult:
        """Always fail closed with spend_ledger_unavailable and emit structured ERROR alert."""
        _SPEND_LOGGER.error(
            "spend_ledger_unavailable",
            stage="fail_closed_check",
            reason=self._reason,
            detail="Spend ledger unavailable; failing closed into spend_cap mode",
        )
        return SpendCheckResult(
            spend_cap_active=True,
            cap_exceeded=False,
            reason="spend_ledger_unavailable",
            current_spend_usd=Decimal("0"),
            cap_usd=cap_usd,
            degraded=True,
        )

    async def record_spend(self, amount_usd: Decimal) -> Decimal:
        """Emit structured scrubbed error when spend cannot be recorded; never raise."""
        if amount_usd > Decimal("0"):
            _SPEND_LOGGER.error(
                "spend_record_failed",
                stage="fail_closed_record",
                reason=self._reason,
                unrecorded_usd=float(amount_usd),
                detail="Cannot record spend: spend ledger unavailable",
            )
        return Decimal("0")

    async def aclose(self) -> None:
        """No-op cleanup implementing SpendLedger."""
        return None
