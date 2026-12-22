"""Offline integration & edge-case tests for distributed single-flight & lifespan wiring."""

from __future__ import annotations

import asyncio
import io
import logging
from decimal import Decimal
from typing import Any, cast

import fakeredis.aioredis
import httpx
import pytest
from fastapi.testclient import TestClient
from httpx import ASGITransport
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from commerce_ai.adapters.cache import factory as cache_factory_module
from commerce_ai.adapters.cache.memory import InMemoryTTLCache
from commerce_ai.adapters.cache.redis_store import RedisCacheStore
from commerce_ai.adapters.catalog.cached_provider import CachedCatalogProvider
from commerce_ai.adapters.catalog.seed_provider import SeedCatalogProvider
from commerce_ai.adapters.lock import InMemoryDistributedLock, RedisDistributedLock
from commerce_ai.adapters.observability.logging import configure_logging
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.errors import CacheStoreError, DistributedLockError
from commerce_ai.domain.models import (
    CatalogSearchResult,
    CatalogSourceMode,
    CountryCode,
    SearchIntent,
)
from commerce_ai.domain.ports import CacheStore, DistributedLock
from commerce_ai.domain.pricing import calculate_search_cost
from commerce_ai.domain.resilience import (
    DeadlineBudget,
    bind_deadline_budget,
    reset_deadline_budget,
)
from commerce_ai.main import create_app


class _FakeClock:
    def __init__(self, initial: float = 100.0) -> None:
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class _SpyLock:
    """Wrapper recording exact acquire/release keys and TTLs around any DistributedLock."""

    def __init__(self, inner: DistributedLock) -> None:
        self._inner = inner
        self.acquire_calls: list[tuple[str, int]] = []
        self.release_calls: list[tuple[str, str]] = []

    async def acquire(self, key: str, *, ttl_ms: int) -> str | None:
        self.acquire_calls.append((key, ttl_ms))
        return await self._inner.acquire(key, ttl_ms=ttl_ms)

    async def release(self, key: str, token: str) -> bool:
        self.release_calls.append((key, token))
        return await self._inner.release(key, token)

    async def aclose(self) -> None:
        await self._inner.aclose()


async def test_t2_1_cross_instance_singleflight_coalesces_with_memory_and_redis_locks() -> None:
    """T2.1 — Two CachedCatalogProvider instances coalesce N cold calls into 1 upstream fetch."""
    seed = SeedCatalogProvider()
    intent = SearchIntent(query="Anker earbuds", country=CountryCode.EG, language="en")

    async def _run_scenario(lock: DistributedLock, cache: CacheStore) -> None:
        holder_entered = asyncio.Event()
        release_holder = asyncio.Event()
        upstream_calls = 0

        class _SlowLiveProvider:
            async def search_offers(self, search_intent: SearchIntent) -> CatalogSearchResult:
                nonlocal upstream_calls
                upstream_calls += 1
                holder_entered.set()
                await release_holder.wait()
                seeded = await seed.search_offers(search_intent)
                return CatalogSearchResult(
                    offers=seeded.offers,
                    source_mode=CatalogSourceMode.LIVE,
                    cache_hit=False,
                    billable_credits=1,
                )

        spy_lock = _SpyLock(lock)
        slow_provider = _SlowLiveProvider()
        provider_a = CachedCatalogProvider(
            slow_provider,
            cache,
            ttl_seconds=600,
            distributed_lock=spy_lock,
            lock_ttl_ms=3000,
            lock_poll_interval_ms=10,
            lock_key_prefix="commerce_ai:lock:catalog",
        )
        provider_b = CachedCatalogProvider(
            slow_provider,
            cache,
            ttl_seconds=600,
            distributed_lock=spy_lock,
            lock_ttl_ms=3000,
            lock_poll_interval_ms=10,
            lock_key_prefix="commerce_ai:lock:catalog",
        )

        # Start 2 callers on instance A and 2 callers on instance B concurrently.
        tasks_a = [
            asyncio.create_task(provider_a.search_offers(intent)),
            asyncio.create_task(provider_a.search_offers(intent)),
        ]
        await holder_entered.wait()
        tasks_b = [
            asyncio.create_task(provider_b.search_offers(intent)),
            asyncio.create_task(provider_b.search_offers(intent)),
        ]
        await asyncio.sleep(0.02)
        release_holder.set()
        results = await asyncio.gather(*tasks_a, *tasks_b)

        assert upstream_calls == 1
        expected_lock_key = f"commerce_ai:lock:catalog:{provider_a.cache_key(intent)}"
        assert all(key == expected_lock_key and ttl == 3000 for key, ttl in spy_lock.acquire_calls)
        assert len(spy_lock.acquire_calls) == 2  # 1 per container

        res_a1, res_a2, res_b1, res_b2 = results
        assert res_a1.cache_hit is False
        assert res_a1.billable_credits == 1
        assert res_a2.cache_hit is True
        assert res_a2.billable_credits == 0
        assert res_b1.cache_hit is True
        assert res_b1.billable_credits == 0
        assert res_b2.cache_hit is True
        assert res_b2.billable_credits == 0
        assert sum(r.billable_credits for r in results) == 1
        assert res_a1.offers == res_b1.offers == res_b2.offers

        # Coalesced in-process and cross-instance waiter results incur zero Serper spend.
        for waiter in (res_a2, res_b1, res_b2):
            waiter_cost = calculate_search_cost(
                source_mode=waiter.source_mode,
                cache_hit=waiter.cache_hit,
                serper_cost_per_call_usd=Decimal("0.0010"),
                catalog_credits=waiter.billable_credits,
            )
            assert waiter_cost.total_cost_usd == Decimal("0")

    # (a) InMemoryDistributedLock + InMemoryTTLCache
    await _run_scenario(InMemoryDistributedLock(), InMemoryTTLCache())

    # (b) RedisDistributedLock + RedisCacheStore over shared FakeRedis
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    try:
        redis_cache = RedisCacheStore(client=fake_redis)
        redis_lock = RedisDistributedLock(client=fake_redis, key_prefix="commerce_ai:lock:catalog")
        await _run_scenario(redis_lock, redis_cache)
    finally:
        await fake_redis.aclose()


