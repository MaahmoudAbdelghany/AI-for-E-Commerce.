"""Offline integration tests for CachedCatalogProvider, cache stores, and factories."""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import fakeredis.aioredis
import httpx
import pytest
from pydantic import SecretStr

from commerce_ai.adapters.cache import redis_store as redis_store_module
from commerce_ai.adapters.cache.factory import create_cache_store
from commerce_ai.adapters.cache.memory import InMemoryTTLCache
from commerce_ai.adapters.cache.redis_store import RedisCacheStore
from commerce_ai.adapters.catalog.cached_provider import (
    CachedCatalogProvider,
    build_l1_catalog_cache_key,
)
from commerce_ai.adapters.catalog.factory import create_catalog_provider
from commerce_ai.adapters.catalog.seed_provider import SeedCatalogProvider
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.errors import CacheStoreError, CatalogProviderError
from commerce_ai.domain.models import (
    CatalogSearchResult,
    CatalogSourceMode,
    CountryCode,
    SearchIntent,
    StoreFilter,
)
from commerce_ai.domain.ports import CacheStore, CatalogProvider


class _SpyCatalogProvider:
    """Counting spy wrapping any CatalogProvider."""

    def __init__(self, inner: CatalogProvider) -> None:
        self._inner = inner
        self.call_count = 0

    async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
        self.call_count += 1
        return await self._inner.search_offers(intent)


async def test_cached_seed_catalog_miss_then_hit() -> None:
    """T2.1 — CachedCatalogProvider misses once, caches under normalized key, and hits next."""
    spy = _SpyCatalogProvider(SeedCatalogProvider())
    cache = InMemoryTTLCache()
    cached = CachedCatalogProvider(provider=spy, cache=cache, ttl_seconds=1800)

    intent = SearchIntent(query="Anker earbuds", country=CountryCode.EG, store=StoreFilter.BOTH)
    first = await cached.search_offers(intent)
    assert spy.call_count == 1
    assert first.cache_hit is False
    assert first.source_mode == CatalogSourceMode.SEED
    assert len(first.offers) >= 6

    cached_json = await cache.get(cached.cache_key(intent))
    assert cached_json is not None

    second = await cached.search_offers(
        SearchIntent(query="  anker   EARBUDS! ", country=CountryCode.EG, store=StoreFilter.BOTH)
    )
    assert spy.call_count == 1
    assert second.cache_hit is True
    assert second.source_mode == CatalogSourceMode.SEED
    assert second.offers == first.offers


