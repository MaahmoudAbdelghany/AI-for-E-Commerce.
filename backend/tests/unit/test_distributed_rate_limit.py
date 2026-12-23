"""Offline unit & edge-case tests for distributed Redis rate limiting (T1.1-T1.3, T3.1-T3.2)."""

from __future__ import annotations

import asyncio
import io
import json
import logging
from pathlib import Path
from typing import Any, cast

import fakeredis.aioredis
import pytest
from pydantic import ValidationError
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import WatchError

from commerce_ai.adapters.observability.logging import configure_logging
from commerce_ai.adapters.ratelimit import (
    RedisSlidingWindowRateLimiter,
    create_rate_limiter,
)
from commerce_ai.adapters.ratelimit import redis_limiter as redis_limiter_module
from commerce_ai.api.middleware import SlidingWindowRateLimiter, extract_client_ip
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.ports import RateLimiter
from tests.conftest import get_src_imported_modules


class _FakeClock:
    """Deterministic controllable clock for sliding-window and circuit-breaker tests."""

    def __init__(self, initial: float = 1_700_000_000.0) -> None:
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _restore_logging_handlers() -> None:
    root_logger = logging.getLogger()
    root_logger.handlers = [
        handler
        for handler in root_logger.handlers
        if getattr(handler, "_commerce_ai_managed", False) is not True
    ]