async def test_t2_8_holder_double_checked_l1_hit_releases_lock_without_fetch() -> None:
    """T2.8 — Holder re-checking L1 after acquiring lock skips upstream fetch & releases lock."""
    seed = SeedCatalogProvider()
    intent = SearchIntent(query="Anker earbuds", country=CountryCode.EG, language="en")
    seeded = await seed.search_offers(intent)
    cache = InMemoryTTLCache()
    lock = InMemoryDistributedLock()

    upstream_calls = 0

    class _NeverCalledProvider:
        async def search_offers(self, search_intent: SearchIntent) -> CatalogSearchResult:
            nonlocal upstream_calls
            upstream_calls += 1
            return seeded

    class _PreFillingLock:
        """Simulates another instance populating L1 right before holder acquires the lock."""

        def __init__(self, inner: DistributedLock, target_key: str) -> None:
            self._inner = inner
            self._target_key = target_key
            self.released = False

        async def acquire(self, key: str, *, ttl_ms: int) -> str | None:
            await cache.set(self._target_key, seeded.model_dump_json(), ttl_seconds=600)
            return await self._inner.acquire(key, ttl_ms=ttl_ms)

        async def release(self, key: str, token: str) -> bool:
            self.released = True
            return await self._inner.release(key, token)

        async def aclose(self) -> None:
            await self._inner.aclose()

    probe_provider = CachedCatalogProvider(_NeverCalledProvider(), cache, ttl_seconds=600)
    l1_key = probe_provider.cache_key(intent)
    spy_lock = _PreFillingLock(lock, l1_key)
    provider = CachedCatalogProvider(
        _NeverCalledProvider(),
        cache,
        ttl_seconds=600,
        distributed_lock=spy_lock,
    )

    # First read in search_offers misses because L1 is still empty; inside _fetch_and_cache,
    # PreFillingLock writes L1 before returning token -> holder double-checks L1 -> hit!
    # Wrap cache so the very first get returns None, then subsequent gets hit.
    original_get = cache.get
    get_count = 0

    async def _first_miss_then_real_get(key: str) -> str | None:
        nonlocal get_count
        get_count += 1
        if get_count == 1:
            return None
        return await original_get(key)

    cache.get = _first_miss_then_real_get  # type: ignore[method-assign]

    result = await provider.search_offers(intent)
    assert upstream_calls == 0
    assert result.cache_hit is True
    assert len(result.offers) == len(seeded.offers)
    assert spy_lock.released is True
    assert provider._in_flight == {}


async def test_t2_2_waiter_polling_window_expiry_falls_through_within_budget() -> None:
    """T2.2 — Waiter falls through to own upstream fetch after min(lock TTL, rem - reserve)."""
    clock = _FakeClock(initial=100.0)
    sleep_durations: list[float] = []

    async def _fake_sleep(seconds: float) -> None:
        sleep_durations.append(seconds)
        clock.advance(seconds)

    class _AlwaysHeldLock:
        async def acquire(self, key: str, *, ttl_ms: int) -> str | None:
            return None

        async def release(self, key: str, token: str) -> bool:
            return False

        async def aclose(self) -> None:
            return None

    seed = SeedCatalogProvider()
    upstream_calls = 0

    class _SpySeedProvider:
        async def search_offers(self, search_intent: SearchIntent) -> CatalogSearchResult:
            nonlocal upstream_calls
            upstream_calls += 1
            return await seed.search_offers(search_intent)

    cache = InMemoryTTLCache()
    provider = CachedCatalogProvider(
        _SpySeedProvider(),
        cache,
        ttl_seconds=600,
        distributed_lock=_AlwaysHeldLock(),
        lock_ttl_ms=3000,
        lock_poll_interval_ms=50,
        waiter_fetch_reserve_seconds=1.0,
        fetch_budget_seconds=1.25,
        poll_jitter_ratio=0.0,
        clock=clock,
        sleep=_fake_sleep,
    )
    intent = SearchIntent(query="Anker earbuds", country=CountryCode.EG, language="en")

    # DeadlineBudget=1.25s with reserve=1.0s -> poll window = min(3.0, 1.25 - 1.0) = 0.25s
    budget = DeadlineBudget(1.25, clock=clock)
    ctx_token = bind_deadline_budget(budget)
    try:
        result = await provider.search_offers(intent)
    finally:
        reset_deadline_budget(ctx_token)

    assert upstream_calls == 1
    assert result.cache_hit is False
    assert sum(sleep_durations) == pytest.approx(0.25, abs=1e-6)
    assert len(sleep_durations) == 5
    assert budget.remaining() == pytest.approx(1.0, abs=1e-6)