async def test_cached_live_serper_with_fakeredis() -> None:
    """T2.2 — CachedCatalogProvider + fakeredis + MockTransport runs 1 HTTP call across hits."""
    http_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal http_calls
        http_calls += 1
        return httpx.Response(
            200,
            json={
                "shopping": [
                    {
                        "title": "Anker Soundcore Liberty 4 NC",
                        "source": "Amazon.sa",
                        "link": "https://www.amazon.sa/dp/B0TESTSA1",
                        "price": "SAR 279.00",
                        "rating": 4.8,
                        "ratingCount": 510,
                        "productId": "sa-live-1",
                    },
                    {
                        "title": "Anker Soundcore R50i",
                        "source": "Noon Saudi",
                        "link": "https://www.google.com/shopping/product/sa-google-1",
                        "price": "SAR 99.00",
                        "rating": 4.6,
                        "ratingCount": 300,
                        "productId": "sa-live-2",
                    },
                ]
            },
        )

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    cache_store = RedisCacheStore(client=fake_redis)
    settings = AppSettings(
        _env_file=None,
        catalog_mode="serper",
        serper_api_key=SecretStr("test-key-offline"),
        cache_ttl_seconds=900,
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = create_catalog_provider(settings, cache=cache_store, http_client=client)
        assert isinstance(provider, CachedCatalogProvider)

        intent = SearchIntent(query="سماعة أنكر", country=CountryCode.SA)
        first = await provider.search_offers(intent)
        assert http_calls == 1
        assert first.source_mode == CatalogSourceMode.LIVE
        assert first.cache_hit is False
        assert first.billable_credits == 1
        assert len(first.offers) == 2

        # Verify fakeredis holds the serialized entry with TTL.
        ttl = await fake_redis.ttl(provider.cache_key(intent))
        assert 0 < ttl <= 900

        second = await provider.search_offers(
            SearchIntent(query="  سَمَاعَةُ   أنْكَر! ", country=CountryCode.SA)
        )
        assert http_calls == 1
        assert second.source_mode == CatalogSourceMode.LIVE
        assert second.cache_hit is True
        assert second.billable_credits == 0
        assert second.offers == first.offers
        assert second.offers[1].url == "https://www.google.com/shopping/product/sa-google-1"

    await fake_redis.aclose()


async def test_factories_wire_fallback_cache_and_seed_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T2.3 — Unreachable Redis falls back to InMemoryTTLCache + SeedCatalogProvider end-to-end."""
    from redis.exceptions import ConnectionError as RedisConnectionError

    class _UnavailableRedisClient:
        async def ping(self) -> bool:
            raise RedisConnectionError("mock unreachable redis")

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(
        redis_store_module.aioredis,
        "from_url",
        lambda *_args, **_kwargs: _UnavailableRedisClient(),
    )

    settings = AppSettings(
        _env_file=None,
        redis_url="redis://127.0.0.1:6399/0",
        catalog_mode="auto",
        serper_api_key=None,
    )
    cache = await create_cache_store(settings, ping_timeout_seconds=0.1)
    assert isinstance(cache, InMemoryTTLCache)

    provider = create_catalog_provider(settings, cache=cache)
    assert isinstance(provider, CachedCatalogProvider)

    intent = SearchIntent(query="iPhone 15", country=CountryCode.AE)
    miss = await provider.search_offers(intent)
    assert miss.source_mode == CatalogSourceMode.SEED
    assert miss.cache_hit is False
    assert len(miss.offers) >= 1

    hit = await provider.search_offers(intent)
    assert hit.source_mode == CatalogSourceMode.SEED
    assert hit.cache_hit is True
    assert hit.offers == miss.offers


async def test_cached_catalog_error_resilience_and_no_error_caching() -> None:
    """T3.5 — Provider errors never cache; cache read/write/corrupt failures degrade cleanly."""
    seed_provider = SeedCatalogProvider()
    intent = SearchIntent(query="Anker earbuds", country=CountryCode.EG)

    class _FlakyProvider:
        def __init__(self) -> None:
            self.calls = 0

        async def search_offers(self, search_intent: SearchIntent) -> CatalogSearchResult:
            self.calls += 1
            if self.calls == 1:
                raise CatalogProviderError(provider="serper", retriable=True, reason="timeout")
            return await seed_provider.search_offers(search_intent)

    # (a) CatalogProviderError propagates and writes nothing to cache.
    clean_cache = InMemoryTTLCache()
    flaky = _FlakyProvider()
    cached_flaky = CachedCatalogProvider(provider=flaky, cache=clean_cache)

    with pytest.raises(CatalogProviderError):
        await cached_flaky.search_offers(intent)
    assert await clean_cache.get(cached_flaky.cache_key(intent)) is None

    recovered = await cached_flaky.search_offers(intent)
    assert flaky.calls == 2
    assert recovered.cache_hit is False
    assert len(recovered.offers) >= 6

    # (b1) Corrupt JSON in cache degrades gracefully to underlying provider.
    corrupt_cache = InMemoryTTLCache()
    cached_corrupt = CachedCatalogProvider(provider=seed_provider, cache=corrupt_cache)
    await corrupt_cache.set(cached_corrupt.cache_key(intent), "{not-valid-json", ttl_seconds=60)
    res_from_corrupt = await cached_corrupt.search_offers(intent)
    assert res_from_corrupt.cache_hit is False
    assert len(res_from_corrupt.offers) >= 6

    # (b2) CacheStore.get() and CacheStore.set() raising CacheStoreError degrade cleanly.
    class _FailingCache:
        async def get(self, key: str) -> str | None:
            raise CacheStoreError("redis get failed")

        async def set(self, key: str, value: str, ttl_seconds: int) -> None:
            raise CacheStoreError("redis set failed")

        async def delete(self, key: str) -> None:
            raise CacheStoreError("redis delete failed")

    failing_cache = _FailingCache()
    assert isinstance(failing_cache, CacheStore)
    cached_broken = CachedCatalogProvider(provider=seed_provider, cache=failing_cache)
    res_degraded = await cached_broken.search_offers(intent)
    assert res_degraded.cache_hit is False
    assert len(res_degraded.offers) >= 6


async def test_cached_catalog_key_reuse_and_language_isolation() -> None:
    """T2.1 — Budget/rating refinements & Arabic orthography hit cache; ar/en isolate."""
    spy = _SpyCatalogProvider(SeedCatalogProvider())
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    cache = RedisCacheStore(client=fake_redis)
    cached = CachedCatalogProvider(provider=spy, cache=cache, ttl_seconds=900)
    try:
        ar_base = SearchIntent(query="سماعة أنكر", country=CountryCode.EG, language="ar")
        res1 = await cached.search_offers(ar_base)
        assert res1.cache_hit is False
        assert spy.call_count == 1

        # Arabic orthographic folding + budget/rating refinements reuse the same catalog entry.
        ar_refined = SearchIntent(
            query="سماعه انكر",
            country=CountryCode.EG,
            max_budget=Decimal("2500"),
            min_rating=4.5,
            language="ar",
        )
        res2 = await cached.search_offers(ar_refined)
        assert res2.cache_hit is True
        assert res2.offers == res1.offers
        assert spy.call_count == 1

        # Distinct language ('en' vs 'ar') must not collide in catalog_cache_key().
        en_same_text = SearchIntent(query="سماعة أنكر", country=CountryCode.EG, language="en")
        res3 = await cached.search_offers(en_same_text)
        assert res3.cache_hit is False
        assert spy.call_count == 2
        assert ar_base.catalog_cache_key() != en_same_text.catalog_cache_key()
    finally:
        await fake_redis.aclose()


async def test_cached_catalog_single_flight_coalescing() -> None:
    """T2.2 — Concurrent cold misses coalesce into 1 upstream call and survive waiter cancel."""
    seed = SeedCatalogProvider()
    started = asyncio.Event()
    release = asyncio.Event()

    class _SlowProvider:
        def __init__(self) -> None:
            self.calls = 0

        async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
            self.calls += 1
            started.set()
            await release.wait()
            return await seed.search_offers(intent)

    slow = _SlowProvider()
    cache = InMemoryTTLCache()
    cached = CachedCatalogProvider(provider=slow, cache=cache, ttl_seconds=1800)
    intent = SearchIntent(query="Anker earbuds", country=CountryCode.EG, language="en")

    task1 = asyncio.create_task(cached.search_offers(intent))
    task2 = asyncio.create_task(cached.search_offers(intent))
    task3 = asyncio.create_task(cached.search_offers(intent))
    await started.wait()

    # Cancel one waiter mid-flight; remaining callers must still complete cleanly.
    task1.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task1

    release.set()
    res2, res3 = await asyncio.gather(task2, task3)
    assert slow.calls == 1
    assert len(res2.offers) >= 6
    assert res2.offers == res3.offers
    assert cached._in_flight == {}


async def test_cached_catalog_single_flight_error_cleanup() -> None:
    """T3.4 — Coalesced failures clean up _in_flight, skip caching, and allow clean retry."""
    seed = SeedCatalogProvider()
    started = asyncio.Event()
    release = asyncio.Event()

    class _SlowFlakyProvider:
        def __init__(self) -> None:
            self.calls = 0

        async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
            self.calls += 1
            if self.calls == 1:
                started.set()
                await release.wait()
                raise CatalogProviderError(provider="serper", retriable=True, reason="timeout")
            return await seed.search_offers(intent)

    flaky = _SlowFlakyProvider()
    cache = InMemoryTTLCache()
    cached = CachedCatalogProvider(provider=flaky, cache=cache, ttl_seconds=1800)
    intent = SearchIntent(query="Anker earbuds", country=CountryCode.SA, language="en")

    waiters = [asyncio.create_task(cached.search_offers(intent)) for _ in range(3)]
    await started.wait()
    release.set()
    results = await asyncio.gather(*waiters, return_exceptions=True)

    assert flaky.calls == 1
    assert all(isinstance(item, CatalogProviderError) for item in results)
    assert await cache.get(cached.cache_key(intent)) is None
    assert cached._in_flight == {}

    recovered = await cached.search_offers(intent)
    assert flaky.calls == 2
    assert recovered.cache_hit is False
    assert len(recovered.offers) >= 6


async def test_cached_catalog_all_waiter_cancellation_and_distinct_key_concurrency() -> None:
    """T2.2/T3.4 — Cancelling all error waiters clears _in_flight; distinct keys run together."""
    seed = SeedCatalogProvider()
    started = asyncio.Event()
    release = asyncio.Event()

    class _BarrierFailProvider:
        def __init__(self) -> None:
            self.calls = 0

        async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
            self.calls += 1
            if self.calls == 1:
                started.set()
                await release.wait()
                raise CatalogProviderError(provider="serper", retriable=True, reason="timeout")
            return await seed.search_offers(intent)

    flaky = _BarrierFailProvider()
    cache = InMemoryTTLCache()
    cached = CachedCatalogProvider(provider=flaky, cache=cache, ttl_seconds=1800)
    intent_cancel = SearchIntent(query="Anker earbuds", country=CountryCode.EG, language="en")

    waiters = [asyncio.create_task(cached.search_offers(intent_cancel)) for _ in range(3)]
    await started.wait()
    for waiter in waiters:
        waiter.cancel()
    cancelled_results = await asyncio.gather(*waiters, return_exceptions=True)
    assert all(isinstance(item, asyncio.CancelledError) for item in cancelled_results)

    release.set()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert flaky.calls == 1
    assert cached._in_flight == {}
    assert await cache.get(cached.cache_key(intent_cancel)) is None

    recovered = await cached.search_offers(intent_cancel)
    assert flaky.calls == 2
    assert recovered.cache_hit is False

    # Distinct catalog_cache_key() cold misses execute concurrently without blocking each other.
    key_a_started = asyncio.Event()
    key_a_release = asyncio.Event()

    class _DistinctKeyProvider:
        async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
            if intent.country == CountryCode.SA:
                key_a_started.set()
                await key_a_release.wait()
            return await seed.search_offers(intent)

    concurrent_cached = CachedCatalogProvider(
        provider=_DistinctKeyProvider(),
        cache=InMemoryTTLCache(),
        ttl_seconds=600,
    )
    task_sa = asyncio.create_task(
        concurrent_cached.search_offers(
            SearchIntent(query="Anker earbuds", country=CountryCode.SA, language="en")
        )
    )
    await key_a_started.wait()
    res_ae = await concurrent_cached.search_offers(
        SearchIntent(query="Anker earbuds", country=CountryCode.AE, language="en")
    )
    assert len(res_ae.offers) >= 1
    assert not task_sa.done()
    key_a_release.set()
    res_sa = await task_sa
    assert len(res_sa.offers) >= 1


async def test_cached_catalog_version_isolation_and_read_freshness_guard() -> None:
    """T1.5/T1.6/T1.7 — catalog_version namespaces L1; read freshness guard honors effective TTL."""
    shared_cache = InMemoryTTLCache()
    intent = SearchIntent(query="Anker earbuds", country=CountryCode.EG, language="en")

    # Provider returning offers with fetched_at=None gets stamped by CachedCatalogProvider.
    seed = SeedCatalogProvider()

    class _NoTimestampSpy:
        def __init__(self) -> None:
            self.calls = 0

        async def search_offers(self, search_intent: SearchIntent) -> CatalogSearchResult:
            self.calls += 1
            raw = await seed.search_offers(search_intent)
            return raw.model_copy(
                update={"offers": [o.model_copy(update={"fetched_at": None}) for o in raw.offers]}
            )

    t0 = datetime(2026, 6, 1, 10, 0, tzinfo=UTC)
    now_holder = [t0]
    spy = _NoTimestampSpy()

    v1 = CachedCatalogProvider(
        provider=spy,
        cache=shared_cache,
        ttl_seconds=1800,
        catalog_version="v1",
        utc_clock=lambda: now_holder[0],
    )
    assert build_l1_catalog_cache_key(intent, catalog_version="v1") == v1.cache_key(intent)

    first = await v1.search_offers(intent)
    assert first.cache_hit is False
    assert all(o.fetched_at == t0 for o in first.offers)
    assert spy.calls == 1

    # Fresh at +500s under ttl=1800 -> hit.
    now_holder[0] = t0 + timedelta(seconds=500)
    hit = await v1.search_offers(intent)
    assert hit.cache_hit is True
    assert spy.calls == 1

    # Bumping catalog_version on the same Redis/InMemory cache forces an isolated miss.
    v2 = CachedCatalogProvider(
        provider=spy,
        cache=shared_cache,
        ttl_seconds=1800,
        catalog_version="v2",
        utc_clock=lambda: now_holder[0],
    )
    miss_v2 = await v2.search_offers(intent)
    assert miss_v2.cache_hit is False
    assert spy.calls == 2

    # Simulated SALE_MODE restart with shorter TTL=600 at +1500s rejects older entry cleanly.
    now_holder[0] = t0 + timedelta(seconds=1500)
    sale_v1 = CachedCatalogProvider(
        provider=spy,
        cache=shared_cache,
        ttl_seconds=600,
        catalog_version="v1",
        utc_clock=lambda: now_holder[0],
    )
    assert await sale_v1.get_cached_offers(intent) is None
    refetched = await sale_v1.search_offers(intent)
    assert refetched.cache_hit is False
    assert spy.calls == 3

    # Factory forwards effective_cache_ttl_seconds and catalog_version.
    settings = AppSettings(
        _env_file=None,
        catalog_mode="seed",
        sale_mode=True,
        sale_mode_cache_ttl_seconds=450,
        catalog_version="2026-06",
    )
    wired = create_catalog_provider(settings, cache=shared_cache)
    assert isinstance(wired, CachedCatalogProvider)
    assert wired._ttl_seconds == 450
    assert wired._catalog_version == "2026-06"


async def test_single_flight_followers_receive_zero_billable_credits_and_cache_hit() -> None:
    """F-54 — N concurrent LIVE callers bill strictly once; followers get cache_hit=True, 0."""
    seed = SeedCatalogProvider()
    started = asyncio.Event()
    release = asyncio.Event()

    class _SlowLiveProvider:
        def __init__(self) -> None:
            self.calls = 0

        async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
            self.calls += 1
            started.set()
            await release.wait()
            raw = await seed.search_offers(intent)
            return CatalogSearchResult(
                offers=raw.offers,
                source_mode=CatalogSourceMode.LIVE,
                cache_hit=False,
                billable_credits=2,
            )

    upstream = _SlowLiveProvider()
    cached = CachedCatalogProvider(provider=upstream, cache=InMemoryTTLCache(), ttl_seconds=1800)
    intent = SearchIntent(query="Anker earbuds", country=CountryCode.EG, language="en")

    tasks = [asyncio.create_task(cached.search_offers(intent)) for _ in range(4)]
    await started.wait()
    release.set()
    results = await asyncio.gather(*tasks)

    assert upstream.calls == 1
    leader = results[0]
    followers = results[1:]
    assert leader.cache_hit is False
    assert leader.billable_credits == 2
    assert all(f.cache_hit is True for f in followers)
    assert all(f.billable_credits == 0 for f in followers)
    assert sum(r.billable_credits for r in results) == 2

    # When original leader cancels mid-flight, exactly 1 surviving peer claims billing.
    started_cancel = asyncio.Event()
    release_cancel = asyncio.Event()

    class _SlowLiveCancelProvider:
        async def search_offers(self, search_intent: SearchIntent) -> CatalogSearchResult:
            started_cancel.set()
            await release_cancel.wait()
            raw = await seed.search_offers(search_intent)
            return CatalogSearchResult(
                offers=raw.offers,
                source_mode=CatalogSourceMode.LIVE,
                cache_hit=False,
                billable_credits=2,
            )

    cached_cancel = CachedCatalogProvider(
        provider=_SlowLiveCancelProvider(),
        cache=InMemoryTTLCache(),
        ttl_seconds=1800,
    )
    t_leader = asyncio.create_task(cached_cancel.search_offers(intent))
    t_peer1 = asyncio.create_task(cached_cancel.search_offers(intent))
    t_peer2 = asyncio.create_task(cached_cancel.search_offers(intent))
    await started_cancel.wait()
    t_leader.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t_leader
    release_cancel.set()
    p1, p2 = await asyncio.gather(t_peer1, t_peer2)
    assert sorted([p1.billable_credits, p2.billable_credits]) == [0, 2]
    assert sorted([p1.cache_hit, p2.cache_hit]) == [False, True]

    # Coalesced failure bills billable_credits strictly once (followers get 0).
    started_err = asyncio.Event()
    release_err = asyncio.Event()

    class _SlowFailLiveProvider:
        async def search_offers(self, search_intent: SearchIntent) -> CatalogSearchResult:
            started_err.set()
            await release_err.wait()
            raise CatalogProviderError(
                provider="serper",
                retriable=True,
                reason="503 after retry",
                billable_credits=2,
            )

    cached_err = CachedCatalogProvider(
        provider=_SlowFailLiveProvider(),
        cache=InMemoryTTLCache(),
        ttl_seconds=1800,
    )
    err_tasks = [asyncio.create_task(cached_err.search_offers(intent)) for _ in range(3)]
    await started_err.wait()
    release_err.set()
    err_results = await asyncio.gather(*err_tasks, return_exceptions=True)
    assert all(isinstance(item, CatalogProviderError) for item in err_results)
    err_credits = [
        item.billable_credits for item in err_results if isinstance(item, CatalogProviderError)
    ]
    assert sorted(err_credits) == [0, 0, 2]


async def test_f54_concurrent_hot_key_l1_reads_execute_unlocked_in_parallel() -> None:
    """F-54 — Hot-key L1 hits in search_offers() and get_cached_offers() never serialize."""
    seed = SeedCatalogProvider()
    intent = SearchIntent(query="Anker earbuds", country=CountryCode.EG, language="en")

    class _BarrierCache(InMemoryTTLCache):
        def __init__(self, expected_parallel: int) -> None:
            super().__init__()
            self.expected_parallel = expected_parallel
            self.active_gets = 0
            self.max_concurrent_gets = 0
            self.barrier_enabled = False
            self.all_entered = asyncio.Event()

        def reset_barrier(self, expected_parallel: int) -> None:
            self.expected_parallel = expected_parallel
            self.active_gets = 0
            self.max_concurrent_gets = 0
            self.all_entered = asyncio.Event()
            self.barrier_enabled = True

        async def get(self, key: str) -> str | None:
            if self.barrier_enabled:
                self.active_gets += 1
                self.max_concurrent_gets = max(self.max_concurrent_gets, self.active_gets)
                if self.active_gets >= self.expected_parallel:
                    self.all_entered.set()
                try:
                    await asyncio.wait_for(self.all_entered.wait(), timeout=1.0)
                finally:
                    self.active_gets -= 1
            return await super().get(key)

    cache = _BarrierCache(expected_parallel=5)
    spy = _SpyCatalogProvider(seed)
    cached = CachedCatalogProvider(provider=spy, cache=cache, ttl_seconds=1800)

    # Warm L1 once.
    warmed = await cached.search_offers(intent)
    assert warmed.cache_hit is False
    assert spy.call_count == 1

    # 1. 5 concurrent search_offers() L1 hits MUST enter cache.get() simultaneously.
    cache.reset_barrier(expected_parallel=5)
    search_hits = await asyncio.gather(*(cached.search_offers(intent) for _ in range(5)))
    assert cache.max_concurrent_gets == 5
    assert all(r.cache_hit is True and r.billable_credits == 0 for r in search_hits)
    assert spy.call_count == 1

    # 2. 5 concurrent get_cached_offers() L1 hits MUST enter cache.get() simultaneously.
    cache.reset_barrier(expected_parallel=5)
    cached_only_hits = await asyncio.gather(*(cached.get_cached_offers(intent) for _ in range(5)))
    assert cache.max_concurrent_gets == 5
    assert all(r is not None and r.cache_hit is True for r in cached_only_hits)
    assert spy.call_count == 1


async def test_f64_empty_l1_cached_result_honors_is_fresh_and_sale_mode_ttl() -> None:
    """F-64 — Empty L1 results (offers=[]) honor negative TTL, SALE_MODE TTL, and _is_fresh()."""
    intent = SearchIntent(query="rare nonexistent item", country=CountryCode.EG, language="en")
    shared_cache = InMemoryTTLCache()
    t0 = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    now_holder = [t0]

    class _EmptyLiveProvider:
        def __init__(self) -> None:
            self.calls = 0

        async def search_offers(self, _intent: SearchIntent) -> CatalogSearchResult:
            self.calls += 1
            return CatalogSearchResult(
                offers=[],
                source_mode=CatalogSourceMode.LIVE,
                cache_hit=False,
                billable_credits=1,
            )

    upstream = _EmptyLiveProvider()
    normal = CachedCatalogProvider(
        provider=upstream,
        cache=shared_cache,
        ttl_seconds=1800,
        empty_result_ttl_seconds=60,
        utc_clock=lambda: now_holder[0],
    )

    first = await normal.search_offers(intent)
    assert first.offers == []
    assert first.cache_hit is False
    assert upstream.calls == 1

    # Within 60s negative TTL -> cache hit.
    now_holder[0] = t0 + timedelta(seconds=30)
    hit = await normal.search_offers(intent)
    assert hit.offers == []
    assert hit.cache_hit is True
    assert hit.billable_credits == 0
    assert upstream.calls == 1

    # Past 60s negative TTL -> stale miss & refetch.
    now_holder[0] = t0 + timedelta(seconds=61)
    assert await normal.get_cached_offers(intent) is None
    refetched = await normal.search_offers(intent)
    assert refetched.cache_hit is False
    assert upstream.calls == 2

    # Even with larger empty_result_ttl_seconds=1800, SALE_MODE ttl_seconds=600 MUST expire at 601s.
    sale_cache = InMemoryTTLCache()
    now_holder[0] = t0
    pre_sale = CachedCatalogProvider(
        provider=upstream,
        cache=sale_cache,
        ttl_seconds=1800,
        empty_result_ttl_seconds=1800,
        utc_clock=lambda: now_holder[0],
    )
    await pre_sale.search_offers(intent)
    assert upstream.calls == 3

    now_holder[0] = t0 + timedelta(seconds=1500)
    sale_mode = CachedCatalogProvider(
        provider=upstream,
        cache=sale_cache,
        ttl_seconds=600,
        empty_result_ttl_seconds=1800,
        utc_clock=lambda: now_holder[0],
    )
    assert await sale_mode.get_cached_offers(intent) is None
    sale_refetch = await sale_mode.search_offers(intent)
    assert sale_refetch.cache_hit is False
    assert upstream.calls == 4

    # Legacy untimestamped empty L1 JSON cannot bypass _is_fresh() either.
    legacy_empty = CatalogSearchResult(
        offers=[],
        source_mode=CatalogSourceMode.LIVE,
        cache_hit=False,
        billable_credits=0,
    )
    await sale_cache.set(sale_mode.cache_key(intent), legacy_empty.model_dump_json(), 1800)
    assert await sale_mode.get_cached_offers(intent) is None


async def test_f32_l1_source_mode_isolation_prevents_seed_poisoning_live_redis() -> None:
    """F-32 — Seed smoke tests write l1:seed:* and NEVER poison l1:live:* on shared Redis."""
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    shared_cache = RedisCacheStore(client=fake_redis)
    intent = SearchIntent(query="Anker earbuds", country=CountryCode.EG, language="en")

    serper_calls = 0

    def _live_serper_handler(_req: httpx.Request) -> httpx.Response:
        nonlocal serper_calls
        serper_calls += 1
        return httpx.Response(
            200,
            json={
                "shopping": [
                    {
                        "title": "LIVE Serper Anker Earbuds",
                        "source": "Amazon.eg",
                        "link": "https://www.amazon.eg/dp/B0LIVEONLY1",
                        "price": "EGP 1,499.00",
                        "rating": 4.8,
                        "ratingCount": 320,
                        "productId": "live-isolated-1",
                    }
                ]
            },
        )

    try:
        seed_settings = AppSettings(
            _env_file=None,
            catalog_mode="seed",
            catalog_version="1",
            cache_ttl_seconds=900,
        )
        live_settings = AppSettings(
            _env_file=None,
            catalog_mode="serper",
            serper_api_key=SecretStr("test-live-key"),
            catalog_version="1",
            cache_ttl_seconds=900,
        )

        seed_cached = create_catalog_provider(seed_settings, cache=shared_cache)
        assert isinstance(seed_cached, CachedCatalogProvider)
        assert seed_cached.source_mode == CatalogSourceMode.SEED
        assert seed_cached.cache_key(intent).startswith("l1:seed:1-")

        seed_res = await seed_cached.search_offers(intent)
        assert seed_res.source_mode == CatalogSourceMode.SEED
        assert seed_res.cache_hit is False
        assert len(seed_res.offers) >= 6

        async with httpx.AsyncClient(transport=httpx.MockTransport(_live_serper_handler)) as client:
            live_cached = create_catalog_provider(
                live_settings,
                cache=shared_cache,
                http_client=client,
            )
            assert isinstance(live_cached, CachedCatalogProvider)
            assert live_cached.source_mode == CatalogSourceMode.LIVE
            assert live_cached.cache_key(intent).startswith("l1:live:1:")
            assert live_cached.cache_key(intent) != seed_cached.cache_key(intent)

            # Live lookup MUST miss the seed cache entry and fetch real LIVE Serper offers!
            live_first = await live_cached.search_offers(intent)
            assert serper_calls == 1
            assert live_first.source_mode == CatalogSourceMode.LIVE
            assert live_first.cache_hit is False
            assert [o.offer_id for o in live_first.offers] == ["serper-amazon-live-isolated-1"]

            # Second live lookup hits l1:live:* cleanly with 0 extra Serper calls.
            live_second = await live_cached.search_offers(intent)
            assert serper_calls == 1
            assert live_second.source_mode == CatalogSourceMode.LIVE
            assert live_second.cache_hit is True
            assert live_second.offers == live_first.offers
    finally:
        await fake_redis.aclose()