async def test_rate_limiter_port_factory_and_hexagonal_boundary(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T1.1 — Port conformance, factory Redis/pre-opened degraded/memory resolution, and INV-02."""
    memory_limiter = SlidingWindowRateLimiter(limit_rpm=5)
    assert isinstance(memory_limiter, RateLimiter)
    await memory_limiter.aclose()

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    try:
        redis_limiter = RedisSlidingWindowRateLimiter(client=fake_redis, limit_rpm=5)
        assert isinstance(redis_limiter, RateLimiter)
        assert redis_limiter.is_degraded is False

        # Factory selects Redis when reachable.
        configured = AppSettings(
            _env_file=None,
            redis_url="redis://localhost:6379/0",
            rate_limit_rpm=10,
            rate_limit_key_prefix="test:rl",
            rate_limit_redis_cooldown_seconds=15.0,
        )
        selected = await create_rate_limiter(configured, redis_client=fake_redis)
        assert isinstance(selected, RedisSlidingWindowRateLimiter)
        assert selected.limit_rpm == 10
        assert selected.key_prefix == "test:rl"
        assert selected.cooldown_seconds == 15.0
        assert selected.is_degraded is False

        # Factory falls back to plain memory limiter when redis_url is unset or blank.
        for empty_url in (None, "", "   "):
            unset_settings = AppSettings(_env_file=None, redis_url=empty_url, rate_limit_rpm=10)
            fallback = await create_rate_limiter(unset_settings)
            assert isinstance(fallback, SlidingWindowRateLimiter)
            assert isinstance(fallback, RateLimiter)
            assert fallback.limit_rpm == 10

        # Factory returns disabled in-memory limiter when rate_limit_rpm == 0.
        disabled_settings = AppSettings(
            _env_file=None,
            redis_url="redis://localhost:6379/0",
            rate_limit_rpm=0,
        )
        disabled_limiter = await create_rate_limiter(disabled_settings)
        assert isinstance(disabled_limiter, SlidingWindowRateLimiter)
        assert disabled_limiter.limit_rpm == 0
    finally:
        await fake_redis.aclose()

    # Factory with transiently unreachable valid REDIS_URL returns a pre-opened degraded
    # RedisSlidingWindowRateLimiter that uses memory during cooldown, auto-recovers after
    # cooldown expires, and closes its owned client cleanly on aclose() (R3).
    clock = _FakeClock(initial=1_700_000_000.0)
    backing_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    aclose_called = False

    class _RecoverableStartupRedis:
        def __init__(self, inner: Redis) -> None:
            self._inner = inner
            self.available = False
            self.pipeline_calls = 0

        async def ping(self) -> Any:
            if not self.available:
                raise RedisConnectionError("refused redis://:factorysecret@127.0.0.1:6399/0")
            return await self._inner.ping()

        def pipeline(self, *, transaction: bool = True) -> Any:
            self.pipeline_calls += 1
            if not self.available:
                raise RedisConnectionError("refused redis://:factorysecret@127.0.0.1:6399/0")
            return self._inner.pipeline(transaction=transaction)

        async def aclose(self) -> None:
            nonlocal aclose_called
            aclose_called = True
            await self._inner.aclose()

    recoverable_redis = _RecoverableStartupRedis(backing_redis)
    monkeypatch.setattr(
        redis_limiter_module.aioredis,
        "from_url",
        lambda *_args, **_kwargs: recoverable_redis,
    )
    unreachable_settings = AppSettings(
        _env_file=None,
        redis_url="redis://:factorysecret@127.0.0.1:6399/0",
        rate_limit_rpm=2,
        rate_limit_redis_cooldown_seconds=30.0,
    )
    with caplog.at_level(logging.WARNING):
        degraded_limiter = await create_rate_limiter(
            unreachable_settings,
            ping_timeout_seconds=0.1,
            clock=clock,
        )

    assert isinstance(degraded_limiter, RedisSlidingWindowRateLimiter)
    assert degraded_limiter.is_circuit_open is True
    assert degraded_limiter.is_degraded is True
    assert "factorysecret" not in caplog.text
    assert "***" in caplog.text

    # During cooldown, requests use in-memory fallback without touching Redis.
    assert await degraded_limiter.check("203.0.113.5") == (True, 0)
    assert recoverable_redis.pipeline_calls == 0

    # Once Redis becomes reachable and cooldown expires, limiter probes & recovers automatically.
    recoverable_redis.available = True
    clock.advance(30.5)
    assert await degraded_limiter.check("203.0.113.5") == (True, 0)
    assert recoverable_redis.pipeline_calls == 1
    assert degraded_limiter.is_circuit_open is False
    assert degraded_limiter.is_degraded is False

    await degraded_limiter.aclose()
    assert aclose_called is True

    # INV-02 AST boundary check: domain/, agent/, and api/ contain zero redis imports.
    src_root = Path(__file__).resolve().parents[2] / "src" / "commerce_ai"
    for package_name in ("domain", "agent", "api"):
        py_files = sorted((src_root / package_name).rglob("*.py"))
        assert py_files, f"Expected Python files under {package_name}/"
        for file_path in py_files:
            for mod in get_src_imported_modules(file_path):
                assert not (mod == "redis" or mod.startswith("redis.")), (
                    f"Forbidden redis import {mod!r} in {file_path}"
                )


async def test_atomic_redis_zset_sliding_window_shared_across_instances() -> None:
    """T1.2 — Two independent limiters sharing one FakeRedis enforce global RPM & window expiry."""
    clock = _FakeClock(initial=1_700_000_000.0)
    shared_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    try:
        from commerce_ai.domain.telemetry import hash_client_ip

        hmac_secret = b"unit-rl-hmac-secret-key-32-bytes!!!"
        limiter_a = RedisSlidingWindowRateLimiter(
            client=shared_redis,
            limit_rpm=3,
            window_seconds=60.0,
            key_prefix="commerce_ai:rl",
            clock=clock,
            hmac_key=hmac_secret,
        )
        limiter_b = RedisSlidingWindowRateLimiter(
            client=shared_redis,
            limit_rpm=3,
            window_seconds=60.0,
            key_prefix="commerce_ai:rl",
            clock=clock,
            hmac_key=hmac_secret,
        )

        # Interleaved requests across instances share one global ceiling of 3.
        assert await limiter_a.check("203.0.113.10") == (True, 0)
        clock.advance(5.0)
        assert await limiter_b.check("203.0.113.10") == (True, 0)
        clock.advance(5.0)
        assert await limiter_a.check("203.0.113.10") == (True, 0)

        # 4th request on instance B is denied with exact Retry-After (~50s remaining).
        allowed, retry_after = await limiter_b.check("203.0.113.10")
        assert allowed is False
        assert 49 <= retry_after <= 51

        # Verify Redis key is keyed-HMAC (zero raw IP) and carries an automatic PEXPIRE TTL.
        expected_key = (
            f"commerce_ai:rl:{hash_client_ip('203.0.113.10', hmac_secret, namespace='rl')}"
        )
        all_keys = await shared_redis.keys("*")
        assert all_keys == [expected_key]
        assert all("203.0.113.10" not in k for k in all_keys)
        pttl_ms = await shared_redis.pttl(expected_key)
        assert 0 < pttl_ms <= 60_000

        # Different client IP has an isolated bucket.
        assert await limiter_b.check("203.0.113.11") == (True, 0)

        # Advancing clock past the first entry's 60s expiry opens exactly 1 slot.
        clock.advance(50.5)
        assert await limiter_b.check("203.0.113.10") == (True, 0)
        denied_again, retry_after_2 = await limiter_a.check("203.0.113.10")
        assert denied_again is False
        assert 1 <= retry_after_2 <= 10

        # Advancing past the full window clears all stale entries.
        clock.advance(61.0)
        assert await limiter_a.check("203.0.113.10") == (True, 0)
        assert await shared_redis.zcard(expected_key) == 1

        # limit_rpm == 0 disables limiting without touching Redis.
        class _NeverTouchRedis:
            def pipeline(self, *_args: Any, **_kwargs: Any) -> Any:
                raise AssertionError("Redis must not be touched when limit_rpm == 0")

        disabled = RedisSlidingWindowRateLimiter(
            client=cast(Redis, _NeverTouchRedis()),
            limit_rpm=0,
            clock=clock,
        )
        for _ in range(5):
            assert await disabled.check("203.0.113.10") == (True, 0)
    finally:
        await shared_redis.aclose()


async def test_circuit_breaker_fallback_recovery_half_open_single_flight_and_scrubbing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """T1.3 — Cooldown fallback, half-open single-flight probe gate, recovery & secret scrubbing."""
    clock = _FakeClock(initial=1_700_000_000.0)
    backing_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)

    class _ToggleableRedis:
        def __init__(self, inner: Redis) -> None:
            self._inner = inner
            self.fail_mode: str | None = None
            self.pipeline_calls: int = 0

        def pipeline(self, *, transaction: bool = True) -> Any:
            self.pipeline_calls += 1
            if self.fail_mode == "redis_error":
                raise RedisConnectionError(
                    "lost link redis://default:cb-secret-pw@redis.internal:6379/0"
                )
            if self.fail_mode == "timeout":
                raise TimeoutError("timed out")
            return self._inner.pipeline(transaction=transaction)

    toggle_client = _ToggleableRedis(backing_redis)
    limiter = RedisSlidingWindowRateLimiter(
        client=cast(Redis, toggle_client),
        redis_url="redis://default:cb-secret-pw@redis.internal:6379/0",
        limit_rpm=2,
        window_seconds=60.0,
        cooldown_seconds=30.0,
        clock=clock,
    )

    try:
        # Healthy Redis path works.
        assert await limiter.check("198.51.100.1") == (True, 0)
        assert toggle_client.pipeline_calls == 1
        assert limiter.is_circuit_open is False

        # Trigger Redis failure -> trips 30s circuit breaker and delegates to memory.
        toggle_client.fail_mode = "redis_error"
        with caplog.at_level(logging.WARNING):
            assert await limiter.check("198.51.100.1") == (True, 0)
        assert limiter.is_circuit_open is True
        assert toggle_client.pipeline_calls == 2
        assert "cb-secret-pw" not in caplog.text
        assert "***" in caplog.text

        # During cooldown, subsequent calls do NOT touch Redis and enforce memory RPM (limit=2).
        clock.advance(10.0)
        assert await limiter.check("198.51.100.1") == (True, 0)
        assert toggle_client.pipeline_calls == 2  # Redis untouched during cooldown!

        allowed, retry_after = await limiter.check("198.51.100.1")
        assert allowed is False
        assert 1 <= retry_after <= 60
        assert toggle_client.pipeline_calls == 2  # Still untouched during cooldown!

        # Restore Redis and advance past cooldown -> circuit closes and resumes Redis.
        toggle_client.fail_mode = None
        clock.advance(20.5)
        assert limiter.is_circuit_open is False
        assert await limiter.check("198.51.100.1") == (True, 0)
        assert toggle_client.pipeline_calls == 3

        # TimeoutError also trips the circuit breaker cleanly.
        toggle_client.fail_mode = "timeout"
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            assert await limiter.check("198.51.100.2") == (True, 0)
        assert limiter.is_circuit_open is True
        assert "cb-secret-pw" not in caplog.text

        # Half-open single-flight probe gate: only ONE coroutine probes Redis at cooldown expiry
        # while concurrent callers fall back immediately without thundering-herd Redis calls.
        probe_entered = asyncio.Event()
        release_probe = asyncio.Event()

        class _GatedPipeline:
            def __init__(self, inner_pipe: Any) -> None:
                self._inner = inner_pipe

            async def __aenter__(self) -> _GatedPipeline:
                await self._inner.__aenter__()
                return self

            async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
                return await self._inner.__aexit__(exc_type, exc, tb)

            async def watch(self, *names: str) -> Any:
                probe_entered.set()
                await release_probe.wait()
                return await self._inner.watch(*names)

            async def unwatch(self) -> Any:
                return await self._inner.unwatch()

            async def zcount(self, *args: Any, **kwargs: Any) -> Any:
                return await self._inner.zcount(*args, **kwargs)

            async def zrangebyscore(self, *args: Any, **kwargs: Any) -> Any:
                return await self._inner.zrangebyscore(*args, **kwargs)

            def multi(self) -> None:
                self._inner.multi()

            def zremrangebyscore(self, *args: Any, **kwargs: Any) -> Any:
                return self._inner.zremrangebyscore(*args, **kwargs)

            def zadd(self, *args: Any, **kwargs: Any) -> Any:
                return self._inner.zadd(*args, **kwargs)

            def pexpire(self, *args: Any, **kwargs: Any) -> Any:
                return self._inner.pexpire(*args, **kwargs)

            async def execute(self) -> Any:
                return await self._inner.execute()

        class _SingleFlightRedis:
            def __init__(self, inner: Redis) -> None:
                self._inner = inner
                self.pipeline_calls = 0

            def pipeline(self, *, transaction: bool = True) -> _GatedPipeline:
                self.pipeline_calls += 1
                return _GatedPipeline(self._inner.pipeline(transaction=transaction))

        sf_clock = _FakeClock(initial=1_700_000_000.0)
        sf_redis = _SingleFlightRedis(backing_redis)
        sf_limiter = RedisSlidingWindowRateLimiter(
            client=cast(Redis, sf_redis),
            limit_rpm=5,
            cooldown_seconds=30.0,
            initial_circuit_open=True,
            clock=sf_clock,
        )
        assert sf_limiter.is_circuit_open is True
        sf_clock.advance(30.5)

        probe_task = asyncio.create_task(sf_limiter.check("203.0.113.90"))
        await probe_entered.wait()
        assert sf_redis.pipeline_calls == 1

        # Concurrent callers bypass Redis immediately via fallback while probe #1 is in flight.
        concurrent_results = await asyncio.gather(
            sf_limiter.check("203.0.113.91"),
            sf_limiter.check("203.0.113.92"),
            sf_limiter.check("203.0.113.93"),
        )
        assert concurrent_results == [(True, 0), (True, 0), (True, 0)]
        assert sf_redis.pipeline_calls == 1  # Zero thundering-herd calls!

        release_probe.set()
        assert await probe_task == (True, 0)
        assert sf_limiter.is_circuit_open is False
        assert sf_limiter.is_degraded is False
    finally:
        await backing_redis.aclose()


async def test_watch_error_contention_xff_multi_header_and_config_boundaries(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """T3.1 — Jittered WatchError backoff, per-key fallback, multi-XFF, and config validation."""
    clock = _FakeClock(initial=1_700_000_000.0)
    backing_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)

    class _WatchContentionPipeline:
        def __init__(self, inner_pipe: Any, state: dict[str, int]) -> None:
            self._inner = inner_pipe
            self._state = state

        async def __aenter__(self) -> _WatchContentionPipeline:
            await self._inner.__aenter__()
            return self

        async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
            return await self._inner.__aexit__(exc_type, exc, tb)

        async def watch(self, *names: str) -> Any:
            return await self._inner.watch(*names)

        async def unwatch(self) -> Any:
            return await self._inner.unwatch()

        async def zcount(self, *args: Any, **kwargs: Any) -> Any:
            return await self._inner.zcount(*args, **kwargs)

        async def zrangebyscore(self, *args: Any, **kwargs: Any) -> Any:
            return await self._inner.zrangebyscore(*args, **kwargs)

        def multi(self) -> None:
            self._inner.multi()

        def zremrangebyscore(self, *args: Any, **kwargs: Any) -> Any:
            return self._inner.zremrangebyscore(*args, **kwargs)

        def zadd(self, *args: Any, **kwargs: Any) -> Any:
            return self._inner.zadd(*args, **kwargs)

        def pexpire(self, *args: Any, **kwargs: Any) -> Any:
            return self._inner.pexpire(*args, **kwargs)

        async def execute(self) -> Any:
            self._state["exec_attempts"] += 1
            if self._state["fail_remaining"] > 0:
                self._state["fail_remaining"] -= 1
                raise WatchError("Watched variable changed.")
            return await self._inner.execute()

    class _ContentionRedis:
        def __init__(self, inner: Redis, fail_remaining: int) -> None:
            self._inner = inner
            self.state = {"fail_remaining": fail_remaining, "exec_attempts": 0}

        def pipeline(self, *, transaction: bool = True) -> _WatchContentionPipeline:
            return _WatchContentionPipeline(
                self._inner.pipeline(transaction=transaction),
                self.state,
            )

    try:
        # 1. Transient WatchError retries with jittered sleep and succeeds without opening circuit.
        recorded_sleeps: list[float] = []

        async def _spy_sleep(delay: float) -> None:
            recorded_sleeps.append(delay)

        transient_redis = _ContentionRedis(backing_redis, fail_remaining=2)
        transient_limiter = RedisSlidingWindowRateLimiter(
            client=cast(Redis, transient_redis),
            limit_rpm=3,
            max_retries=5,
            retry_backoff_base_seconds=0.005,
            clock=clock,
            sleep_fn=_spy_sleep,
        )
        assert await transient_limiter.check("203.0.113.20") == (True, 0)
        assert transient_redis.state["exec_attempts"] == 3
        assert len(recorded_sleeps) == 2
        assert all(0.0 < delay <= 0.05 for delay in recorded_sleeps)
        assert transient_limiter.is_circuit_open is False

        # 2. Persistent WatchError exhausts retries and degrades per-request to memory WITHOUT
        #    opening the container-wide circuit breaker (other IPs still use Redis!).
        exhausted_sleeps: list[float] = []

        async def _spy_sleep_exhausted(delay: float) -> None:
            exhausted_sleeps.append(delay)

        exhausted_redis = _ContentionRedis(backing_redis, fail_remaining=3)
        exhausted_limiter = RedisSlidingWindowRateLimiter(
            client=cast(Redis, exhausted_redis),
            limit_rpm=2,
            max_retries=3,
            cooldown_seconds=30.0,
            clock=clock,
            sleep_fn=_spy_sleep_exhausted,
        )
        with caplog.at_level(logging.WARNING):
            assert await exhausted_limiter.check("203.0.113.21") == (True, 0)
        assert exhausted_redis.state["exec_attempts"] == 3
        assert len(exhausted_sleeps) == 2  # No needless sleep after final failed attempt.
        assert exhausted_limiter.is_circuit_open is False  # Circuit stays CLOSED!
        assert exhausted_limiter.is_degraded is False

        # Subsequent call for another uncontended IP hits Redis normally.
        assert await exhausted_limiter.check("203.0.113.22") == (True, 0)
        assert exhausted_redis.state["exec_attempts"] == 4
    finally:
        await backing_redis.aclose()

    # 3. Multi-header X-Forwarded-For reads ALL headers right-to-left (prevents first-header spoof).
    assert (
        extract_client_ip(
            {
                "headers": [
                    (b"x-forwarded-for", b"1.2.3.4"),
                    (b"x-forwarded-for", b"203.0.113.9, 10.0.0.2"),
                ],
                "client": ("127.0.0.1", 4321),
            },
            trusted_proxies=("127.0.0.1/32", "10.0.0.0/8"),
        )
        == "203.0.113.9"
    )
    assert (
        extract_client_ip(
            {
                "headers": [
                    (b"x-forwarded-for", b"1.2.3.4"),
                    (b"x-forwarded-for", b"198.51.100.77"),
                ],
                "client": ("127.0.0.1", 4321),
            },
            trusted_proxies=("127.0.0.1/32",),
        )
        == "198.51.100.77"
    )

    # 4. Malformed redis_url falls back to plain memory in factory and fails safely in direct ctor.
    malformed_url = "redis://default:malformed-secret@127.0.0.1:badport/0"
    malformed_settings = AppSettings(_env_file=None, redis_url=malformed_url, rate_limit_rpm=5)
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        malformed_fallback = await create_rate_limiter(malformed_settings, ping_timeout_seconds=0.1)
    assert isinstance(malformed_fallback, SlidingWindowRateLimiter)
    assert "malformed-secret" not in caplog.text

    with pytest.raises(ValueError) as bad_url_exc:
        RedisSlidingWindowRateLimiter(redis_url=malformed_url)
    assert "malformed-secret" not in str(bad_url_exc.value)
    assert "***" in str(bad_url_exc.value)

    # 5. Settings validation rejects invalid cooldown_seconds <= 0 and empty key_prefix.
    for bad_cooldown in (0, -1, -0.01, float("nan"), float("inf")):
        with pytest.raises(ValidationError):
            AppSettings(_env_file=None, rate_limit_redis_cooldown_seconds=bad_cooldown)

    for bad_prefix in ("", "   ", "# comment only"):
        with pytest.raises(ValidationError):
            AppSettings(_env_file=None, rate_limit_key_prefix=bad_prefix)

    # 6. Direct constructor validation rejects out-of-range arguments.
    with pytest.raises(ValueError):
        RedisSlidingWindowRateLimiter()
    with pytest.raises(ValueError):
        RedisSlidingWindowRateLimiter(redis_url="redis://localhost:6379/0", limit_rpm=-1)
    with pytest.raises(ValueError):
        RedisSlidingWindowRateLimiter(redis_url="redis://localhost:6379/0", window_seconds=0.0)
    with pytest.raises(ValueError):
        RedisSlidingWindowRateLimiter(redis_url="redis://localhost:6379/0", key_prefix="   ")
    with pytest.raises(ValueError):
        RedisSlidingWindowRateLimiter(redis_url="redis://localhost:6379/0", cooldown_seconds=0.0)
    with pytest.raises(ValueError):
        RedisSlidingWindowRateLimiter(redis_url="redis://localhost:6379/0", max_retries=0)
    with pytest.raises(ValueError):
        RedisSlidingWindowRateLimiter(
            redis_url="redis://localhost:6379/0",
            retry_backoff_base_seconds=-0.01,
        )
    with pytest.raises(ValueError):
        RedisSlidingWindowRateLimiter(
            redis_url="redis://localhost:6379/0",
            operation_timeout_seconds=0.0,
        )


async def test_credential_non_leakage_across_wrappers_logs_and_safe_summary(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """T3.2 — redis://default:super-secret-pass@redis.internal:6379/0 never leaks anywhere."""
    secret_pw = "super-secret-pass"
    secret_url = f"redis://default:{secret_pw}@redis.internal:6379/0"

    settings = AppSettings(
        _env_file=None,
        redis_url=secret_url,
        rate_limit_rpm=5,
        rate_limit_key_prefix="commerce_ai:rl",
        rate_limit_redis_cooldown_seconds=30.0,
        log_json=True,
    )

    # 1. AppSettings.safe_summary(), model_dump(), and repr() scrub password.
    summary = settings.safe_summary()
    assert summary["rate_limit_key_prefix"] == "commerce_ai:rl"
    assert summary["rate_limit_redis_cooldown_seconds"] == 30.0
    assert secret_pw not in json.dumps(summary)
    assert "***" in str(summary["redis_url"])
    assert secret_pw not in repr(settings)
    assert secret_pw not in json.dumps(settings.model_dump(mode="json"))

    # 2. Exception wrappers and structured JSON logs scrub password.
    class _LeakyFailingRedis:
        async def ping(self) -> Any:
            raise RedisConnectionError(
                f"AUTH failed for {secret_url}?password={secret_pw} (password='{secret_pw}')"
            )

        def pipeline(self, *, transaction: bool = True) -> Any:
            raise RedisConnectionError(f"Pipeline error on {secret_url} password={secret_pw}")

    log_stream = io.StringIO()
    configure_logging(settings, stream=log_stream)
    try:
        limiter = RedisSlidingWindowRateLimiter(
            client=cast(Redis, _LeakyFailingRedis()),
            redis_url=secret_url,
            limit_rpm=2,
            cooldown_seconds=30.0,
        )

        with pytest.raises(RuntimeError) as ping_exc:
            await limiter.ping()
        assert secret_pw not in str(ping_exc.value)
        assert "***" in str(ping_exc.value)

        with caplog.at_level(logging.WARNING):
            allowed, retry_after = await limiter.check("203.0.113.55")
        assert (allowed, retry_after) == (True, 0)

        with caplog.at_level(logging.WARNING):
            degraded = await create_rate_limiter(
                settings,
                redis_client=cast(Redis, _LeakyFailingRedis()),
                ping_timeout_seconds=0.1,
            )
        assert isinstance(degraded, RedisSlidingWindowRateLimiter)
        assert degraded.is_degraded is True

        raw_json_logs = log_stream.getvalue()
        assert secret_pw not in raw_json_logs
        assert secret_pw not in caplog.text
        assert "***" in raw_json_logs

        # Every emitted line on the JSON stream parses as valid JSON.
        non_empty_lines = [line for line in raw_json_logs.splitlines() if line.strip()]
        assert len(non_empty_lines) >= 2
        for line in non_empty_lines:
            parsed = json.loads(line)
            assert secret_pw not in json.dumps(parsed)
    finally:
        _restore_logging_handlers()


async def test_f85_rate_limiter_buckets_ipv6_64_and_never_stores_raw_ips() -> None:
    """F-85 — Same-/64 IPv6 addresses collide in 1 rate-limit bucket with zero raw IP keys."""
    clock = _FakeClock(initial=1_700_000_000.0)
    hmac_secret = b"f85-rl-ipv6-bucket-hmac-secret-32b!"

    mem_limiter = SlidingWindowRateLimiter(limit_rpm=2, clock=clock, hmac_key=hmac_secret)
    assert await mem_limiter.check("2001:db8:1:2::1") == (True, 0)
    assert await mem_limiter.check("2001:db8:1:2:ffff::99") == (True, 0)
    blocked_mem, retry_mem = await mem_limiter.check("2001:db8:1:2::42")
    assert blocked_mem is False and retry_mem >= 1
    assert await mem_limiter.check("2001:db8:1:3::1") == (True, 0)
    assert all("2001:db8" not in k for k in mem_limiter._buckets)

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    try:
        redis_limiter = RedisSlidingWindowRateLimiter(
            client=fake_redis,
            limit_rpm=2,
            key_prefix="commerce_ai:staging:rl",
            clock=clock,
            hmac_key=hmac_secret,
        )
        assert await redis_limiter.check("2001:db8:aaaa:bbbb::1") == (True, 0)
        assert await redis_limiter.check("2001:db8:aaaa:bbbb:1234::2") == (True, 0)
        blocked_redis, retry_redis = await redis_limiter.check("2001:db8:aaaa:bbbb::3")
        assert blocked_redis is False and retry_redis >= 1
        assert await redis_limiter.check("2001:db8:aaaa:cccc::1") == (True, 0)

        keys = await fake_redis.keys("*")
        assert len(keys) == 2
        assert all(k.startswith("commerce_ai:staging:rl:") for k in keys)
        assert all("2001:db8" not in k for k in keys)
    finally:
        await fake_redis.aclose()


async def test_f50_rate_limiter_default_timeout_cap_and_deadline_budget() -> None:
    """F-50 — RedisSlidingWindowRateLimiter enforces <=0.25s cap and DeadlineBudget bounds."""
    from commerce_ai.domain.resilience import (
        DeadlineBudget,
        bind_deadline_budget,
        reset_deadline_budget,
    )

    hang_gate = asyncio.Event()

    class _HangingPipeline:
        async def __aenter__(self) -> _HangingPipeline:
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        async def watch(self, *_names: str) -> None:
            await hang_gate.wait()

    class _HangingRedis:
        def __init__(self) -> None:
            self.calls = 0

        def pipeline(self, *, transaction: bool = True) -> _HangingPipeline:
            self.calls += 1
            return _HangingPipeline()

    clock = _FakeClock(initial=1_700_000_000.0)
    hanging = _HangingRedis()
    default_limiter = RedisSlidingWindowRateLimiter(client=cast(Redis, hanging), clock=clock)
    assert default_limiter._operation_timeout_seconds <= 0.25

    # Tight DeadlineBudget (5ms) fast-fails hang, opens breaker, and falls back to memory
    fast_limiter = RedisSlidingWindowRateLimiter(
        client=cast(Redis, hanging),
        limit_rpm=5,
        operation_timeout_seconds=0.25,
        cooldown_seconds=30.0,
        clock=clock,
    )
    tight_budget = DeadlineBudget(total_seconds=0.005)
    tok_tight = bind_deadline_budget(tight_budget)
    try:
        assert await fast_limiter.check("198.51.100.10") == (True, 0)
    finally:
        reset_deadline_budget(tok_tight)
    assert fast_limiter.is_circuit_open is True
    assert hanging.calls == 1

    # Exhausted DeadlineBudget short-circuits in 0ms without touching Redis
    fresh_hanging = _HangingRedis()
    fresh_limiter = RedisSlidingWindowRateLimiter(
        client=cast(Redis, fresh_hanging),
        limit_rpm=5,
        clock=clock,
    )
    expired_budget = DeadlineBudget(total_seconds=0.001, clock=clock)
    clock.advance(1.0)
    tok_exp = bind_deadline_budget(expired_budget)
    try:
        assert await fresh_limiter.check("198.51.100.11") == (True, 0)
    finally:
        reset_deadline_budget(tok_exp)
    assert fresh_hanging.calls == 0