async def test_t2_3_waiter_tight_deadline_skips_polling_immediately() -> None:
    """T2.3 — Waiter with remaining <= serper_timeout skips polling with 0 sleeps."""
    clock = _FakeClock(initial=200.0)
    sleep_called = 0

    async def _never_sleep(seconds: float) -> None:
        nonlocal sleep_called
        sleep_called += 1
        clock.advance(seconds)

    class _AlwaysHeldLock:
        async def acquire(self, key: str, *, ttl_ms: int) -> str | None:
            return None

        async def release(self, key: str, token: str) -> bool:
            return False

        async def aclose(self) -> None:
            return None

    seed = SeedCatalogProvider()
    provider = CachedCatalogProvider(
        seed,
        InMemoryTTLCache(),
        ttl_seconds=600,
        distributed_lock=_AlwaysHeldLock(),
        lock_ttl_ms=3000,
        lock_poll_interval_ms=50,
        waiter_fetch_reserve_seconds=1.0,
        fetch_budget_seconds=0.8,
        poll_jitter_ratio=0.0,
        clock=clock,
        sleep=_never_sleep,
    )
    intent = SearchIntent(query="Anker earbuds", country=CountryCode.EG, language="en")

    # Remaining 0.8s <= reserve 1.0s -> 0 polling sleeps, immediate fallback fetch within deadline.
    budget = DeadlineBudget(0.8, clock=clock)
    ctx_token = bind_deadline_budget(budget)
    try:
        result = await provider.search_offers(intent)
    finally:
        reset_deadline_budget(ctx_token)

    assert sleep_called == 0
    assert len(result.offers) >= 1
    assert budget.remaining() >= 0.0


async def test_t2_4_lock_outage_fails_open_with_single_sanitized_warning_per_episode(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """T2.4 — Lock error/open circuit fails open, logs 1 sanitized WARNING per outage episode."""
    clock = _FakeClock(initial=300.0)
    secret_pw = "outage-secret-pass"
    secret_url = f"redis://default:{secret_pw}@redis.internal:6379/0"

    class _FlakyRedis:
        def __init__(self) -> None:
            self.fail = True
            self.store: dict[str, str] = {}

        async def set(self, key: str, value: str, *, nx: bool = False, px: int = 0) -> bool:
            if self.fail:
                raise RedisConnectionError(f"down {secret_url}")
            self.store[key] = value
            return True

        def pipeline(self, *, transaction: bool = True) -> Any:
            class _Pipe:
                def __init__(self, store: dict[str, str]) -> None:
                    self._store = store
                    self._key = ""

                async def __aenter__(self) -> _Pipe:
                    return self

                async def __aexit__(self, *args: Any) -> None:
                    return None

                async def watch(self, key: str) -> None:
                    self._key = key

                async def get(self, key: str) -> str | None:
                    return self._store.get(key)

                async def unwatch(self) -> None:
                    return None

                def multi(self) -> None:
                    return None

                def delete(self, key: str) -> None:
                    self._key = key

                async def execute(self) -> list[int]:
                    return [1 if self._store.pop(self._key, None) is not None else 0]

            return _Pipe(self.store)

        async def aclose(self) -> None:
            return None

    fake_redis = _FlakyRedis()
    redis_lock = RedisDistributedLock(
        client=cast(Redis, fake_redis),
        redis_url=secret_url,
        cooldown_seconds=30.0,
        clock=clock,
    )
    seed = SeedCatalogProvider()
    provider = CachedCatalogProvider(
        seed,
        InMemoryTTLCache(),
        ttl_seconds=600,
        distributed_lock=redis_lock,
    )

    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="commerce_ai.adapters.catalog.cached_provider"):
        res1 = await provider.search_offers(
            SearchIntent(query="Anker earbuds", country=CountryCode.EG, language="en")
        )
        res2 = await provider.search_offers(
            SearchIntent(query="iPhone 15", country=CountryCode.EG, language="en")
        )
        res3 = await provider.search_offers(
            SearchIntent(query="Samsung Galaxy", country=CountryCode.EG, language="en")
        )

    assert len(res1.offers) >= 1 and len(res2.offers) >= 1 and len(res3.offers) >= 1
    assert secret_pw not in caplog.text

    provider_warnings = [
        rec
        for rec in caplog.records
        if rec.name == "commerce_ai.adapters.catalog.cached_provider"
        and rec.levelno == logging.WARNING
    ]
    provider_debugs = [
        rec
        for rec in caplog.records
        if rec.name == "commerce_ai.adapters.catalog.cached_provider"
        and rec.levelno == logging.DEBUG
    ]
    assert len(provider_warnings) == 1
    assert len(provider_debugs) == 2

    # Recover after cooldown -> next outage episode logs exactly 1 new WARNING.
    fake_redis.fail = False
    clock.advance(30.1)
    await provider.search_offers(
        SearchIntent(query="Apple Watch", country=CountryCode.EG, language="en")
    )
    assert redis_lock.is_circuit_open is False

    fake_redis.fail = True
    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="commerce_ai.adapters.catalog.cached_provider"):
        await provider.search_offers(
            SearchIntent(query="Huawei Watch", country=CountryCode.EG, language="en")
        )
        await provider.search_offers(
            SearchIntent(query="Lenovo IdeaPad", country=CountryCode.EG, language="en")
        )

    episode2_warnings = [
        rec
        for rec in caplog.records
        if rec.name == "commerce_ai.adapters.catalog.cached_provider"
        and rec.levelno == logging.WARNING
    ]
    assert len(episode2_warnings) == 1


