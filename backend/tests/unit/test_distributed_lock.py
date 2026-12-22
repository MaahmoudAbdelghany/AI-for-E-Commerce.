"""Offline unit & edge-case tests for DistributedLock port, adapters, and factory (Feature 6.3)."""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path
from typing import Any, cast

import fakeredis.aioredis
import pytest
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from commerce_ai.adapters.catalog.cached_provider import CachedCatalogProvider
from commerce_ai.adapters.catalog.factory import create_catalog_provider
from commerce_ai.adapters.lock import (
    InMemoryDistributedLock,
    RedisDistributedLock,
    create_distributed_lock,
)
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain import DistributedLockError, DomainError
from commerce_ai.domain.ports import DistributedLock
from commerce_ai.domain.resilience import (
    DeadlineBudget,
    bind_deadline_budget,
    reset_deadline_budget,
)

BACKEND_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = BACKEND_DIR / "src" / "commerce_ai"


class _FakeMonotonicClock:
    def __init__(self, initial: float = 100.0) -> None:
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_t1_1_distributed_lock_port_error_and_vendor_free_domain() -> None:
    """T1.1 — DistributedLock Protocol, DistributedLockError, and vendor-free domain AST."""
    assert issubclass(DistributedLockError, DomainError)
    err = DistributedLockError("lock failed")
    assert "lock failed" in str(err)

    class _DummyLock:
        async def acquire(self, key: str, *, ttl_ms: int) -> str | None:
            return "tok"

        async def release(self, key: str, token: str) -> bool:
            return True

        async def aclose(self) -> None:
            return None

    assert isinstance(_DummyLock(), DistributedLock)
    assert isinstance(InMemoryDistributedLock(), DistributedLock)

    forbidden = {"redis", "httpx", "boto3", "langfuse", "serper", "structlog", "fastapi"}
    for domain_file in (SRC_DIR / "domain" / "ports.py", SRC_DIR / "domain" / "errors.py"):
        tree = ast.parse(domain_file.read_text(encoding="utf-8"), filename=str(domain_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    assert top not in forbidden, f"{domain_file} imports forbidden {alias.name}"
                    assert not alias.name.startswith("commerce_ai.adapters")
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".")[0]
                assert top not in forbidden, f"{domain_file} imports forbidden {node.module}"
                assert not node.module.startswith("commerce_ai.adapters")


async def test_t1_2_in_memory_distributed_lock_nx_px_and_token_release() -> None:
    """T1.2 — InMemoryDistributedLock enforces NX, PX TTL expiry, and owner-token release."""
    clock = _FakeMonotonicClock(initial=1000.0)
    lock = InMemoryDistributedLock(clock=clock)
    assert isinstance(lock, DistributedLock)

    # First acquisition succeeds with random token; concurrent acquisition returns None.
    token_1 = await lock.acquire("l1:1:eg:both:ar:anker", ttl_ms=3000)
    assert token_1 is not None and len(token_1) >= 16
    assert await lock.acquire("l1:1:eg:both:ar:anker", ttl_ms=3000) is None

    # Distinct key can be acquired independently.
    other_token = await lock.acquire("l1:1:sa:both:en:iphone", ttl_ms=3000)
    assert other_token is not None and other_token != token_1

    # Wrong token cannot release key.
    assert await lock.release("l1:1:eg:both:ar:anker", "wrong-token") is False
    assert await lock.acquire("l1:1:eg:both:ar:anker", ttl_ms=3000) is None

    # Correct token releases key so next caller can acquire immediately.
    assert await lock.release("l1:1:eg:both:ar:anker", token_1) is True
    assert await lock.release("l1:1:eg:both:ar:anker", token_1) is False

    token_2 = await lock.acquire("l1:1:eg:both:ar:anker", ttl_ms=1000)
    assert token_2 is not None and token_2 != token_1

    # Before TTL expiry, lock stays held; after TTL expiry, new owner can acquire and old token
    # cannot delete the new owner's lock.
    clock.advance(0.999)
    assert await lock.acquire("l1:1:eg:both:ar:anker", ttl_ms=1000) is None
    clock.advance(0.002)
    token_3 = await lock.acquire("l1:1:eg:both:ar:anker", ttl_ms=1000)
    assert token_3 is not None and token_3 != token_2
    assert await lock.release("l1:1:eg:both:ar:anker", token_2) is False
    assert await lock.release("l1:1:eg:both:ar:anker", token_3) is True

    await lock.aclose()


async def test_t1_3_and_t3_1_redis_distributed_lock_nx_px_and_watch_release() -> None:
    """T1.3 & T3.1 — RedisDistributedLock SET NX PX & token-safe WATCH/MULTI/EXEC release."""
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    lock_a = RedisDistributedLock(client=fake_redis, key_prefix="commerce_ai:lock:catalog")
    lock_b = RedisDistributedLock(client=fake_redis, key_prefix="commerce_ai:lock:catalog")
    assert isinstance(lock_a, DistributedLock)

    try:
        l1_key = "l1:1:eg:both:ar:سماعه-انكر"
        expected_redis_key = f"commerce_ai:lock:catalog:{l1_key}"

        token_a = await lock_a.acquire(l1_key, ttl_ms=3000)
        assert token_a is not None
        assert await fake_redis.get(expected_redis_key) == token_a
        pttl = await fake_redis.pttl(expected_redis_key)
        assert 0 < pttl <= 3000

        # Lock is held -> second caller gets None.
        assert await lock_b.acquire(l1_key, ttl_ms=3000) is None

        # Wrong token release returns False and preserves lock.
        assert await lock_b.release(l1_key, "forged-token") is False
        assert await fake_redis.get(expected_redis_key) == token_a

        # Already-prefixed key does not double-prefix.
        assert await lock_b.acquire(expected_redis_key, ttl_ms=3000) is None

        # T3.1: Simulate expired holder lock overwritten by new owner (lock_b).
        await fake_redis.delete(expected_redis_key)
        token_b = await lock_b.acquire(l1_key, ttl_ms=3000)
        assert token_b is not None and token_b != token_a

        # Original holder's release(token_a) must return False and keep token_b intact!
        assert await lock_a.release(l1_key, token_a) is False
        assert await fake_redis.get(expected_redis_key) == token_b

        # New holder releases cleanly.
        assert await lock_b.release(l1_key, token_b) is True
        assert await fake_redis.get(expected_redis_key) is None
    finally:
        await lock_a.aclose()
        await lock_b.aclose()
        await fake_redis.aclose()


async def test_t1_4_and_t3_2_redis_lock_timeout_budget_sanitization_and_circuit() -> None:
    """T1.4 & T3.2 — Bounds timeout by DeadlineBudget, scrubs secrets, opens/probes circuit."""
    clock = _FakeMonotonicClock(initial=500.0)
    secret_pw = "lock-secret-99"
    secret_url = f"redis://default:{secret_pw}@redis.internal:6379/0"

    class _ControllableFakeRedis:
        def __init__(self) -> None:
            self.set_calls = 0
            self.pipeline_calls = 0
            self.mode: str = "ok"
            self.delay_seconds: float = 0.0
            self.store: dict[str, str] = {}

        async def set(self, key: str, value: str, *, nx: bool = False, px: int = 0) -> bool:
            self.set_calls += 1
            if self.delay_seconds > 0:
                await asyncio.sleep(self.delay_seconds)
            if self.mode == "error":
                raise RedisConnectionError(
                    f"connection refused to {secret_url}?password={secret_pw}"
                )
            if nx and key in self.store:
                return False
            self.store[key] = value
            return True

        def pipeline(self, *, transaction: bool = True) -> Any:
            self.pipeline_calls += 1
            raise RedisConnectionError(f"pipeline error password={secret_pw} at {secret_url}")

        async def aclose(self) -> None:
            return None

    fake_client = _ControllableFakeRedis()
    lock = RedisDistributedLock(
        client=cast(Redis, fake_client),
        redis_url=secret_url,
        key_prefix="commerce_ai:lock:catalog",
        operation_timeout_seconds=0.25,
        cooldown_seconds=30.0,
        clock=clock,
    )

    # 1. Timeout capped by DeadlineBudget.remaining() (< operation_timeout_seconds).
    fake_client.delay_seconds = 0.20
    tight_budget = DeadlineBudget(0.03, clock=clock)
    ctx_token = bind_deadline_budget(tight_budget)
    try:
        with pytest.raises(DistributedLockError) as timeout_exc:
            await lock.acquire("l1:1:eg:item", ttl_ms=3000)
    finally:
        reset_deadline_budget(ctx_token)
    assert fake_client.set_calls == 1
    assert lock.is_circuit_open is True
    assert lock.is_degraded is True
    assert secret_pw not in str(timeout_exc.value)

    # 2. While circuit is open, calls fail immediately without touching Redis.
    calls_before_cooldown = fake_client.set_calls
    with pytest.raises(DistributedLockError, match="circuit open"):
        await lock.acquire("l1:1:eg:item", ttl_ms=3000)
    assert fake_client.set_calls == calls_before_cooldown

    # 3. After cooldown elapses, half-open probe fires once and recovers on success.
    fake_client.delay_seconds = 0.0
    fake_client.mode = "ok"
    clock.advance(30.1)
    recovered_token = await lock.acquire("l1:1:eg:item", ttl_ms=3000)
    assert recovered_token is not None
    assert fake_client.set_calls == calls_before_cooldown + 1
    assert lock.is_circuit_open is False
    assert lock.is_degraded is False

    # 4. Connection error with embedded secret credentials scrubs password and opens circuit.
    fake_client.mode = "error"
    with pytest.raises(DistributedLockError) as conn_exc:
        await lock.acquire("l1:1:eg:item2", ttl_ms=3000)
    err_msg = str(conn_exc.value)
    assert secret_pw not in err_msg
    assert "***" in err_msg
    assert lock.is_circuit_open is True

    # 5. Release failure also wraps in scrubbed DistributedLockError and opens circuit.
    clock.advance(30.1)
    with pytest.raises(DistributedLockError) as rel_exc:
        await lock.release("l1:1:eg:item", recovered_token)
    assert secret_pw not in str(rel_exc.value)
    assert "***" in str(rel_exc.value)
    assert lock.is_circuit_open is True

    # 6. Already-exhausted DeadlineBudget skips Redis without touching client or circuit.
    clock.advance(30.1)
    lock._circuit_open_until = None
    calls_before_exhausted = fake_client.set_calls
    exhausted_budget = DeadlineBudget(1.0, clock=clock)
    clock.advance(1.5)
    exhausted_token = bind_deadline_budget(exhausted_budget)
    try:
        with pytest.raises(DistributedLockError, match="deadline budget exhausted"):
            await lock.acquire("l1:1:eg:item3", ttl_ms=3000)
    finally:
        reset_deadline_budget(exhausted_token)
    assert fake_client.set_calls == calls_before_exhausted
    assert lock.is_circuit_open is False


async def test_t1_5_factories_lock_resolution_and_shared_client_ownership() -> None:
    """T1.5 — create_distributed_lock & create_catalog_provider forwarding and non-owning close."""
    from commerce_ai.adapters.cache.memory import InMemoryTTLCache

    # Disabled lock -> None
    disabled_settings = AppSettings(_env_file=None, distributed_lock_enabled=False)
    assert create_distributed_lock(disabled_settings) is None

    # No Redis client -> InMemoryDistributedLock
    enabled_settings = AppSettings(
        _env_file=None,
        distributed_lock_enabled=True,
        distributed_lock_ttl_ms=4200,
        distributed_lock_poll_interval_ms=75,
        distributed_lock_operation_timeout_seconds=0.35,
        distributed_lock_key_prefix="custom:lock",
        serper_timeout_seconds=1.25,
    )
    mem_lock = create_distributed_lock(enabled_settings)
    assert isinstance(mem_lock, InMemoryDistributedLock)
    await mem_lock.aclose()

    # Shared Redis client -> RedisDistributedLock that does NOT close the shared client
    class _TrackingRedis:
        def __init__(self, inner: Redis) -> None:
            self._inner = inner
            self.aclose_called = False

        async def set(self, *args: Any, **kwargs: Any) -> Any:
            return await self._inner.set(*args, **kwargs)

        def pipeline(self, *args: Any, **kwargs: Any) -> Any:
            return self._inner.pipeline(*args, **kwargs)

        async def aclose(self) -> None:
            self.aclose_called = True
            await self._inner.aclose()

    backing = fakeredis.aioredis.FakeRedis(decode_responses=True)
    tracked = _TrackingRedis(backing)
    try:
        redis_lock = create_distributed_lock(
            enabled_settings,
            redis_client=cast(Redis, tracked),
        )
        assert isinstance(redis_lock, RedisDistributedLock)
        assert redis_lock.key_prefix == "custom:lock"
        assert redis_lock.operation_timeout_seconds == 0.35
        await redis_lock.aclose()
        assert tracked.aclose_called is False

        provider = create_catalog_provider(
            enabled_settings,
            cache=InMemoryTTLCache(),
            distributed_lock=redis_lock,
        )
        assert isinstance(provider, CachedCatalogProvider)
        assert provider._distributed_lock is redis_lock
        assert provider._lock_ttl_ms == 4200
        assert provider._lock_poll_interval_ms == 75
        assert provider._lock_operation_timeout_seconds == 0.35
        assert provider._lock_key_prefix == "custom:lock"
        # F-53: waiter_fetch_reserve_seconds is decoupled and capped at <= 1.2s
        assert provider._waiter_fetch_reserve_seconds == 1.2
        assert provider._fetch_budget_seconds == enabled_settings.request_deadline_seconds

        # Higher serper_timeout_seconds (2.2s) stays decoupled at 1.2s; smaller (0.9s) stays 0.9s.
        wide_settings = AppSettings(
            _env_file=None,
            serper_timeout_seconds=2.2,
            request_deadline_seconds=3.0,
        )
        wide_provider = create_catalog_provider(wide_settings, cache=InMemoryTTLCache())
        assert isinstance(wide_provider, CachedCatalogProvider)
        assert wide_provider._waiter_fetch_reserve_seconds == 1.2
        assert wide_provider._fetch_budget_seconds == 3.0

        tight_settings = AppSettings(
            _env_file=None,
            serper_timeout_seconds=0.9,
            request_deadline_seconds=3.0,
        )
        tight_provider = create_catalog_provider(tight_settings, cache=InMemoryTTLCache())
        assert isinstance(tight_provider, CachedCatalogProvider)
        assert tight_provider._waiter_fetch_reserve_seconds == 0.9
    finally:
        await backing.aclose()


async def test_f53_redis_lock_release_executes_when_deadline_budget_exhausted() -> None:
    """F-53 — RedisDistributedLock.release() ignores exhausted DeadlineBudget; acquire() skips."""
    clock = _FakeMonotonicClock(initial=200.0)
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    lock = RedisDistributedLock(
        client=fake_redis,
        key_prefix="commerce_ai:lock:catalog",
        operation_timeout_seconds=0.25,
        clock=clock,
    )
    try:
        key = "l1:1:eg:both:en:anker"
        redis_key = f"commerce_ai:lock:catalog:{key}"
        token = await lock.acquire(key, ttl_ms=3000)
        assert token is not None
        assert await fake_redis.get(redis_key) == token

        # Exhaust DeadlineBudget completely (remaining == 0.0).
        exhausted = DeadlineBudget(1.0, clock=clock)
        clock.advance(2.0)
        assert exhausted.remaining() == 0.0

        ctx_token = bind_deadline_budget(exhausted)
        try:
            # acquire() STILL respects exhausted budget and fails fast.
            with pytest.raises(DistributedLockError, match="deadline budget exhausted"):
                await lock.acquire("l1:1:eg:both:en:other", ttl_ms=3000)

            # release() MUST still execute with independent timeout and delete the Redis key!
            released = await lock.release(key, token)
            assert released is True
        finally:
            reset_deadline_budget(ctx_token)

        assert await fake_redis.get(redis_key) is None
    finally:
        await lock.aclose()
        await fake_redis.aclose()


async def test_f64_in_memory_distributed_lock_prunes_expired_and_enforces_max_entries() -> None:
    """F-64 — InMemoryDistributedLock prunes expired unreleased entries and caps max_entries."""
    with pytest.raises(ValueError, match="max_entries"):
        InMemoryDistributedLock(max_entries=0)

    clock = _FakeMonotonicClock(initial=100.0)
    lock = InMemoryDistributedLock(clock=clock, max_entries=3)
    assert lock.max_entries == 3

    # Acquire 3 keys and let them expire without ever calling release().
    for idx in range(3):
        tok = await lock.acquire(f"expired-{idx}", ttl_ms=1000)
        assert tok is not None
    assert len(lock._entries) == 3

    # Advance past expiry and acquire 1 new key -> all 3 expired entries pruned automatically.
    clock.advance(1.5)
    fresh_tok = await lock.acquire("fresh-key", ttl_ms=5000)
    assert fresh_tok is not None
    assert list(lock._entries.keys()) == ["fresh-key"]

    # Fill beyond max_entries with live keys -> cap is strictly enforced (never > max_entries).
    for idx in range(5):
        tok = await lock.acquire(f"live-{idx}", ttl_ms=5000)
        assert tok is not None
        assert len(lock._entries) <= 3

    await lock.aclose()
    assert lock._entries == {}
