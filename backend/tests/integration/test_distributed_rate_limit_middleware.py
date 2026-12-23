"""Offline ASGI integration tests for distributed Redis rate limiting (T2.1-T2.3)."""

from __future__ import annotations

import io
import json
import logging
from typing import Any, cast

import fakeredis.aioredis
import httpx
import pytest
from httpx import ASGITransport
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from commerce_ai.adapters.cache import redis_store as redis_store_module
from commerce_ai.adapters.catalog.seed_provider import SeedCatalogProvider
from commerce_ai.adapters.observability.logging import configure_logging
from commerce_ai.adapters.quota import InMemoryDailyQuotaStore, InMemorySpendLedger
from commerce_ai.adapters.ratelimit import RedisSlidingWindowRateLimiter
from commerce_ai.adapters.ratelimit import redis_limiter as redis_limiter_module
from commerce_ai.api.middleware import SlidingWindowRateLimiter
from commerce_ai.api.schemas import ErrorResponse, HealthResponse
from commerce_ai.config.settings import AppSettings
from commerce_ai.main import create_app


class _FakeClock:
    """Deterministic controllable clock for integration tests."""

    def __init__(self, initial: float = 1_700_000_000.0) -> None:
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


_IN_MEMORY_SQLITE_URL = "sqlite+aiosqlite:///:memory:"


def _make_settings(db_url: str = _IN_MEMORY_SQLITE_URL, **overrides: Any) -> AppSettings:
    defaults: dict[str, Any] = {
        "_env_file": None,
        "database_url": db_url,
        "catalog_mode": "seed",
        "llm_mode": "fake",
        "explain_mode": "auto",
        "observability_mode": "noop",
        "log_json": True,
        "log_level": "INFO",
        "cors_allowed_origins": ["http://localhost:3000"],
        "rate_limit_rpm": 3,
    }
    defaults.update(overrides)
    return AppSettings(**defaults)


def _restore_logging_handlers() -> None:
    root_logger = logging.getLogger()
    root_logger.handlers = [
        handler
        for handler in root_logger.handlers
        if getattr(handler, "_commerce_ai_managed", False) is not True
    ]


async def test_multi_instance_fastapi_distributed_rate_limiting() -> None:
    """T2.1 — Two independent create_app() instances sharing FakeRedis enforce a global 3 RPM."""
    clock = _FakeClock(initial=1_700_000_000.0)
    shared_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    try:
        limiter_1 = RedisSlidingWindowRateLimiter(
            client=shared_redis,
            limit_rpm=3,
            key_prefix="commerce_ai:rl:multi",
            clock=clock,
        )
        limiter_2 = RedisSlidingWindowRateLimiter(
            client=shared_redis,
            limit_rpm=3,
            key_prefix="commerce_ai:rl:multi",
            clock=clock,
        )

        app_1 = create_app(
            _make_settings(rate_limit_rpm=3),
            rate_limiter=limiter_1,
        )
        app_2 = create_app(
            _make_settings(rate_limit_rpm=3),
            rate_limiter=limiter_2,
        )

        client_peer = ("198.51.100.77", 54321)
        async with (
            app_1.router.lifespan_context(app_1),
            app_2.router.lifespan_context(app_2),
            httpx.AsyncClient(
                transport=ASGITransport(app=app_1, client=client_peer),
                base_url="http://inst1",
            ) as client_1,
            httpx.AsyncClient(
                transport=ASGITransport(app=app_2, client=client_peer),
                base_url="http://inst2",
            ) as client_2,
            httpx.AsyncClient(
                transport=ASGITransport(app=app_2, client=("198.51.100.88", 54322)),
                base_url="http://inst2",
            ) as other_client,
        ):
            # Alternate /search and /chat across both instances (3 total allowed).
            r1 = await client_1.post("/api/v1/search", json={"query": "Anker earbuds"})
            assert r1.status_code == 200
            clock.advance(1.0)

            r2 = await client_2.post("/api/v1/chat", json={"message": "Anker earbuds"})
            assert r2.status_code == 200
            clock.advance(1.0)

            r3 = await client_1.post("/api/v1/search", json={"query": "Anker earbuds"})
            assert r3.status_code == 200

            # 4th combined request hits instance 2 -> 429 ErrorResponse + Retry-After + X-Request-ID
            r4 = await client_2.post(
                "/api/v1/chat",
                json={"message": "Anker earbuds"},
                headers={"X-Request-ID": "req-dist-429", "Origin": "http://localhost:3000"},
            )
            assert r4.status_code == 429
            assert 57 <= int(r4.headers["Retry-After"]) <= 60
            assert r4.headers["X-Request-ID"] == "req-dist-429"
            assert r4.headers["access-control-allow-origin"] == "http://localhost:3000"
            err = ErrorResponse.model_validate(r4.json())
            assert err.error_code == "rate_limit_exceeded"
            assert err.retriable is True
            assert err.request_id == "req-dist-429"

            # /health and OPTIONS remain unthrottled on both instances.
            health_res = await client_2.get("/health")
            assert health_res.status_code == 200

            options_res = await client_2.options(
                "/api/v1/chat",
                headers={
                    "Origin": "http://localhost:3000",
                    "Access-Control-Request-Method": "POST",
                },
            )
            assert options_res.status_code == 200

            # Distinct client IP inside active lifespan is unaffected by 198.51.100.77's quota.
            other_res = await other_client.post("/api/v1/search", json={"query": "Anker earbuds"})
            assert other_res.status_code == 200
    finally:
        await shared_redis.aclose()
        _restore_logging_handlers()