async def test_t3_3_waiter_corrupt_l1_or_cache_error_degrades_to_own_fetch() -> None:
    """T3.3 — Corrupt L1 JSON or CacheStoreError during polling degrades to own upstream fetch."""
    clock = _FakeClock(initial=400.0)

    async def _fake_sleep(seconds: float) -> None:
        clock.advance(seconds)

    class _AlwaysHeldLock:
        async def acquire(self, key: str, *, ttl_ms: int) -> str | None:
            return None

        async def release(self, key: str, token: str) -> bool:
            return False

        async def aclose(self) -> None:
            return None

    seed = SeedCatalogProvider()
    intent = SearchIntent(query="Anker earbuds", country=CountryCode.EG, language="en")

    # (a) Corrupt L1 entry during waiter poll -> degrades to miss -> waiter fetches & heals L1.
    corrupt_cache = InMemoryTTLCache()
    corrupt_provider = CachedCatalogProvider(
        seed,
        corrupt_cache,
        ttl_seconds=600,
        distributed_lock=_AlwaysHeldLock(),
        lock_ttl_ms=100,
        lock_poll_interval_ms=50,
        clock=clock,
        sleep=_fake_sleep,
    )
    await corrupt_cache.set(corrupt_provider.cache_key(intent), "{corrupt-json", ttl_seconds=60)
    healed = await corrupt_provider.search_offers(intent)
    assert healed.cache_hit is False
    assert len(healed.offers) >= 1
    assert await corrupt_provider.get_cached_offers(intent) is not None

    # (b) CacheStoreError on get/set during waiter poll -> waiter still returns upstream offers.
    class _FailingCache:
        async def get(self, key: str) -> str | None:
            raise CacheStoreError("redis down")

        async def set(self, key: str, value: str, ttl_seconds: int) -> None:
            raise CacheStoreError("redis down")

        async def delete(self, key: str) -> None:
            return None

    broken_provider = CachedCatalogProvider(
        seed,
        cast(CacheStore, _FailingCache()),
        ttl_seconds=600,
        distributed_lock=_AlwaysHeldLock(),
        lock_ttl_ms=100,
        lock_poll_interval_ms=50,
        clock=clock,
        sleep=_fake_sleep,
    )
    degraded = await broken_provider.search_offers(intent)
    assert degraded.cache_hit is False
    assert len(degraded.offers) >= 1


async def test_t3_4_lock_release_error_logs_warning_and_returns_offers(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """T3.4 — Lock release raising DistributedLockError logs warning and returns offers cleanly."""

    class _FailingReleaseLock:
        async def acquire(self, key: str, *, ttl_ms: int) -> str | None:
            return "tok-1"

        async def release(self, key: str, token: str) -> bool:
            raise DistributedLockError("release connection dropped")

        async def aclose(self) -> None:
            return None

    provider = CachedCatalogProvider(
        SeedCatalogProvider(),
        InMemoryTTLCache(),
        ttl_seconds=600,
        distributed_lock=_FailingReleaseLock(),
    )
    intent = SearchIntent(query="Anker earbuds", country=CountryCode.EG, language="en")

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="commerce_ai.adapters.catalog.cached_provider"):
        result = await provider.search_offers(intent)

    assert len(result.offers) >= 1
    assert result.cache_hit is False
    assert any(
        rec.levelno == logging.WARNING and "release failed" in rec.message for rec in caplog.records
    )


