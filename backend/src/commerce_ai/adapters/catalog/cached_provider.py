"""Resilient TTL caching decorator with single-flight coalescing wrapping CatalogProvider."""

import asyncio
import contextvars
import json
import logging
import math
import random
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime

from pydantic import ValidationError

from commerce_ai.adapters.catalog.seed_provider import SeedCatalogProvider
from commerce_ai.config.settings import scrub_sensitive_text
from commerce_ai.domain.errors import CacheStoreError, CatalogProviderError, DistributedLockError
from commerce_ai.domain.models import CatalogSearchResult, CatalogSourceMode, SearchIntent
from commerce_ai.domain.ports import CacheStore, CatalogProvider, DistributedLock
from commerce_ai.domain.resilience import (
    DeadlineBudget,
    bind_deadline_budget,
    get_current_deadline_budget,
    reset_deadline_budget,
)

logger = logging.getLogger(__name__)

_CATALOG_ATTEMPT_OBSERVER: contextvars.ContextVar[Callable[[int], None] | None] = (
    contextvars.ContextVar("commerce_ai_catalog_attempt_observer", default=None)
)


def record_upstream_attempt_dispatched(attempts: int = 1) -> None:
    """Notify an active CachedCatalogProvider single-flight fetch of a dispatched attempt."""
    observer = _CATALOG_ATTEMPT_OBSERVER.get()
    if observer is not None:
        observer(max(1, int(attempts)))


@dataclass
class _KeyLockEntry:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    waiters: int = 0


@dataclass
class _InFlightEntry:
    """Tracks one in-process single-flight fetch so billing is claimed strictly once."""

    task: asyncio.Task[CatalogSearchResult]
    active_waiters: int = 0
    upstream_dispatched: bool = False
    upstream_attempts_dispatched: int = 0
    leader_abandoned: bool = False
    billing_claimed: bool = False


