"""In-memory UTC-daily quota store and micro-dollar spend ledger adapters."""

from __future__ import annotations

import asyncio
import math
import time
from collections import OrderedDict
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from commerce_ai.domain.models import QuotaCheckResult, SpendCheckResult
from commerce_ai.domain.telemetry import (
    SecretInput,
    hash_client_ip,
    hash_quota_session_id,
    unwrap_hmac_tag,
)

MICRODOLLARS_PER_USD = Decimal("1000000")


def utc_day_and_seconds_to_midnight(now_epoch: float | None = None) -> tuple[str, int]:
    """Return (YYYYMMDD UTC date key, positive seconds remaining until next UTC midnight)."""
    current = time.time() if now_epoch is None else now_epoch
    dt = datetime.fromtimestamp(current, tz=UTC)
    day_key = dt.strftime("%Y%m%d")
    next_midnight = (
        dt.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    ).timestamp()
    seconds_remaining = max(1, int(math.ceil(next_midnight - current)))
    return day_key, seconds_remaining


def usd_to_microdollars(amount_usd: Decimal) -> int:
    """Convert non-negative USD Decimal to integer micro-dollars cleanly."""
    if amount_usd <= Decimal("0"):
        return 0
    scaled = (amount_usd * MICRODOLLARS_PER_USD).to_integral_value(rounding=ROUND_HALF_UP)
    micro = int(scaled)
    return max(1, micro)


def microdollars_to_usd(microdollars: int) -> Decimal:
    """Convert integer micro-dollars back to exact USD Decimal."""
    if microdollars <= 0:
        return Decimal("0")
    return Decimal(microdollars) / MICRODOLLARS_PER_USD


class InMemoryDailyQuotaStore:
    """Coroutine-safe bounded-LRU in-memory UTC-daily quota counter."""

    def __init__(
        self,
        *,
        max_entries: int = 10_000,
        clock: Callable[[], float] | None = None,
        hmac_key: SecretInput | bytes = None,
    ) -> None:
        if max_entries <= 0:
            raise ValueError("max_entries must be positive")
        self._max_entries = max_entries
        self._clock: Callable[[], float] = clock if clock is not None else time.time
        self._hmac_key = hmac_key
        self._lock = asyncio.Lock()
        self._active_day: str | None = None
        self._counts: OrderedDict[tuple[str, str, str], int] = OrderedDict()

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

    def _prune_old_days_locked(self, active_day: str) -> None:
        """O(1) date-bucketed rollover: clear prior day's map only when UTC day changes (F-64)."""
        if self._active_day == active_day:
            return
        if self._active_day is not None:
            self._counts.clear()
        self._active_day = active_day

    async def check_and_increment(
        self,
        scope: Literal["session", "ip"],
        identifier: str,
        *,
        limit: int,
    ) -> QuotaCheckResult:
        """Increment daily quota when under limit; return QuotaCheckResult with Retry-After."""
        if limit <= 0:
            return QuotaCheckResult(
                allowed=True,
                current_count=0,
                limit=0,
                retry_after_seconds=0,
                degraded=False,
            )

        async with self._lock:
            now = self._clock()
            day_key, retry_after = utc_day_and_seconds_to_midnight(now)
            self._prune_old_days_locked(day_key)

            hashed_id = self._hash_identifier(scope, identifier, day_key=day_key)
            entry_key = (scope, day_key, hashed_id)
            current = self._counts.get(entry_key, 0)
            if current >= limit:
                self._counts.move_to_end(entry_key)
                return QuotaCheckResult(
                    allowed=False,
                    current_count=current,
                    limit=limit,
                    retry_after_seconds=retry_after,
                    degraded=False,
                )

            if entry_key not in self._counts and len(self._counts) >= self._max_entries:
                self._counts.popitem(last=False)

            new_count = current + 1
            self._counts[entry_key] = new_count
            self._counts.move_to_end(entry_key)
            return QuotaCheckResult(
                allowed=True,
                current_count=new_count,
                limit=limit,
                retry_after_seconds=retry_after,
                degraded=False,
            )

    async def aclose(self) -> None:
        """No-op cleanup implementing DailyQuotaStore."""
        return None


class InMemorySpendLedger:
    """Coroutine-safe in-memory UTC-daily micro-dollar spend ledger (offline/dev default)."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._clock: Callable[[], float] = clock if clock is not None else time.time
        self._lock = asyncio.Lock()
        self._active_day: str | None = None
        self._daily_microdollars: dict[str, int] = {}

    def _prune_old_days_locked(self, active_day: str) -> None:
        if self._active_day == active_day:
            return
        if self._active_day is not None:
            self._daily_microdollars.clear()
        self._active_day = active_day

    async def check_spend_cap(self, *, cap_usd: Decimal) -> SpendCheckResult:
        """Check whether today's accumulated USD spend has reached cap_usd."""
        async with self._lock:
            day_key, _ = utc_day_and_seconds_to_midnight(self._clock())
            self._prune_old_days_locked(day_key)
            current_micro = self._daily_microdollars.get(day_key, 0)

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
        """Atomically record amount_usd into today's UTC spend bucket."""
        delta_micro = usd_to_microdollars(amount_usd)
        async with self._lock:
            day_key, _ = utc_day_and_seconds_to_midnight(self._clock())
            self._prune_old_days_locked(day_key)
            current_micro = self._daily_microdollars.get(day_key, 0)
            if delta_micro > 0:
                current_micro += delta_micro
                self._daily_microdollars[day_key] = current_micro
        return microdollars_to_usd(current_micro)

    async def aclose(self) -> None:
        """No-op cleanup implementing SpendLedger."""
        return None