async def test_t2_5_and_t7_2_main_lifespan_lock_wiring_and_lockfree_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T2.5 & T7.2 — main.py lifespan wires redis/memory/disabled lock and keeps hits lock-free."""
    # 1. Default memory lock + TestClient(app) lifespan log check (T7.2)
    log_stream = io.StringIO()
    mem_settings = AppSettings(
        _env_file=None,
        database_url="sqlite+aiosqlite:///:memory:",
        catalog_mode="seed",
        llm_mode="fake",
        log_json=True,
    )
    mem_app = create_app(mem_settings)
    configure_logging(mem_settings, stream=log_stream)
    with TestClient(mem_app) as client:
        assert mem_app.state.distributed_lock_backend == "memory"
        assert isinstance(mem_app.state.distributed_lock, InMemoryDistributedLock)
        res = client.get("/health")
        assert res.status_code == 200
    assert "distributed_lock_initialized" in log_stream.getvalue()
    assert '"backend": "memory"' in log_stream.getvalue()

    # 2. Disabled lock
    dis_settings = AppSettings(
        _env_file=None,
        database_url="sqlite+aiosqlite:///:memory:",
        catalog_mode="seed",
        llm_mode="fake",
        distributed_lock_enabled=False,
    )
    dis_app = create_app(dis_settings)
    async with dis_app.router.lifespan_context(dis_app):
        assert dis_app.state.distributed_lock is None
        assert dis_app.state.distributed_lock_backend == "disabled"

    # 3. Shared RedisCacheStore -> RedisDistributedLock sharing client without closing it
    shared_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    redis_close_calls = 0
    original_aclose = shared_redis.aclose

    async def _tracked_aclose() -> None:
        nonlocal redis_close_calls
        redis_close_calls += 1
        await original_aclose()

    shared_redis.aclose = _tracked_aclose  # type: ignore[method-assign]
    shared_cache_store = RedisCacheStore(client=shared_redis)

    async def _fake_create_cache_store(_settings: AppSettings) -> CacheStore:
        return shared_cache_store

    monkeypatch.setattr(cache_factory_module, "create_cache_store", _fake_create_cache_store)
    monkeypatch.setattr("commerce_ai.main.create_cache_store", _fake_create_cache_store)

    redis_settings = AppSettings(
        _env_file=None,
        database_url="sqlite+aiosqlite:///:memory:",
        redis_url="redis://:secret@127.0.0.1:6379/0",
        catalog_mode="seed",
        llm_mode="fake",
        rate_limit_rpm=0,
    )
    redis_app = create_app(redis_settings)
    try:
        async with (
            redis_app.router.lifespan_context(redis_app),
            httpx.AsyncClient(
                transport=ASGITransport(app=redis_app),
                base_url="http://test",
            ) as async_client,
        ):
            assert redis_app.state.distributed_lock_backend == "redis"
            assert isinstance(redis_app.state.distributed_lock, RedisDistributedLock)
            assert isinstance(redis_app.state.catalog_provider, CachedCatalogProvider)

            # Warm via first request, then verify L1 hit & get_cached_offers stay lock-free.
            search_res = await async_client.post(
                "/api/v1/search",
                json={"query": "Anker earbuds", "country": "EG", "language": "en"},
            )
            assert search_res.status_code == 200

            spy_lock = _SpyLock(redis_app.state.distributed_lock)
            redis_app.state.catalog_provider._distributed_lock = spy_lock
            intent = SearchIntent(query="Anker earbuds", country=CountryCode.EG, language="en")

            hit = await redis_app.state.catalog_provider.search_offers(intent)
            assert hit.cache_hit is True
            assert spy_lock.acquire_calls == []
            assert spy_lock.release_calls == []

            cached_only = await redis_app.state.catalog_provider.get_cached_offers(intent)
            assert cached_only is not None
            assert spy_lock.acquire_calls == []
            assert spy_lock.release_calls == []

        # Shutdown closed distributed_lock without closing injected non-owned shared Redis client.
        assert redis_close_calls == 0
    finally:
        await original_aclose()


async def test_f53_dying_leader_budget_does_not_poison_coalesced_waiters() -> None:
    """F-53 — Isolated fetch budget prevents dying 0.01s leader from failing 3.0s peer."""
    from commerce_ai.domain.errors import CatalogProviderError
    from commerce_ai.domain.resilience import get_current_deadline_budget

    seed = SeedCatalogProvider()
    intent = SearchIntent(query="Anker earbuds", country=CountryCode.EG, language="en")
    started = asyncio.Event()
    release = asyncio.Event()
    observed_fetch_remaining: list[float] = []

    class _BudgetCheckingProvider:
        def __init__(self) -> None:
            self.calls = 0

        async def search_offers(self, search_intent: SearchIntent) -> CatalogSearchResult:
            self.calls += 1
            fetch_budget = get_current_deadline_budget()
            assert fetch_budget is not None
            observed_fetch_remaining.append(fetch_budget.remaining())
            started.set()
            await release.wait()
            # Even after leader's 0.01s budget expired, shared fetch budget MUST still be healthy!
            assert fetch_budget.remaining() > 1.0
            raw = await seed.search_offers(search_intent)
            return CatalogSearchResult(
                offers=raw.offers,
                source_mode=CatalogSourceMode.LIVE,
                cache_hit=False,
                billable_credits=2,
            )

    upstream = _BudgetCheckingProvider()
    cached = CachedCatalogProvider(
        upstream,
        InMemoryTTLCache(),
        ttl_seconds=600,
        fetch_budget_seconds=3.0,
    )

    async def _run_with_budget(seconds: float) -> CatalogSearchResult:
        tok = bind_deadline_budget(DeadlineBudget(seconds))
        try:
            return await cached.search_offers(intent)
        finally:
            reset_deadline_budget(tok)

    leader_task = asyncio.create_task(_run_with_budget(0.01))
    await started.wait()
    follower_1 = asyncio.create_task(_run_with_budget(3.0))
    follower_2 = asyncio.create_task(_run_with_budget(3.0))

    with pytest.raises(CatalogProviderError, match="exceeded request deadline budget") as lead_exc:
        await leader_task
    assert lead_exc.value.billable_credits == 0

    release.set()
    res1, res2 = await asyncio.gather(follower_1, follower_2)
    assert upstream.calls == 1
    assert observed_fetch_remaining[0] > 2.0
    assert len(res1.offers) >= 1
    assert res1.offers == res2.offers
    # F-54 billing: strictly 1 surviving follower claims credits; other gets cache_hit=True.
    assert sorted([res1.billable_credits, res2.billable_credits]) == [0, 2]
    assert sorted([res1.cache_hit, res2.cache_hit]) == [False, True]


async def test_f53_finally_releases_distributed_lock_at_zero_budget() -> None:
    """F-53 — Holder releases Redis distributed lock in finally even when fetch budget hits 0."""
    from commerce_ai.domain.errors import CatalogProviderError

    clock = _FakeClock(initial=500.0)
    seed = SeedCatalogProvider()
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    redis_lock = RedisDistributedLock(
        client=fake_redis,
        key_prefix="commerce_ai:lock:catalog",
        operation_timeout_seconds=0.25,
        clock=clock,
    )
    try:
        # 1. Upstream succeeds right as fetch_budget hits 0 -> lock MUST still be released.
        class _BudgetExhaustingOkProvider:
            async def search_offers(self, search_intent: SearchIntent) -> CatalogSearchResult:
                clock.advance(5.0)  # fetch_budget (3.0s) is now at 0.0!
                return await seed.search_offers(search_intent)

        ok_provider = CachedCatalogProvider(
            _BudgetExhaustingOkProvider(),
            InMemoryTTLCache(),
            ttl_seconds=600,
            distributed_lock=redis_lock,
            fetch_budget_seconds=3.0,
            clock=clock,
        )
        ok_intent = SearchIntent(query="Anker earbuds", country=CountryCode.EG, language="en")
        ok_res = await ok_provider.search_offers(ok_intent)
        assert len(ok_res.offers) >= 1
        ok_lock_key = f"commerce_ai:lock:catalog:{ok_provider.cache_key(ok_intent)}"
        assert await fake_redis.get(ok_lock_key) is None

        # 2. Upstream raises CatalogProviderError at rem == 0 -> lock MUST still be released.
        class _BudgetExhaustingFailProvider:
            async def search_offers(self, _search_intent: SearchIntent) -> CatalogSearchResult:
                clock.advance(5.0)
                raise CatalogProviderError(provider="serper", retriable=True, reason="timeout")

        fail_provider = CachedCatalogProvider(
            _BudgetExhaustingFailProvider(),
            InMemoryTTLCache(),
            ttl_seconds=600,
            distributed_lock=redis_lock,
            fetch_budget_seconds=3.0,
            clock=clock,
        )
        fail_intent = SearchIntent(query="iPhone 15", country=CountryCode.SA, language="en")
        with pytest.raises(CatalogProviderError):
            await fail_provider.search_offers(fail_intent)
        fail_lock_key = f"commerce_ai:lock:catalog:{fail_provider.cache_key(fail_intent)}"
        assert await fake_redis.get(fail_lock_key) is None
    finally:
        await redis_lock.aclose()
        await fake_redis.aclose()


async def test_f53_early_holder_failure_reacquires_lock_without_stampede() -> None:
    """F-53 — Early holder failure elects 1 waiter via lock re-acquire; CacheStoreError aborts."""
    from commerce_ai.domain.errors import CatalogProviderError

    seed = SeedCatalogProvider()
    intent = SearchIntent(query="Anker earbuds", country=CountryCode.EG, language="en")
    shared_cache = InMemoryTTLCache()
    shared_lock = InMemoryDistributedLock()

    holder1_entered = asyncio.Event()
    holder1_fail_now = asyncio.Event()
    upstream_calls = 0

    class _FailOnceThenSucceedProvider:
        async def search_offers(self, search_intent: SearchIntent) -> CatalogSearchResult:
            nonlocal upstream_calls
            upstream_calls += 1
            if upstream_calls == 1:
                holder1_entered.set()
                await holder1_fail_now.wait()
                raise CatalogProviderError(
                    provider="serper",
                    retriable=True,
                    reason="transient 503",
                    billable_credits=1,
                )
            raw = await seed.search_offers(search_intent)
            return CatalogSearchResult(
                offers=raw.offers,
                source_mode=CatalogSourceMode.LIVE,
                cache_hit=False,
                billable_credits=1,
            )

    upstream = _FailOnceThenSucceedProvider()
    containers = [
        CachedCatalogProvider(
            upstream,
            shared_cache,
            ttl_seconds=600,
            distributed_lock=shared_lock,
            lock_ttl_ms=3000,
            lock_poll_interval_ms=10,
            lock_reacquire_interval_ms=20,
            poll_jitter_ratio=0.0,
        )
        for _ in range(6)
    ]

    # Container 0 acquires lock first; containers 1..5 enter _wait_for_holder_or_fetch.
    holder_task = asyncio.create_task(containers[0].search_offers(intent))
    await holder1_entered.wait()
    waiter_tasks = [asyncio.create_task(c.search_offers(intent)) for c in containers[1:]]
    await asyncio.sleep(0.005)

    # Holder 0 fails early and releases lock; strictly 1 waiter re-acquires & fetches!
    holder1_fail_now.set()
    with pytest.raises(CatalogProviderError, match="transient 503"):
        await holder_task

    waiter_results = await asyncio.gather(*waiter_tasks)
    # Total upstream calls = 1 (failed holder) + 1 (single recovery winner) -> ZERO 5/5 stampede!
    assert upstream_calls == 2
    assert len(waiter_results) == 5
    assert all(len(r.offers) >= 1 for r in waiter_results)
    # Exactly 1 waiter paid billable_credits=1; the other 4 got L1 cache_hit=True, credits=0!
    assert sorted(r.billable_credits for r in waiter_results) == [0, 0, 0, 0, 1]
    assert sorted(r.cache_hit for r in waiter_results) == [False, True, True, True, True]

    # CacheStoreError during polling aborts poll loop on the very first poll (no 3s spin).
    clock = _FakeClock(initial=800.0)
    poll_sleeps = 0

    async def _counting_sleep(seconds: float) -> None:
        nonlocal poll_sleeps
        poll_sleeps += 1
        clock.advance(seconds)

    class _AlwaysHeldLock:
        async def acquire(self, key: str, *, ttl_ms: int) -> str | None:
            return None

        async def release(self, key: str, token: str) -> bool:
            return False

        async def aclose(self) -> None:
            return None

    class _ErrorCache:
        async def get(self, key: str) -> str | None:
            raise CacheStoreError("redis get failed")

        async def set(self, key: str, value: str, ttl_seconds: int) -> None:
            raise CacheStoreError("redis set failed")

        async def delete(self, key: str) -> None:
            return None

    abort_provider = CachedCatalogProvider(
        seed,
        cast(CacheStore, _ErrorCache()),
        ttl_seconds=600,
        distributed_lock=_AlwaysHeldLock(),
        lock_ttl_ms=3000,
        lock_poll_interval_ms=50,
        fetch_budget_seconds=3.0,
        poll_jitter_ratio=0.0,
        clock=clock,
        sleep=_counting_sleep,
    )
    abort_res = await abort_provider.search_offers(intent)
    assert len(abort_res.offers) >= 1
    assert poll_sleeps == 1  # Aborted immediately after first CacheStoreError poll!


async def test_f53_f08_abandoned_dispatched_fetch_meters_conservative_credits() -> None:
    """F-53 / F-08 — Lone leader or all waiters abandoning a dispatched fetch bill >= 1 credit."""
    from commerce_ai.adapters.quota.memory import InMemorySpendLedger
    from commerce_ai.domain.errors import CatalogProviderError

    intent = SearchIntent(query="Anker earbuds", country=CountryCode.EG, language="en")

    # 1. Lone leader times out mid-fetch after upstream is dispatched -> billable_credits >= 1.
    lone_started = asyncio.Event()
    lone_hang = asyncio.Event()

    class _HangingLiveProvider:
        def __init__(self, started_ev: asyncio.Event, hang_ev: asyncio.Event) -> None:
            self.started = started_ev
            self.hang = hang_ev
            self.calls = 0

        async def search_offers(self, _search_intent: SearchIntent) -> CatalogSearchResult:
            self.calls += 1
            self.started.set()
            await self.hang.wait()
            return CatalogSearchResult(
                offers=[],
                source_mode=CatalogSourceMode.LIVE,
                cache_hit=False,
                billable_credits=1,
            )

    lone_upstream = _HangingLiveProvider(lone_started, lone_hang)
    lone_cached = CachedCatalogProvider(
        lone_upstream,
        InMemoryTTLCache(),
        ttl_seconds=600,
        fetch_budget_seconds=3.0,
    )
    spend_ledger = InMemorySpendLedger()
    tok_lone = bind_deadline_budget(DeadlineBudget(0.05))
    try:
        with pytest.raises(
            CatalogProviderError, match="exceeded request deadline budget"
        ) as lone_exc:
            await lone_cached.search_offers(intent)
    finally:
        reset_deadline_budget(tok_lone)

    assert lone_upstream.calls == 1
    assert lone_exc.value.billable_credits >= 1
    lone_spend = Decimal(lone_exc.value.billable_credits) * Decimal("0.0010")
    recorded_total = await spend_ledger.record_spend(lone_spend)
    assert recorded_total >= Decimal("0.0010")

    # 2. All waiters abandon (leader times out while follower alive, then follower also times out):
    # leader gets 0 while peer survives, last abandoning waiter claims >= 1 credit (never 0 total!).
    all_started = asyncio.Event()
    all_hang = asyncio.Event()
    all_upstream = _HangingLiveProvider(all_started, all_hang)
    all_cached = CachedCatalogProvider(
        all_upstream,
        InMemoryTTLCache(),
        ttl_seconds=600,
        fetch_budget_seconds=3.0,
    )

    async def _timed_out_caller(seconds: float) -> CatalogProviderError:
        tok = bind_deadline_budget(DeadlineBudget(seconds))
        try:
            await all_cached.search_offers(intent)
            raise AssertionError("Expected deadline timeout")
        except CatalogProviderError as exc:
            return exc
        finally:
            reset_deadline_budget(tok)

    leader_task = asyncio.create_task(_timed_out_caller(0.08))
    await asyncio.wait_for(all_started.wait(), timeout=1.0)
    follower_task = asyncio.create_task(_timed_out_caller(0.16))
    leader_err, follower_err = await asyncio.gather(leader_task, follower_task)

    assert all_upstream.calls == 1
    assert leader_err.billable_credits == 0
    assert follower_err.billable_credits >= 1
    assert (leader_err.billable_credits + follower_err.billable_credits) >= 1

    all_ledger = InMemorySpendLedger()
    total_abandoned_spend = Decimal(
        leader_err.billable_credits + follower_err.billable_credits
    ) * Decimal("0.0010")
    assert await all_ledger.record_spend(total_abandoned_spend) >= Decimal("0.0010")

    # 3. Negative control: lone caller timing out while waiting on remote lock BEFORE upstream
    # dispatch reports 0 credits (this container never dispatched an upstream call).
    lock_wait_entered = asyncio.Event()

    class _AlwaysHeldLock:
        async def acquire(self, key: str, *, ttl_ms: int) -> str | None:
            lock_wait_entered.set()
            return None

        async def release(self, key: str, token: str) -> bool:
            return False

        async def aclose(self) -> None:
            return None

    undispatched_upstream = _HangingLiveProvider(asyncio.Event(), asyncio.Event())
    undispatched_cached = CachedCatalogProvider(
        undispatched_upstream,
        InMemoryTTLCache(),
        ttl_seconds=600,
        distributed_lock=_AlwaysHeldLock(),
        lock_ttl_ms=3000,
        lock_poll_interval_ms=50,
        fetch_budget_seconds=3.0,
    )
    tok_undisp = bind_deadline_budget(DeadlineBudget(0.015))
    try:
        with pytest.raises(
            CatalogProviderError, match="exceeded request deadline budget"
        ) as undisp_exc:
            await undispatched_cached.search_offers(intent)
    finally:
        reset_deadline_budget(tok_undisp)
    assert undispatched_upstream.calls == 0
    assert undisp_exc.value.billable_credits == 0


async def test_23_abandoned_two_attempt_serper_retry_meters_two_credits() -> None:
    """#23 — Abandoning a 2-attempt Serper retry mid-flight bills 2 credits (never 1 or 0)."""
    from pydantic import SecretStr

    from commerce_ai.adapters.catalog.serper_provider import SerperShoppingProvider
    from commerce_ai.adapters.quota.memory import InMemorySpendLedger
    from commerce_ai.domain.errors import CatalogProviderError

    intent = SearchIntent(query="Anker earbuds", country=CountryCode.EG, language="en")
    attempt_count = 0
    attempt2_started = asyncio.Event()
    attempt2_hang = asyncio.Event()

    async def _retry_then_hang(_req: httpx.Request) -> httpx.Response:
        nonlocal attempt_count
        attempt_count += 1
        if attempt_count == 1:
            return httpx.Response(503, json={"message": "temporary"})
        attempt2_started.set()
        await attempt2_hang.wait()
        return httpx.Response(200, json={"shopping": []})

    async def _noop_sleep(_seconds: float) -> None:
        return None

    dispatched_events: list[int] = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(_retry_then_hang)) as client:
        serper = SerperShoppingProvider(
            api_key=SecretStr("test-key"),
            timeout_seconds=2.0,
            max_retries=1,
            client=client,
            sleep=_noop_sleep,
            on_attempt_dispatched=lambda: dispatched_events.append(1),
        )
        cached = CachedCatalogProvider(
            serper,
            InMemoryTTLCache(),
            ttl_seconds=600,
            fetch_budget_seconds=3.0,
        )

        # Wait until attempt 2 is genuinely in-flight, then cancel via tight request budget.
        clock = _FakeClock(initial=1000.0)
        budget = DeadlineBudget(0.08, clock=clock)
        tok = bind_deadline_budget(budget)
        try:
            with pytest.raises(
                CatalogProviderError, match="exceeded request deadline budget"
            ) as exc_info:
                # Start search_offers, let attempt 1 fail 503 and attempt 2 start, then expire.
                search_task = asyncio.create_task(cached.search_offers(intent))
                await asyncio.wait_for(attempt2_started.wait(), timeout=1.0)
                await search_task
        finally:
            reset_deadline_budget(tok)

    assert attempt_count == 2
    assert len(dispatched_events) == 2
    assert exc_info.value.billable_credits == 2
    ledger = InMemorySpendLedger()
    recorded = await ledger.record_spend(
        Decimal(exc_info.value.billable_credits) * Decimal("0.0010")
    )
    assert recorded == Decimal("0.0020")
