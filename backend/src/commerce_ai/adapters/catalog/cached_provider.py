"""Resilient TTL caching decorator with single-flight coalescing wrapping CatalogProvider."""

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime

from pydantic import ValidationError

from commerce_ai.domain.errors import CacheStoreError, CatalogProviderError
from commerce_ai.domain.models import CatalogSearchResult, SearchIntent
from commerce_ai.domain.ports import CacheStore, CatalogProvider
from commerce_ai.domain.resilience import get_current_deadline_budget

logger = logging.getLogger(__name__)


@dataclass
class _KeyLockEntry:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    waiters: int = 0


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
    ) -> None:
        self._provider = provider
        self._cache = cache
        self._ttl_seconds = ttl_seconds
        self._catalog_version = catalog_version
        self._utc_clock = utc_clock or (lambda: datetime.now(UTC))
        self._lock = asyncio.Lock()
        self._key_locks: dict[str, _KeyLockEntry] = {}
        self._in_flight: dict[str, asyncio.Task[CatalogSearchResult]] = {}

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
            return cached_result.model_copy(update={"cache_hit": True})
        except (ValidationError, ValueError) as exc:
            logger.warning(
                "Corrupt cache entry for key %s; bypassing cache: %s",
                cache_key,
                exc,
            )
            return None

    async def _fetch_and_cache(
        self,
        cache_key: str,
        intent: SearchIntent,
    ) -> CatalogSearchResult:
        try:
            result = await self._provider.search_offers(intent)
            normalized_result = self._ensure_fetched_at(result)

            async with self._use_key_lock(cache_key):
                try:
                    await self._cache.set(
                        cache_key,
                        normalized_result.model_dump_json(),
                        self._ttl_seconds,
                    )
                except CacheStoreError as exc:
                    logger.warning(
                        "Cache write error for key %s; returning fresh result: %s",
                        cache_key,
                        exc,
                    )
                current_task = asyncio.current_task()
                if self._in_flight.get(cache_key) is current_task:
                    self._in_flight.pop(cache_key, None)

            return normalized_result
        finally:
            current_task = asyncio.current_task()
            if self._in_flight.get(cache_key) is current_task:
                async with self._use_key_lock(cache_key):
                    if self._in_flight.get(cache_key) is current_task:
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

            task = self._in_flight.get(cache_key)
            if task is None:
                task = asyncio.create_task(self._fetch_and_cache(cache_key, intent))
                task.add_done_callback(_consume_unretrieved_exception)
                self._in_flight[cache_key] = task

        budget = get_current_deadline_budget()
        if budget is not None:
            remaining = budget.remaining()
            if remaining <= 0.0:
                raise CatalogProviderError(
                    provider="catalog",
                    retriable=True,
                    reason="Catalog single-flight wait skipped: request deadline budget exhausted",
                )
            try:
                result = await asyncio.wait_for(asyncio.shield(task), timeout=remaining)
            except TimeoutError as exc:
                raise CatalogProviderError(
                    provider="catalog",
                    retriable=True,
                    reason="Catalog single-flight wait exceeded request deadline budget",
                ) from exc
        else:
            result = await asyncio.shield(task)
        return result.model_copy(update={"offers": list(result.offers)})
