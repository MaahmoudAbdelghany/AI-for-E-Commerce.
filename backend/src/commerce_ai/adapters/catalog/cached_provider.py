"""Resilient TTL caching decorator with single-flight coalescing wrapping CatalogProvider."""

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime

from pydantic import ValidationError

from commerce_ai.config.settings import scrub_sensitive_text
from commerce_ai.domain.errors import CacheStoreError, CatalogProviderError, DistributedLockError
from commerce_ai.domain.models import CatalogSearchResult, SearchIntent
from commerce_ai.domain.ports import CacheStore, CatalogProvider, DistributedLock
from commerce_ai.domain.resilience import get_current_deadline_budget

logger = logging.getLogger(__name__)


@dataclass
class _KeyLockEntry:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    waiters: int = 0


@dataclass
class _InFlightEntry:
    """Tracks one in-process single-flight fetch so billing is claimed strictly once."""

    task: asyncio.Task[CatalogSearchResult]
    leader_abandoned: bool = False
    billing_claimed: bool = False


def build_l1_catalog_cache_key(intent: SearchIntent, *, catalog_version: str = "1") -> str:
    """Build catalog-version-namespaced L1 cache key for a normalized SearchIntent."""
    return f"l1:{catalog_version}:{intent.catalog_cache_key()}"


def _consume_unretrieved_exception(task: asyncio.Task[CatalogSearchResult]) -> None:
    """Prevent unretrieved-exception warnings when all shielded waiters cancel early."""
    if not task.cancelled():
        _ = task.exception()