async def test_lifespan_redis_fallback_midflight_outage_logging_and_shutdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T2.2 — Lifespan startup fallback, structured JSON log, mid-flight outage, and aclose."""
    secret_pw = "lifespan-redis-secret"
    secret_url = f"redis://default:{secret_pw}@127.0.0.1:6399/0"

    # 1. Startup with transiently unreachable REDIS_URL returns pre-opened degraded Redis limiter,
    #    emits rate_limiter_initialized (backend="redis", degraded=True), enforces memory 429,
    #    and closes the owned Redis client cleanly on shutdown.
    unreachable_closed_count = 0

    class _UnreachableRedis:
        async def ping(self) -> Any:
            raise RedisConnectionError(f"connection refused {secret_url}")

        async def aclose(self) -> None:
            nonlocal unreachable_closed_count
            unreachable_closed_count += 1

    monkeypatch.setattr(
        redis_limiter_module.aioredis,
        "from_url",
        lambda *_args, **_kwargs: _UnreachableRedis(),
    )
    monkeypatch.setattr(
        redis_store_module.aioredis,
        "from_url",
        lambda *_args, **_kwargs: _UnreachableRedis(),
    )

    fallback_settings = _make_settings(
        redis_url=secret_url,
        rate_limit_rpm=2,
        spend_cap_enabled=False,
    )
    fallback_app = create_app(fallback_settings)
    log_stream = io.StringIO()
    configure_logging(fallback_settings, stream=log_stream)

    try:
        async with (
            fallback_app.router.lifespan_context(fallback_app),
            httpx.AsyncClient(
                transport=ASGITransport(app=fallback_app, client=("198.51.100.30", 1111)),
                base_url="http://test",
            ) as client,
        ):
            assert isinstance(fallback_app.state.rate_limiter, RedisSlidingWindowRateLimiter)
            assert fallback_app.state.rate_limiter.is_degraded is True
            assert fallback_app.state.rate_limiter_backend == "redis"
            assert fallback_app.state.rate_limiter_degraded is True

            assert (await client.post("/api/v1/search", json={"query": "Anker"})).status_code == 200
            assert (await client.post("/api/v1/search", json={"query": "Anker"})).status_code == 200
            third = await client.post("/api/v1/search", json={"query": "Anker"})
            assert third.status_code == 429
            assert int(third.headers["Retry-After"]) >= 1

        # F-56: Single shared Redis pool created at startup and closed cleanly once on shutdown.
        assert unreachable_closed_count == 1

        raw_logs = log_stream.getvalue()
        assert secret_pw not in raw_logs
        parsed_events = [json.loads(line) for line in raw_logs.splitlines() if line.strip()]
        init_events = [e for e in parsed_events if e.get("event") == "rate_limiter_initialized"]
        assert len(init_events) == 1
        assert init_events[0]["backend"] == "redis"
        assert init_events[0]["degraded"] is True
        assert init_events[0]["limit_rpm"] == 2

        # 1b. Syntactically invalid REDIS_URL falls back cleanly to plain SlidingWindowRateLimiter.
        malformed_settings = _make_settings(
            redis_url=f"redis://default:{secret_pw}@127.0.0.1:badport/0",
            rate_limit_rpm=2,
        )
        monkeypatch.undo()
        malformed_app = create_app(malformed_settings)
        malformed_stream = io.StringIO()
        configure_logging(malformed_settings, stream=malformed_stream)
        async with malformed_app.router.lifespan_context(malformed_app):
            assert isinstance(malformed_app.state.rate_limiter, SlidingWindowRateLimiter)
            assert malformed_app.state.rate_limiter_backend == "memory"
            assert malformed_app.state.rate_limiter_degraded is True
        assert secret_pw not in malformed_stream.getvalue()

        # 2. Healthy Redis lifespan shares one connection with cache and closes cleanly on exit;
        #    when catalog_provider is injected (no cache store), rate limiter owns & closes its own.
        closed_clients: list[str] = []

        class _SpyOwnedRedis:
            def __init__(self, label: str, inner: Redis) -> None:
                self._label = label
                self._inner = inner

            async def ping(self) -> Any:
                return await self._inner.ping()

            async def get(self, key: str) -> Any:
                return await self._inner.get(key)

            async def set(self, key: str, value: str, ex: int | None = None) -> Any:
                return await self._inner.set(key, value, ex=ex)

            async def delete(self, key: str) -> Any:
                return await self._inner.delete(key)

            async def expire(self, key: str, seconds: int) -> Any:
                return await self._inner.expire(key, seconds)

            def pipeline(self, *, transaction: bool = True) -> Any:
                return self._inner.pipeline(transaction=transaction)

            async def aclose(self) -> None:
                closed_clients.append(self._label)
                await self._inner.aclose()

        spy_clients = [
            _SpyOwnedRedis("shared", fakeredis.aioredis.FakeRedis(decode_responses=True)),
            _SpyOwnedRedis("standalone_rl", fakeredis.aioredis.FakeRedis(decode_responses=True)),
        ]
        client_iter = iter(spy_clients)
        monkeypatch.setattr(
            redis_store_module.aioredis,
            "from_url",
            lambda *_args, **_kwargs: next(client_iter),
        )

        healthy_settings = _make_settings(
            redis_url="redis://localhost:6379/0",
            rate_limit_rpm=2,
        )
        healthy_app = create_app(healthy_settings)
        healthy_stream = io.StringIO()
        configure_logging(healthy_settings, stream=healthy_stream)

        async with (
            healthy_app.router.lifespan_context(healthy_app),
            httpx.AsyncClient(
                transport=ASGITransport(app=healthy_app, client=("198.51.100.31", 2222)),
                base_url="http://test",
            ) as client,
        ):
            assert isinstance(healthy_app.state.rate_limiter, RedisSlidingWindowRateLimiter)
            assert healthy_app.state.rate_limiter_backend == "redis"
            assert healthy_app.state.rate_limiter_degraded is False
            assert (await client.post("/api/v1/search", json={"query": "Anker"})).status_code == 200
            assert (await client.post("/api/v1/search", json={"query": "Anker"})).status_code == 200
            assert (await client.post("/api/v1/search", json={"query": "Anker"})).status_code == 429

        assert closed_clients == ["shared"]

        standalone_app = create_app(
            healthy_settings,
            catalog_provider=SeedCatalogProvider(),
            daily_quota_store=InMemoryDailyQuotaStore(),
            spend_ledger=InMemorySpendLedger(),
        )
        async with standalone_app.router.lifespan_context(standalone_app):
            assert isinstance(standalone_app.state.rate_limiter, RedisSlidingWindowRateLimiter)
            assert standalone_app.state.rate_limiter_backend == "redis"

        assert closed_clients == ["shared", "standalone_rl"]

        healthy_events = [
            json.loads(line) for line in healthy_stream.getvalue().splitlines() if line.strip()
        ]
        healthy_init = [e for e in healthy_events if e.get("event") == "rate_limiter_initialized"]
        assert len(healthy_init) == 1
        assert healthy_init[0]["backend"] == "redis"
        assert healthy_init[0]["degraded"] is False

        # 3. Mid-flight Redis outage degrades cleanly to in-memory limiting without HTTP 500.
        midflight_clock = _FakeClock(initial=1_700_000_000.0)
        midflight_backing = fakeredis.aioredis.FakeRedis(decode_responses=True)

        class _MidFlightFailingRedis:
            def __init__(self, inner: Redis) -> None:
                self._inner = inner
                self.broken = False

            def pipeline(self, *, transaction: bool = True) -> Any:
                if self.broken:
                    raise RedisConnectionError(f"broken socket {secret_url}")
                return self._inner.pipeline(transaction=transaction)

        midflight_client = _MidFlightFailingRedis(midflight_backing)
        injected_limiter = RedisSlidingWindowRateLimiter(
            client=cast(Redis, midflight_client),
            redis_url=secret_url,
            limit_rpm=2,
            cooldown_seconds=30.0,
            clock=midflight_clock,
        )
        midflight_settings = _make_settings(
            rate_limit_rpm=2,
        )
        midflight_app = create_app(midflight_settings, rate_limiter=injected_limiter)
        midflight_stream = io.StringIO()
        configure_logging(midflight_settings, stream=midflight_stream)

        try:
            async with (
                midflight_app.router.lifespan_context(midflight_app),
                httpx.AsyncClient(
                    transport=ASGITransport(app=midflight_app, client=("198.51.100.32", 3333)),
                    base_url="http://test",
                ) as client,
            ):
                # 1st request succeeds via Redis.
                assert (
                    await client.post("/api/v1/search", json={"query": "Anker"})
                ).status_code == 200
                # Redis fails mid-flight -> degrades to memory (no HTTP 500) and enforces 429.
                midflight_client.broken = True
                assert (
                    await client.post("/api/v1/search", json={"query": "Anker"})
                ).status_code == 200
                assert (
                    await client.post("/api/v1/search", json={"query": "Anker"})
                ).status_code == 200
                limited = await client.post("/api/v1/search", json={"query": "Anker"})
                assert limited.status_code == 429
                assert ErrorResponse.model_validate(limited.json()).error_code == (
                    "rate_limit_exceeded"
                )
            assert secret_pw not in midflight_stream.getvalue()
        finally:
            await midflight_backing.aclose()
    finally:
        _restore_logging_handlers()


async def test_health_response_schema_invariance() -> None:
    """T2.3 — GET /health returns exact Phase 2/3 HealthResponse keys with zero schema drift."""
    expected_keys = {
        "status",
        "app_env",
        "catalog_mode",
        "llm_mode",
        "cache_backend",
        "session_backend",
        "version",
    }
    shared_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    try:
        limiter = RedisSlidingWindowRateLimiter(client=shared_redis, limit_rpm=5)
        app = create_app(
            _make_settings(rate_limit_rpm=5),
            rate_limiter=limiter,
        )
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            res = await client.get("/health")
            assert res.status_code == 200
            raw_json = res.json()
            assert set(raw_json.keys()) == expected_keys
            health = HealthResponse.model_validate(raw_json)
            assert health.status == "ok"
            assert health.version == "0.1.0-rc3"
    finally:
        await shared_redis.aclose()
        _restore_logging_handlers()


async def test_f99_f85_delete_session_rate_limited_and_ipv6_64_bucketed() -> None:
    """F-99 / F-85 — DELETE /api/v1/session enforces 429 and IPv6 /64 shares 1 RPM bucket."""
    clock = _FakeClock(initial=1_700_000_000.0)
    shared_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    try:
        limiter = RedisSlidingWindowRateLimiter(
            client=shared_redis,
            limit_rpm=2,
            key_prefix="commerce_ai:development:rl",
            clock=clock,
        )
        app = create_app(
            _make_settings(
                rate_limit_rpm=2,
                trusted_proxy_cidrs=["127.0.0.1/32"],
            ),
            rate_limiter=limiter,
        )
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=ASGITransport(app=app, client=("127.0.0.1", 5555)),
                base_url="http://test",
            ) as client,
        ):
            # Two IPv6 addresses in the same /64 exhaust the 2-RPM limit on DELETE /api/v1/session
            r1 = await client.delete(
                "/api/v1/session",
                headers={"X-Forwarded-For": "2001:db8:abcd:12::1"},
            )
            r2 = await client.delete(
                "/api/v1/session",
                headers={"X-Forwarded-For": "2001:db8:abcd:12:ffff::99"},
            )
            r3 = await client.delete(
                "/api/v1/session",
                headers={"X-Forwarded-For": "2001:db8:abcd:12::42"},
            )
            assert r1.status_code == 401
            assert r2.status_code == 401
            assert r3.status_code == 429
            assert int(r3.headers["Retry-After"]) >= 1
            assert ErrorResponse.model_validate(r3.json()).error_code == "rate_limit_exceeded"

            # Distinct /64 prefix is not blocked.
            r_other_64 = await client.delete(
                "/api/v1/session",
                headers={"X-Forwarded-For": "2001:db8:abcd:13::1"},
            )
            assert r_other_64.status_code == 401

        redis_keys = await shared_redis.keys("*")
        assert len(redis_keys) == 2
        assert all("2001:db8" not in k for k in redis_keys)
    finally:
        await shared_redis.aclose()
        _restore_logging_handlers()


async def test_f50_f56_f73_shared_redis_pool_cache_cb_fallback_recovery_and_env_prefixes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F-50 / F-56 / F-73 — 1 shared pool (max_connections=50), cache CB fallback/recovery, env."""
    import asyncio
    from decimal import Decimal

    from pydantic import SecretStr

    from commerce_ai.adapters.cache.redis_store import RedisCacheStore
    from commerce_ai.adapters.lock import RedisDistributedLock
    from commerce_ai.adapters.quota.redis_store import RedisDailyQuotaStore, RedisSpendLedger

    # 1. F-56 + F-73: Single shared aioredis pool (max_connections=50) + all 7 app_env prefixes
    from_url_calls: list[dict[str, Any]] = []
    close_count = 0
    backing_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)

    class _TrackedPoolRedis:
        def __init__(self, inner: Redis) -> None:
            self._inner = inner
            self.available = True

        async def ping(self) -> Any:
            if not self.available:
                raise RedisConnectionError("redis temporarily down")
            return await self._inner.ping()

        async def get(self, key: str) -> Any:
            if not self.available:
                raise RedisConnectionError("redis temporarily down")
            return await self._inner.get(key)

        async def set(self, key: str, value: str, **kwargs: Any) -> Any:
            if not self.available:
                raise RedisConnectionError("redis temporarily down")
            return await self._inner.set(key, value, **kwargs)

        async def delete(self, *keys: str) -> Any:
            if not self.available:
                raise RedisConnectionError("redis temporarily down")
            return await self._inner.delete(*keys)

        async def expire(self, key: str, seconds: int) -> Any:
            if not self.available:
                raise RedisConnectionError("redis temporarily down")
            return await self._inner.expire(key, seconds)

        async def eval(self, script: str, numkeys: int, *keys_and_args: Any) -> Any:
            if not self.available:
                raise RedisConnectionError("redis temporarily down")
            return await self._inner.eval(script, numkeys, *keys_and_args)

        def pipeline(self, *, transaction: bool = True) -> Any:
            if not self.available:
                raise RedisConnectionError("redis temporarily down")
            return self._inner.pipeline(transaction=transaction)

        async def aclose(self) -> None:
            nonlocal close_count
            close_count += 1
            await self._inner.aclose()

    tracked_client = _TrackedPoolRedis(backing_redis)

    def _spy_from_url(url: str, **kwargs: Any) -> Any:
        from_url_calls.append({"url": url, **kwargs})
        return tracked_client

    monkeypatch.setattr(redis_store_module.aioredis, "from_url", _spy_from_url)

    staging_settings = _make_settings(
        app_env="staging",
        session_signing_secret=SecretStr("staging-f56-signing-secret-32bytes!!"),
        redis_url="redis://default:stagingpw@redis.internal:6379/0",
        rate_limit_rpm=20,
        explain_mode="template",
        response_cache_enabled=True,
    )
    app = create_app(staging_settings)

    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=ASGITransport(app=app, client=("198.51.100.70", 4444)),
                base_url="http://test",
            ) as client,
        ):
            # Strictly 1 pool created with max_connections=50 & socket_timeout<=0.25s
            assert len(from_url_calls) == 1
            assert from_url_calls[0]["max_connections"] == 50
            assert from_url_calls[0]["socket_timeout"] <= 0.25

            assert isinstance(app.state.cache_store, RedisCacheStore)
            assert isinstance(app.state.feedback_store, RedisCacheStore)
            assert isinstance(app.state.distributed_lock, RedisDistributedLock)
            assert isinstance(app.state.rate_limiter, RedisSlidingWindowRateLimiter)
            assert isinstance(app.state.daily_quota_store, RedisDailyQuotaStore)
            assert isinstance(app.state.spend_ledger, RedisSpendLedger)

            # All 6 Redis adapters share the exact same underlying pool client!
            assert app.state.cache_store._client is tracked_client
            assert app.state.feedback_store._client is tracked_client
            assert app.state.distributed_lock._client is tracked_client
            assert app.state.rate_limiter._client is tracked_client
            assert app.state.daily_quota_store._client is tracked_client
            assert app.state.spend_ledger._client is tracked_client

            # All 7 key families prefixed with app_env ("staging")
            assert app.state.cache_store.key_prefix == "commerce_ai:staging"
            assert app.state.feedback_store.key_prefix == "commerce_ai:staging"
            assert app.state.distributed_lock._key_prefix == "commerce_ai:staging:lock:catalog"
            assert app.state.rate_limiter.key_prefix == "commerce_ai:staging:rl"
            assert app.state.daily_quota_store.key_prefix == "commerce_ai:staging:quota"
            assert app.state.spend_ledger.key_prefix == "commerce_ai:staging:spend"

            # Exercise chat + search + feedback + spend to populate Redis keys
            chat_res = await client.post(
                "/api/v1/chat",
                json={"message": "Anker earbuds", "country": "EG", "language": "en"},
                headers={"X-Request-ID": "req-f73-chat-1"},
            )
            assert chat_res.status_code == 200
            tok = chat_res.headers["X-Session-Token"]
            fb_res = await client.post(
                "/api/v1/feedback",
                json={"request_id": "req-f73-chat-1", "rating": "up"},
                headers={"X-Session-Token": tok},
            )
            assert fb_res.status_code == 200
            await app.state.spend_ledger.record_spend(Decimal("0.01"))

            all_keys = await backing_redis.keys("*")
            assert all_keys
            assert all(k.startswith("commerce_ai:staging:") for k in all_keys)
            assert any(k.startswith("commerce_ai:staging:rl:") for k in all_keys)
            assert any(k.startswith("commerce_ai:staging:quota:") for k in all_keys)
            assert any(k.startswith("commerce_ai:staging:spend:") for k in all_keys)
            assert any(k.startswith("commerce_ai:staging:feedback:") for k in all_keys)
            assert any(k.startswith("commerce_ai:staging:l1:") for k in all_keys)
            assert any(k.startswith("commerce_ai:staging:l2:") for k in all_keys)

        assert close_count == 1

        # 2. F-50: Startup ping failure starts RedisCacheStore degraded with runtime memory
        #    fallback (NEVER permanently trapped on InMemoryTTLCache) and recovers via probe!
        boot_backing = fakeredis.aioredis.FakeRedis(decode_responses=True)
        boot_tracked = _TrackedPoolRedis(boot_backing)
        boot_tracked.available = False
        boot_calls = 0

        def _boot_from_url(_url: str, **_kwargs: Any) -> Any:
            nonlocal boot_calls
            boot_calls += 1
            return boot_tracked

        monkeypatch.setattr(redis_store_module.aioredis, "from_url", _boot_from_url)
        boot_settings = _make_settings(
            redis_url="redis://default:bootpw@redis.internal:6379/0",
            spend_cap_enabled=False,
        )
        boot_app = create_app(boot_settings)
        async with (
            boot_app.router.lifespan_context(boot_app),
            httpx.AsyncClient(transport=ASGITransport(app=boot_app), base_url="http://test") as c,
        ):
            assert boot_calls == 1
            assert isinstance(boot_app.state.cache_store, RedisCacheStore)
            assert boot_app.state.cache_store.is_circuit_open is True

            # /readyz reports cache_backend="memory" and status="degraded" while CB is open
            ready_down = await c.get("/readyz")
            assert ready_down.status_code == 200
            assert ready_down.json()["cache_backend"] == "memory"
            assert ready_down.json()["status"] == "degraded"

            # Runtime InMemoryTTLCache fallback serves cache reads/writes cleanly without error
            await boot_app.state.cache_store.set("l1:runtime-test", "cached-in-mem", 60)
            assert await boot_app.state.cache_store.get("l1:runtime-test") == "cached-in-mem"
            assert (await c.post("/api/v1/search", json={"query": "Anker"})).status_code == 200

            # Redis comes online + breaker cooldowns expire -> half-open probes recover!
            boot_tracked.available = True
            cache_cb = boot_app.state.cache_store._breaker
            cache_cb._opened_at = cache_cb._clock() - (cache_cb._open_seconds + 1.0)
            await boot_app.state.cache_store.set("l1:recovered", "from-redis", 60)
            assert await boot_app.state.cache_store.get("l1:recovered") == "from-redis"
            assert boot_app.state.cache_store.is_degraded is False

            # /readyz immediately reflects recovered Redis cache backend
            ready_cache_up = await c.get("/readyz")
            assert ready_cache_up.status_code == 200
            assert ready_cache_up.json()["cache_backend"] == "redis"
            assert ready_cache_up.json()["components"]["cache"] == "ok"

            # Recover remaining Redis breakers -> full /readyz status flips back to "ok"
            boot_app.state.rate_limiter._circuit_open_until = 0.0
            await boot_app.state.rate_limiter.check("198.51.100.80")
            for adapter in (boot_app.state.daily_quota_store, boot_app.state.spend_ledger):
                cb = adapter._breaker
                cb._opened_at = cb._clock() - (cb._open_seconds + 1.0)
            await boot_app.state.daily_quota_store.check_and_increment(
                "ip", "198.51.100.80", limit=10
            )
            await boot_app.state.spend_ledger.check_spend_cap(cap_usd=Decimal("5.00"))

            ready_up = await c.get("/readyz")
            assert ready_up.status_code == 200
            assert ready_up.json()["cache_backend"] == "redis"
            assert ready_up.json()["status"] == "ok"

        # 3. F-50: Hanging Redis cache fast-fails in <=5ms and falls back to memory without raising
        hang_event = asyncio.Event()

        class _HangingCacheRedis:
            async def get(self, _key: str) -> Any:
                await hang_event.wait()

            async def set(self, _key: str, _val: str, **_kwargs: Any) -> Any:
                await hang_event.wait()

        hang_store = RedisCacheStore(
            client=cast(Redis, _HangingCacheRedis()),
            operation_timeout_seconds=0.005,
            enable_memory_fallback=True,
        )
        await hang_store.set("l1:hang-key", "fallback-ok", 60)
        assert hang_store.is_circuit_open is True
        assert await hang_store.get("l1:hang-key") == "fallback-ok"
    finally:
        _restore_logging_handlers()