def build_l1_catalog_cache_key(
    intent: SearchIntent,
    *,
    catalog_version: str = "1",
    source_mode: CatalogSourceMode | str = CatalogSourceMode.LIVE,
) -> str:
    """Build source-mode and catalog-version-namespaced L1 cache key for a SearchIntent."""
    mode_label = (
        source_mode.value
        if isinstance(source_mode, CatalogSourceMode)
        else str(source_mode).strip().lower()
    )
    if mode_label not in ("seed", "live"):
        raise ValueError(f"Unsupported catalog source_mode for L1 cache key: {source_mode!r}")
    return f"l1:{mode_label}:{catalog_version}:{intent.catalog_cache_key()}"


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
        source_mode: CatalogSourceMode | None = None,
        utc_clock: Callable[[], datetime] | None = None,
        distributed_lock: DistributedLock | None = None,
        lock_ttl_ms: int = 3000,
        lock_poll_interval_ms: int = 50,
        lock_reacquire_interval_ms: int = 150,
        lock_operation_timeout_seconds: float = 0.25,
        lock_key_prefix: str = "commerce_ai:lock:catalog",
        waiter_fetch_reserve_seconds: float = 1.0,
        fetch_budget_seconds: float = 3.0,
        upstream_fetch_timeout_seconds: float | None = None,
        poll_jitter_ratio: float = 0.2,
        empty_result_ttl_seconds: int = 60,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        if not math.isfinite(fetch_budget_seconds) or fetch_budget_seconds <= 0.0:
            raise ValueError("fetch_budget_seconds must be finite and positive")
        if upstream_fetch_timeout_seconds is not None and (
            not math.isfinite(upstream_fetch_timeout_seconds)
            or upstream_fetch_timeout_seconds <= 0.0
        ):
            raise ValueError("upstream_fetch_timeout_seconds must be finite and positive")
        if lock_reacquire_interval_ms <= 0:
            raise ValueError("lock_reacquire_interval_ms must be positive")
        if not math.isfinite(poll_jitter_ratio) or not (0.0 <= poll_jitter_ratio < 1.0):
            raise ValueError("poll_jitter_ratio must be in [0.0, 1.0)")
        if empty_result_ttl_seconds <= 0:
            raise ValueError("empty_result_ttl_seconds must be positive")
        self._provider = provider
        self._cache = cache
        self._ttl_seconds = ttl_seconds
        self._catalog_version = catalog_version
        if source_mode is not None:
            resolved_mode = source_mode
        elif (
            isinstance(provider, SeedCatalogProvider)
            or getattr(provider, "source_mode", None) == CatalogSourceMode.SEED
        ):
            resolved_mode = CatalogSourceMode.SEED
        else:
            resolved_mode = CatalogSourceMode.LIVE
        self._source_mode: CatalogSourceMode = resolved_mode
        seed_hash = getattr(provider, "content_hash", None)
        if (
            self._source_mode == CatalogSourceMode.SEED
            and isinstance(seed_hash, str)
            and seed_hash
            and seed_hash not in catalog_version
        ):
            self._effective_catalog_version = f"{catalog_version}-{seed_hash}"
        else:
            self._effective_catalog_version = catalog_version
        self._utc_clock = utc_clock or (lambda: datetime.now(UTC))
        self._distributed_lock = distributed_lock
        self._lock_ttl_ms = lock_ttl_ms
        self._lock_poll_interval_ms = lock_poll_interval_ms
        self._lock_reacquire_interval_ms = int(lock_reacquire_interval_ms)
        self._lock_operation_timeout_seconds = lock_operation_timeout_seconds
        self._lock_key_prefix = lock_key_prefix.strip().rstrip(":")
        self._waiter_fetch_reserve_seconds = waiter_fetch_reserve_seconds
        self._fetch_budget_seconds = float(fetch_budget_seconds)
        self._upstream_fetch_timeout_seconds = (
            float(upstream_fetch_timeout_seconds)
            if upstream_fetch_timeout_seconds is not None
            else None
        )
        self._poll_jitter_ratio = float(poll_jitter_ratio)
        self._empty_result_ttl_seconds = int(empty_result_ttl_seconds)
        self._clock: Callable[[], float] = clock if clock is not None else time.monotonic
        self._sleep: Callable[[float], Awaitable[None]] = (
            sleep if sleep is not None else asyncio.sleep
        )
        self._lock_outage_active: bool = False
        self._lock = asyncio.Lock()
        self._key_locks: dict[str, _KeyLockEntry] = {}
        self._in_flight: dict[str, _InFlightEntry] = {}
        self._cache_write_seq: int = 0

    @property
    def source_mode(self) -> CatalogSourceMode:
        """Return active L1 cache source_mode namespace ('seed' vs 'live')."""
        return self._source_mode

    @property
    def effective_catalog_version(self) -> str:
        """Return effective L1 catalog_version (including seed hash when in seed mode)."""
        return self._effective_catalog_version

    def cache_key(self, intent: SearchIntent) -> str:
        """Return active L1 cache key isolated by source_mode and effective catalog_version."""
        return build_l1_catalog_cache_key(
            intent,
            catalog_version=self._effective_catalog_version,
            source_mode=self._source_mode,
        )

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

    def _is_fresh(
        self,
        cached_result: CatalogSearchResult,
        *,
        cached_at: datetime | None = None,
    ) -> bool:
        if cached_result.offers:
            timestamps = [
                offer.fetched_at for offer in cached_result.offers if offer.fetched_at is not None
            ]
            if not timestamps:
                return True
            oldest = min(timestamps)
            age_seconds = (self._now_utc() - oldest).total_seconds()
            return age_seconds <= self._ttl_seconds

        # Empty L1 entries (offers=[]) MUST carry a timestamp and honor active/negative TTL.
        if cached_at is None:
            return False
        effective_empty_ttl = min(self._ttl_seconds, self._empty_result_ttl_seconds)
        age_seconds = (self._now_utc() - cached_at.astimezone(UTC)).total_seconds()
        return age_seconds <= effective_empty_ttl

    def _serialize_for_cache(self, result: CatalogSearchResult) -> tuple[str, int]:
        cached_payload = result.model_copy(update={"billable_credits": 0})
        if cached_payload.offers:
            return cached_payload.model_dump_json(), self._ttl_seconds
        envelope = {
            "result": cached_payload.model_dump(mode="json"),
            "cached_at": self._now_utc().isoformat(),
        }
        write_ttl = min(self._ttl_seconds, self._empty_result_ttl_seconds)
        return json.dumps(envelope, ensure_ascii=False), write_ttl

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

    async def _read_cached_result_with_status(
        self,
        cache_key: str,
    ) -> tuple[CatalogSearchResult | None, bool]:
        try:
            cached_raw = await self._cache.get(cache_key)
        except CacheStoreError as exc:
            logger.warning("Cache read error for key %s; bypassing cache: %s", cache_key, exc)
            return None, True

        if cached_raw is None:
            return None, False

        try:
            raw_obj = json.loads(cached_raw)
            cached_at: datetime | None = None
            if isinstance(raw_obj, dict) and "result" in raw_obj and "cached_at" in raw_obj:
                raw_ts = raw_obj["cached_at"]
                if not isinstance(raw_ts, str) or not raw_ts.strip():
                    raise ValueError("Invalid cached_at timestamp in L1 cache envelope")
                parsed_ts = datetime.fromisoformat(raw_ts)
                if parsed_ts.tzinfo is None or parsed_ts.utcoffset() is None:
                    raise ValueError("cached_at timestamp in L1 cache envelope must be tz-aware")
                cached_at = parsed_ts.astimezone(UTC)
                cached_result = CatalogSearchResult.model_validate(
                    raw_obj["result"],
                    context={"allow_verified_google_shopping_from_cache": True},
                )
            else:
                cached_result = CatalogSearchResult.model_validate(
                    raw_obj,
                    context={"allow_verified_google_shopping_from_cache": True},
                )
            if not self._is_fresh(cached_result, cached_at=cached_at):
                return None, False
            return (
                cached_result.model_copy(update={"cache_hit": True, "billable_credits": 0}),
                False,
            )
        except (ValidationError, ValueError, TypeError) as exc:
            logger.warning(
                "Corrupt cache entry for key %s; bypassing cache: %s",
                cache_key,
                exc,
            )
            return None, False

    async def _read_cached_result(self, cache_key: str) -> CatalogSearchResult | None:
        result, _ = await self._read_cached_result_with_status(cache_key)
        return result

    def _lock_key(self, cache_key: str) -> str:
        if not self._lock_key_prefix:
            return cache_key
        return f"{self._lock_key_prefix}:{cache_key}"

    def _independent_lock_timeout(self) -> float:
        grace = min(0.01, self._lock_operation_timeout_seconds * 0.1)
        return self._lock_operation_timeout_seconds + grace

    def _bounded_lock_timeout(self) -> float | None:
        budget = get_current_deadline_budget()
        outer_cap = self._independent_lock_timeout()
        if budget is None:
            return outer_cap
        remaining = budget.remaining()
        if remaining <= 0.0:
            return None
        return min(outer_cap, remaining)

    def _jittered_poll_interval(self, base_seconds: float) -> float:
        if self._poll_jitter_ratio <= 0.0:
            return base_seconds
        return base_seconds * random.uniform(1.0, 1.0 + self._poll_jitter_ratio)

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
        """Always attempt distributed lock release with a short independent timeout."""
        assert self._distributed_lock is not None
        timeout_seconds = self._independent_lock_timeout()
        budget_token = bind_deadline_budget(None)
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
        finally:
            reset_deadline_budget(budget_token)

    async def _upstream_fetch_and_store(
        self,
        cache_key: str,
        intent: SearchIntent,
        *,
        entry: _InFlightEntry | None = None,
    ) -> CatalogSearchResult:
        upstream_token = None
        if self._upstream_fetch_timeout_seconds is not None:
            outer_budget = get_current_deadline_budget()
            outer_rem = outer_budget.remaining() if outer_budget is not None else None
            effective_cap = (
                min(self._upstream_fetch_timeout_seconds, outer_rem)
                if outer_rem is not None and outer_rem > 0.0
                else self._upstream_fetch_timeout_seconds
            )
            upstream_token = bind_deadline_budget(DeadlineBudget(effective_cap, clock=self._clock))
        if entry is not None:
            entry.upstream_dispatched = True

        def _on_attempt_dispatched(attempts: int = 1) -> None:
            if entry is not None:
                entry.upstream_dispatched = True
                entry.upstream_attempts_dispatched += max(1, attempts)

        observer_token = (
            _CATALOG_ATTEMPT_OBSERVER.set(_on_attempt_dispatched) if entry is not None else None
        )
        try:
            result = await self._provider.search_offers(intent)
        finally:
            if observer_token is not None:
                _CATALOG_ATTEMPT_OBSERVER.reset(observer_token)
            if upstream_token is not None:
                reset_deadline_budget(upstream_token)
        normalized_result = self._ensure_fetched_at(result)
        serialized_payload, write_ttl = self._serialize_for_cache(normalized_result)

        async with self._use_key_lock(cache_key):
            try:
                await self._cache.set(
                    cache_key,
                    serialized_payload,
                    write_ttl,
                )
                self._cache_write_seq += 1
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

    async def _execute_as_lock_holder(
        self,
        cache_key: str,
        lock_key: str,
        owner_token: str,
        intent: SearchIntent,
        *,
        entry: _InFlightEntry | None = None,
    ) -> CatalogSearchResult:
        try:
            rechecked = await self._read_cached_result(cache_key)
            if rechecked is not None:
                return rechecked
            return await self._upstream_fetch_and_store(cache_key, intent, entry=entry)
        finally:
            await self._release_distributed_lock(cache_key, lock_key, owner_token)

    async def _wait_for_holder_or_fetch(
        self,
        cache_key: str,
        lock_key: str,
        intent: SearchIntent,
        *,
        entry: _InFlightEntry | None = None,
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

        cache_errored = False
        lock_unavailable = False
        reacquire_interval = min(
            self._lock_reacquire_interval_ms / 1000.0,
            max(poll_interval_seconds, lock_ttl_seconds * 0.5),
        )
        if wait_window > 0.0:
            started_wait = self._clock()
            last_reacquire_at = started_wait
            poll_deadline = started_wait + wait_window
            while True:
                remaining_wait = poll_deadline - self._clock()
                if budget is not None:
                    remaining_wait = min(
                        remaining_wait,
                        budget.remaining() - self._waiter_fetch_reserve_seconds,
                    )
                if remaining_wait <= 1e-6:
                    break
                sleep_duration = min(
                    self._jittered_poll_interval(poll_interval_seconds),
                    remaining_wait,
                )
                if sleep_duration > 0.0:
                    await self._sleep(sleep_duration)
                polled, cache_errored = await self._read_cached_result_with_status(cache_key)
                if polled is not None:
                    return polled
                if cache_errored:
                    break
                now_poll = self._clock()
                if (
                    self._distributed_lock is not None
                    and (now_poll - last_reacquire_at) >= reacquire_interval - 1e-6
                ):
                    last_reacquire_at = now_poll
                    lock_usable, owner_token = await self._try_acquire_distributed_lock(
                        cache_key,
                        lock_key,
                    )
                    if not lock_usable:
                        lock_unavailable = True
                        break
                    if owner_token is not None:
                        return await self._execute_as_lock_holder(
                            cache_key,
                            lock_key,
                            owner_token,
                            intent,
                            entry=entry,
                        )
                if now_poll + 1e-6 >= poll_deadline:
                    break

        if not cache_errored:
            polled = await self._read_cached_result(cache_key)
            if polled is not None:
                return polled

        if not lock_unavailable and self._distributed_lock is not None:
            lock_usable, owner_token = await self._try_acquire_distributed_lock(
                cache_key,
                lock_key,
            )
            if lock_usable and owner_token is not None:
                return await self._execute_as_lock_holder(
                    cache_key,
                    lock_key,
                    owner_token,
                    intent,
                    entry=entry,
                )

        return await self._upstream_fetch_and_store(cache_key, intent, entry=entry)

    async def _run_isolated_fetch(
        self,
        cache_key: str,
        intent: SearchIntent,
        *,
        entry_box: list[_InFlightEntry],
    ) -> CatalogSearchResult:
        """Execute shared single-flight fetch under an independent catalog DeadlineBudget."""
        fetch_budget = DeadlineBudget(self._fetch_budget_seconds, clock=self._clock)
        budget_token = bind_deadline_budget(fetch_budget)
        entry = entry_box[0] if entry_box else None
        try:
            return await self._fetch_and_cache(cache_key, intent, entry=entry)
        finally:
            reset_deadline_budget(budget_token)

    async def _fetch_and_cache(
        self,
        cache_key: str,
        intent: SearchIntent,
        *,
        entry: _InFlightEntry | None = None,
    ) -> CatalogSearchResult:
        try:
            if self._distributed_lock is None:
                return await self._upstream_fetch_and_store(cache_key, intent, entry=entry)

            lock_key = self._lock_key(cache_key)
            lock_usable, owner_token = await self._try_acquire_distributed_lock(
                cache_key,
                lock_key,
            )
            if not lock_usable:
                return await self._upstream_fetch_and_store(cache_key, intent, entry=entry)

            if owner_token is not None:
                return await self._execute_as_lock_holder(
                    cache_key,
                    lock_key,
                    owner_token,
                    intent,
                    entry=entry,
                )

            return await self._wait_for_holder_or_fetch(cache_key, lock_key, intent, entry=entry)
        finally:
            current_task = asyncio.current_task()
            in_flight_entry = self._in_flight.get(cache_key)
            if in_flight_entry is not None and in_flight_entry.task is current_task:
                self._in_flight.pop(cache_key, None)

    async def get_cached_offers(self, intent: SearchIntent) -> CatalogSearchResult | None:
        """Read cached offers lock-free without calling the upstream CatalogProvider."""
        cache_key = self.cache_key(intent)
        cached_result = await self._read_cached_result(cache_key)
        if cached_result is None:
            return None
        return cached_result.model_copy(update={"offers": list(cached_result.offers)})

    async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
        """Serve lock-free L1 cache hits or coalesce concurrent cold misses."""
        cache_key = self.cache_key(intent)

        # Fast-path L1 read outside per-key mutex so concurrent hot-key hits never serialize.
        write_seq_before = self._cache_write_seq
        cached_result = await self._read_cached_result(cache_key)
        if cached_result is not None:
            return cached_result.model_copy(update={"offers": list(cached_result.offers)})

        async with self._use_key_lock(cache_key):
            entry = self._in_flight.get(cache_key)
            if entry is None and self._cache_write_seq != write_seq_before:
                cached_result = await self._read_cached_result(cache_key)
                if cached_result is not None:
                    return cached_result.model_copy(update={"offers": list(cached_result.offers)})

            budget = get_current_deadline_budget()
            if budget is not None and budget.remaining() <= 0.0:
                raise CatalogProviderError(
                    provider="catalog",
                    retriable=True,
                    reason="Catalog request skipped: request deadline budget exhausted",
                )

            is_leader = entry is None
            if entry is None:
                entry_box: list[_InFlightEntry] = []
                isolated_ctx = contextvars.copy_context()
                task = asyncio.create_task(
                    self._run_isolated_fetch(cache_key, intent, entry_box=entry_box),
                    context=isolated_ctx,
                )
                task.add_done_callback(_consume_unretrieved_exception)
                entry = _InFlightEntry(task=task)
                entry_box.append(entry)
                self._in_flight[cache_key] = entry
            entry.active_waiters += 1

        def _conservative_abandoned_credits() -> int:
            if isinstance(self._provider, SeedCatalogProvider):
                return 0
            dispatched_floor = max(1, entry.upstream_attempts_dispatched)
            if entry.task.done() and not entry.task.cancelled():
                exc_obj = entry.task.exception()
                if isinstance(exc_obj, CatalogProviderError):
                    return max(dispatched_floor, exc_obj.billable_credits)
                if exc_obj is None:
                    res_obj = entry.task.result()
                    return 0 if res_obj.cache_hit else max(1, res_obj.billable_credits)
            return dispatched_floor

        def _release_waiter(*, cancel_if_orphaned: bool) -> int:
            entry.active_waiters = max(0, entry.active_waiters - 1)
            claimed_credits = 0
            if cancel_if_orphaned and entry.active_waiters == 0:
                if entry.upstream_dispatched and not entry.billing_claimed:
                    entry.billing_claimed = True
                    claimed_credits = _conservative_abandoned_credits()
                if not entry.task.done():
                    if self._in_flight.get(cache_key) is entry:
                        self._in_flight.pop(cache_key, None)
                    entry.task.cancel()
            return claimed_credits

        budget = get_current_deadline_budget()
        if budget is not None and budget.remaining() <= 0.0:
            if is_leader:
                entry.leader_abandoned = True
            abandoned_credits = _release_waiter(cancel_if_orphaned=True)
            raise CatalogProviderError(
                provider="catalog",
                retriable=True,
                reason="Catalog single-flight wait skipped: request deadline budget exhausted",
                billable_credits=abandoned_credits,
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
            abandoned_credits = _release_waiter(cancel_if_orphaned=True)
            raise CatalogProviderError(
                provider="catalog",
                retriable=True,
                reason="Catalog single-flight wait exceeded request deadline budget",
                billable_credits=abandoned_credits,
            ) from exc
        except CatalogProviderError as exc:
            _release_waiter(cancel_if_orphaned=False)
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
            _release_waiter(cancel_if_orphaned=True)
            raise

        _release_waiter(cancel_if_orphaned=False)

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