class CachedCatalogProvider:
    """CatalogProvider decorator reading and writing catalog_cache_key() with single-flight."""

    def __init__(
        self,
        provider: CatalogProvider,
        cache: CacheStore,
        ttl_seconds: int = 1800,
        *,
        catalog_version: str = "1",
        utc_clock: Callable[[], datetime] | None = None,
        distributed_lock: DistributedLock | None = None,
        lock_ttl_ms: int = 3000,
        lock_poll_interval_ms: int = 50,
        lock_operation_timeout_seconds: float = 0.25,
        lock_key_prefix: str = "commerce_ai:lock:catalog",
        waiter_fetch_reserve_seconds: float = 1.0,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self._provider = provider
        self._cache = cache
        self._ttl_seconds = ttl_seconds
        self._catalog_version = catalog_version
        self._utc_clock = utc_clock or (lambda: datetime.now(UTC))
        self._distributed_lock = distributed_lock
        self._lock_ttl_ms = lock_ttl_ms
        self._lock_poll_interval_ms = lock_poll_interval_ms
        self._lock_operation_timeout_seconds = lock_operation_timeout_seconds
        self._lock_key_prefix = lock_key_prefix.strip().rstrip(":")
        self._waiter_fetch_reserve_seconds = waiter_fetch_reserve_seconds
        self._clock: Callable[[], float] = clock if clock is not None else time.monotonic
        self._sleep: Callable[[float], Awaitable[None]] = (
            sleep if sleep is not None else asyncio.sleep
        )
        self._lock_outage_active: bool = False
        self._lock = asyncio.Lock()
        self._key_locks: dict[str, _KeyLockEntry] = {}
        self._in_flight: dict[str, _InFlightEntry] = {}

    def cache_key(self, intent: SearchIntent) -> str:
        """Return active L1 cache key for intent under this provider's catalog_version."""
        return build_l1_catalog_cache_key(intent, catalog_version=self._catalog_version)

    def _now_utc(self) -> datetime:
        now = self._utc_clock()
        if now.tzinfo is None or now.utcoffset() is None:
            raise CatalogProviderError(
                provider="catalog",
                retriable=False,
                reason="CachedCatalogProvider utc_clock must return a timezone-aware datetime",
            )
        return now.astimezone(UTC)

    def _ensure_fetched_at(self, result: CatalogSearchResult) -> CatalogSearchResult:
        if all(offer.fetched_at is not None for offer in result.offers):
            return result.model_copy(update={"cache_hit": False})
        now_utc = self._now_utc()
        stamped_offers = [
            offer
            if offer.fetched_at is not None
            else offer.model_copy(update={"fetched_at": now_utc})
            for offer in result.offers
        ]
        return result.model_copy(update={"offers": stamped_offers, "cache_hit": False})

    def _is_fresh(self, cached_result: CatalogSearchResult) -> bool:
        timestamps = [
            offer.fetched_at for offer in cached_result.offers if offer.fetched_at is not None
        ]
        if not timestamps:
            return True
        oldest = min(timestamps)
        age_seconds = (self._now_utc() - oldest).total_seconds()
        return age_seconds <= self._ttl_seconds

    @asynccontextmanager
    async def _use_key_lock(self, cache_key: str) -> AsyncIterator[None]:
        async with self._lock:
            entry = self._key_locks.get(cache_key)
            if entry is None:
                entry = _KeyLockEntry()
                self._key_locks[cache_key] = entry
            entry.waiters += 1
        try:
            async with entry.lock:
                yield
        finally:
            async with self._lock:
                current = self._key_locks.get(cache_key)
                if current is entry:
                    entry.waiters -= 1
                    if entry.waiters <= 0:
                        del self._key_locks[cache_key]

    async def _read_cached_result(self, cache_key: str) -> CatalogSearchResult | None:
        try:
            cached_raw = await self._cache.get(cache_key)
        except CacheStoreError as exc:
            logger.warning("Cache read error for key %s; bypassing cache: %s", cache_key, exc)
            return None

        if cached_raw is None:
            return None

        try:
            cached_result = CatalogSearchResult.model_validate_json(
                cached_raw,
                context={"allow_verified_google_shopping_from_cache": True},
            )
            if not self._is_fresh(cached_result):
                return None
            return cached_result.model_copy(update={"cache_hit": True, "billable_credits": 0})
        except (ValidationError, ValueError) as exc:
            logger.warning(
                "Corrupt cache entry for key %s; bypassing cache: %s",
                cache_key,
                exc,
            )
            return None

    def _lock_key(self, cache_key: str) -> str:
        if not self._lock_key_prefix:
            return cache_key
        return f"{self._lock_key_prefix}:{cache_key}"

    def _bounded_lock_timeout(self) -> float | None:
        budget = get_current_deadline_budget()
        grace = min(0.01, self._lock_operation_timeout_seconds * 0.1)
        outer_cap = self._lock_operation_timeout_seconds + grace
        if budget is None:
            return outer_cap
        remaining = budget.remaining()
        if remaining <= 0.0:
            return None
        return min(outer_cap, remaining)

    def _record_lock_outage(self, cache_key: str, safe_reason: str) -> None:
        if not self._lock_outage_active:
            self._lock_outage_active = True
            logger.warning(
                "Distributed catalog lock unavailable for key %s; failing open to "
                "in-process single-flight: %s",
                cache_key,
                safe_reason,
            )
        else:
            logger.debug(
                "Distributed catalog lock still unavailable for key %s; failing open: %s",
                cache_key,
                safe_reason,
            )

    async def _try_acquire_distributed_lock(
        self,
        cache_key: str,
        lock_key: str,
    ) -> tuple[bool, str | None]:
        assert self._distributed_lock is not None
        timeout_seconds = self._bounded_lock_timeout()
        if timeout_seconds is None:
            self._record_lock_outage(
                cache_key,
                "request deadline budget exhausted before lock acquire",
            )
            return False, None

        try:
            token = await asyncio.wait_for(
                self._distributed_lock.acquire(lock_key, ttl_ms=self._lock_ttl_ms),
                timeout=timeout_seconds,
            )
        except (DistributedLockError, TimeoutError) as exc:
            safe_reason = scrub_sensitive_text(str(exc)) or type(exc).__name__
            self._record_lock_outage(cache_key, safe_reason)
            return False, None

        if self._lock_outage_active:
            self._lock_outage_active = False
            logger.info("Distributed catalog lock recovered for key %s", cache_key)
        return True, token

    async def _release_distributed_lock(self, cache_key: str, lock_key: str, token: str) -> None:
        assert self._distributed_lock is not None
        timeout_seconds = self._bounded_lock_timeout()
        if timeout_seconds is None:
            logger.warning(
                "Distributed catalog lock release skipped for key %s: deadline budget exhausted",
                cache_key,
            )
            return
        try:
            await asyncio.wait_for(
                self._distributed_lock.release(lock_key, token),
                timeout=timeout_seconds,
            )
        except (DistributedLockError, TimeoutError) as exc:
            safe_reason = scrub_sensitive_text(str(exc)) or type(exc).__name__
            logger.warning(
                "Distributed catalog lock release failed for key %s; continuing safely: %s",
                cache_key,
                safe_reason,
            )

    async def _upstream_fetch_and_store(
        self,
        cache_key: str,
        intent: SearchIntent,
    ) -> CatalogSearchResult:
        result = await self._provider.search_offers(intent)
        normalized_result = self._ensure_fetched_at(result)

        async with self._use_key_lock(cache_key):
            try:
                cached_payload = normalized_result.model_copy(update={"billable_credits": 0})
                await self._cache.set(
                    cache_key,
                    cached_payload.model_dump_json(),
                    self._ttl_seconds,
                )
            except CacheStoreError as exc:
                logger.warning(
                    "Cache write error for key %s; returning fresh result: %s",
                    cache_key,
                    exc,
                )
            current_task = asyncio.current_task()
            in_flight_entry = self._in_flight.get(cache_key)
            if in_flight_entry is not None and in_flight_entry.task is current_task:
                self._in_flight.pop(cache_key, None)

        return normalized_result

    async def _wait_for_holder_or_fetch(
        self,
        cache_key: str,
        intent: SearchIntent,
    ) -> CatalogSearchResult:
        lock_ttl_seconds = self._lock_ttl_ms / 1000.0
        poll_interval_seconds = self._lock_poll_interval_ms / 1000.0
        budget = get_current_deadline_budget()
        if budget is not None:
            wait_window = min(
                lock_ttl_seconds,
                budget.remaining() - self._waiter_fetch_reserve_seconds,
            )
        else:
            wait_window = lock_ttl_seconds

        if wait_window > 0.0:
            poll_deadline = self._clock() + wait_window
            while True:
                remaining_wait = poll_deadline - self._clock()
                if budget is not None:
                    remaining_wait = min(
                        remaining_wait,
                        budget.remaining() - self._waiter_fetch_reserve_seconds,
                    )
                if remaining_wait <= 1e-6:
                    break
                sleep_duration = min(poll_interval_seconds, remaining_wait)
                if sleep_duration > 0.0:
                    await self._sleep(sleep_duration)
                polled = await self._read_cached_result(cache_key)
                if polled is not None:
                    return polled
                if self._clock() + 1e-6 >= poll_deadline:
                    break

        return await self._upstream_fetch_and_store(cache_key, intent)

    async def _fetch_and_cache(
        self,
        cache_key: str,
        intent: SearchIntent,
    ) -> CatalogSearchResult:
        try:
            if self._distributed_lock is None:
                return await self._upstream_fetch_and_store(cache_key, intent)

            lock_key = self._lock_key(cache_key)
            lock_usable, owner_token = await self._try_acquire_distributed_lock(
                cache_key,
                lock_key,
            )
            if not lock_usable:
                return await self._upstream_fetch_and_store(cache_key, intent)

            if owner_token is not None:
                try:
                    rechecked = await self._read_cached_result(cache_key)
                    if rechecked is not None:
                        return rechecked
                    return await self._upstream_fetch_and_store(cache_key, intent)
                finally:
                    await self._release_distributed_lock(cache_key, lock_key, owner_token)

            return await self._wait_for_holder_or_fetch(cache_key, intent)
        finally:
            current_task = asyncio.current_task()
            in_flight_entry = self._in_flight.get(cache_key)
            if in_flight_entry is not None and in_flight_entry.task is current_task:
                async with self._use_key_lock(cache_key):
                    in_flight_entry = self._in_flight.get(cache_key)
                    if in_flight_entry is not None and in_flight_entry.task is current_task:
                        self._in_flight.pop(cache_key, None)

    async def get_cached_offers(self, intent: SearchIntent) -> CatalogSearchResult | None:
        """Read cached offers for intent without calling the upstream CatalogProvider."""
        cache_key = self.cache_key(intent)
        async with self._use_key_lock(cache_key):
            cached_result = await self._read_cached_result(cache_key)
            if cached_result is None:
                return None
            return cached_result.model_copy(update={"offers": list(cached_result.offers)})

    async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
        """Serve cached CatalogSearchResult on hit or coalesce concurrent cold misses."""
        cache_key = self.cache_key(intent)

        async with self._use_key_lock(cache_key):
            cached_result = await self._read_cached_result(cache_key)
            if cached_result is not None:
                return cached_result

            budget = get_current_deadline_budget()
            if budget is not None and budget.remaining() <= 0.0:
                raise CatalogProviderError(
                    provider="catalog",
                    retriable=True,
                    reason="Catalog request skipped: request deadline budget exhausted",
                )

            entry = self._in_flight.get(cache_key)
            is_leader = entry is None
            if entry is None:
                task = asyncio.create_task(self._fetch_and_cache(cache_key, intent))
                task.add_done_callback(_consume_unretrieved_exception)
                entry = _InFlightEntry(task=task)
                self._in_flight[cache_key] = entry

        budget = get_current_deadline_budget()
        if budget is not None and budget.remaining() <= 0.0:
            if is_leader:
                entry.leader_abandoned = True
            raise CatalogProviderError(
                provider="catalog",
                retriable=True,
                reason="Catalog single-flight wait skipped: request deadline budget exhausted",
                billable_credits=0,
            )

        try:
            if budget is not None:
                result = await asyncio.wait_for(
                    asyncio.shield(entry.task),
                    timeout=budget.remaining(),
                )
            else:
                result = await asyncio.shield(entry.task)
        except TimeoutError as exc:
            if is_leader:
                entry.leader_abandoned = True
            raise CatalogProviderError(
                provider="catalog",
                retriable=True,
                reason="Catalog single-flight wait exceeded request deadline budget",
                billable_credits=0,
            ) from exc
        except CatalogProviderError as exc:
            can_claim = (is_leader or entry.leader_abandoned) and not entry.billing_claimed
            if can_claim:
                entry.billing_claimed = True
                raise
            if exc.billable_credits > 0:
                raise CatalogProviderError(
                    provider=exc.provider,
                    retriable=exc.retriable,
                    reason=exc.reason,
                    billable_credits=0,
                ) from exc
            raise
        except BaseException:
            if is_leader:
                entry.leader_abandoned = True
            raise

        if result.cache_hit:
            return result.model_copy(
                update={
                    "offers": list(result.offers),
                    "cache_hit": True,
                    "billable_credits": 0,
                }
            )

        can_claim = (is_leader or entry.leader_abandoned) and not entry.billing_claimed
        if can_claim:
            entry.billing_claimed = True
            return result.model_copy(update={"offers": list(result.offers)})

        return result.model_copy(
            update={
                "offers": list(result.offers),
                "cache_hit": True,
                "billable_credits": 0,
            }
        )
