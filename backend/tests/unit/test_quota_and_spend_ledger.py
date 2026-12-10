"""Unit tests for Group 2: daily quota store, global spend ledger, and hexagonal boundaries."""

from __future__ import annotations

import ast
import logging
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import fakeredis.aioredis
import pytest
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from commerce_ai.adapters.quota import (
    InMemoryDailyQuotaStore,
    InMemorySpendLedger,
    RedisDailyQuotaStore,
    RedisSpendLedger,
    create_quota_store,
    create_spend_ledger,
)
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.ports import DailyQuotaStore, SpendLedger


class _FakeClock:
    def __init__(self, dt: datetime) -> None:
        self.now = dt.timestamp()

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


async def test_daily_quota_stores_enforce_limits_ttl_and_utc_midnight_rollover() -> None:
    """T1.3 — RedisDailyQuotaStore (fakeredis) and InMemoryDailyQuotaStore enforce quotas/TTLs."""
    clock = _FakeClock(datetime(2026, 12, 10, 23, 50, 0, tzinfo=UTC))  # 600s until midnight
    mem_store = InMemoryDailyQuotaStore(clock=clock)
    assert isinstance(mem_store, DailyQuotaStore)

    for idx in range(150):
        res = await mem_store.check_and_increment("session", "sess-1", limit=150)
        assert res.allowed is True
        assert res.current_count == idx + 1
        assert res.retry_after_seconds == 600

    blocked = await mem_store.check_and_increment("session", "sess-1", limit=150)
    assert blocked.allowed is False
    assert blocked.current_count == 150
    assert blocked.retry_after_seconds == 600

    # Distinct identifier & distinct scope stay independent
    ip_res = await mem_store.check_and_increment("ip", "203.0.113.10", limit=500)
    assert ip_res.allowed is True
    assert ip_res.current_count == 1

    # Advance past UTC midnight -> clean rollover
    clock.advance(601.0)
    rolled = await mem_store.check_and_increment("session", "sess-1", limit=150)
    assert rolled.allowed is True
    assert rolled.current_count == 1

    # RedisDailyQuotaStore backed by fakeredis with exact TTL check
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    redis_clock = _FakeClock(datetime(2026, 12, 10, 23, 55, 0, tzinfo=UTC))  # 300s until midnight
    redis_store = RedisDailyQuotaStore(
        client=fake_redis,
        key_prefix="test:quota",
        clock=redis_clock,
    )
    assert isinstance(redis_store, DailyQuotaStore)

    try:
        for idx in range(3):
            ok = await redis_store.check_and_increment("ip", "198.51.100.5", limit=3)
            assert ok.allowed is True
            assert ok.current_count == idx + 1
            assert ok.retry_after_seconds == 300

        ttl = await fake_redis.ttl("test:quota:ip:20261210:198.51.100.5")
        assert 0 < ttl <= 300

        denied = await redis_store.check_and_increment("ip", "198.51.100.5", limit=3)
        assert denied.allowed is False
        assert denied.retry_after_seconds == 300

        # Roll past UTC midnight -> new key, allowed again
        redis_clock.advance(301.0)
        after_midnight = await redis_store.check_and_increment("ip", "198.51.100.5", limit=3)
        assert after_midnight.allowed is True
        assert after_midnight.current_count == 1
    finally:
        await fake_redis.aclose()


async def test_redis_quota_store_fails_open_with_cooldown_and_recovers(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """T1.4 — RedisDailyQuotaStore fails open to InMemoryDailyQuotaStore and recovers."""
    caplog.set_level(logging.WARNING)
    secret_pw = "quota-redis-pass-secret"
    secret_url = f"redis://default:{secret_pw}@redis.internal:6379/0"

    class _TogglePipeline:
        def __init__(self, inner: fakeredis.aioredis.FakeRedis, owner: _ToggleRedis) -> None:
            self._inner_pipe = inner.pipeline(transaction=False)
            self._owner = owner

        async def __aenter__(self) -> _TogglePipeline:
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        def incr(self, key: str) -> Any:
            return self._inner_pipe.incr(key)

        def ttl(self, key: str) -> Any:
            return self._inner_pipe.ttl(key)

        async def execute(self) -> Any:
            if self._owner.fail:
                raise RedisConnectionError(f"dial failed {secret_url} password={secret_pw}")
            return await self._inner_pipe.execute()

    class _ToggleRedis:
        def __init__(self) -> None:
            self.fail = True
            self.inner = fakeredis.aioredis.FakeRedis(decode_responses=True)

        async def ping(self) -> bool:
            if self.fail:
                raise RedisConnectionError(f"ping failed {secret_url}")
            return True

        def pipeline(self, *, transaction: bool = False) -> _TogglePipeline:
            return _TogglePipeline(self.inner, self)

        async def expire(self, key: str, seconds: int) -> Any:
            return await self.inner.expire(key, seconds)

    toggle = _ToggleRedis()
    clock = _FakeClock(datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC))
    store = RedisDailyQuotaStore(
        client=cast(Redis, toggle),
        redis_url=secret_url,
        cooldown_seconds=30.0,
        clock=clock,
    )

    try:
        r1 = await store.check_and_increment("session", "s-open", limit=2)
        assert r1.allowed is True
        assert r1.degraded is True
        assert store.is_circuit_open is True
        assert secret_pw not in caplog.text

        r2 = await store.check_and_increment("session", "s-open", limit=2)
        assert r2.allowed is True
        assert r2.degraded is True

        r3 = await store.check_and_increment("session", "s-open", limit=2)
        assert r3.allowed is False
        assert r3.degraded is True

        # Recover Redis and advance past 30s cooldown -> half-open probe closes breaker
        toggle.fail = False
        clock.advance(31.0)
        recovered = await store.check_and_increment("session", "s-open", limit=2)
        assert recovered.allowed is True
        assert recovered.degraded is False
        assert store.is_circuit_open is False
    finally:
        await toggle.inner.aclose()


async def test_spend_ledgers_accumulate_microdollars_and_enforce_cap() -> None:
    """T1.5 — RedisSpendLedger & InMemorySpendLedger track LLM + Serper USD and hit cap."""
    clock = _FakeClock(datetime(2026, 12, 10, 18, 0, 0, tzinfo=UTC))
    mem_ledger = InMemorySpendLedger(clock=clock)
    assert isinstance(mem_ledger, SpendLedger)

    # Zero cap triggers immediately
    zero_check = await mem_ledger.check_spend_cap(cap_usd=Decimal("0.00"))
    assert zero_check.cap_exceeded is True
    assert zero_check.spend_cap_active is True
    assert zero_check.reason == "spend_cap_exceeded"

    # Incremental micro-dollar spend tracking up to cap
    under = await mem_ledger.check_spend_cap(cap_usd=Decimal("0.001000"))
    assert under.cap_exceeded is False
    assert under.spend_cap_active is False

    await mem_ledger.record_spend(Decimal("0.000500"))  # Serper call
    await mem_ledger.record_spend(Decimal("0.000285"))  # LLM call
    still_under = await mem_ledger.check_spend_cap(cap_usd=Decimal("0.001000"))
    assert still_under.cap_exceeded is False
    assert still_under.current_spend_usd == Decimal("0.000785")

    await mem_ledger.record_spend(Decimal("0.000215"))
    at_cap = await mem_ledger.check_spend_cap(cap_usd=Decimal("0.001000"))
    assert at_cap.cap_exceeded is True
    assert at_cap.spend_cap_active is True
    assert at_cap.reason == "spend_cap_exceeded"
    assert at_cap.current_spend_usd == Decimal("0.001000")

    # UTC midnight rollover resets spend
    clock.advance(6 * 3600 + 5)
    next_day = await mem_ledger.check_spend_cap(cap_usd=Decimal("0.001000"))
    assert next_day.cap_exceeded is False
    assert next_day.current_spend_usd == Decimal("0")

    # RedisSpendLedger with fakeredis
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    redis_clock = _FakeClock(datetime(2026, 12, 10, 23, 0, 0, tzinfo=UTC))
    redis_ledger = RedisSpendLedger(
        client=fake_redis,
        key_prefix="test:spend",
        clock=redis_clock,
    )
    assert isinstance(redis_ledger, SpendLedger)
    try:
        updated = await redis_ledger.record_spend(Decimal("2.500000"))
        assert updated == Decimal("2.500000")
        ttl = await fake_redis.ttl("test:spend:20261210")
        assert 0 < ttl <= 3600

        check_mid = await redis_ledger.check_spend_cap(cap_usd=Decimal("5.00"))
        assert check_mid.cap_exceeded is False
        assert check_mid.current_spend_usd == Decimal("2.500000")

        await redis_ledger.record_spend(Decimal("2.500000"))
        check_hit = await redis_ledger.check_spend_cap(cap_usd=Decimal("5.00"))
        assert check_hit.cap_exceeded is True
        assert check_hit.spend_cap_active is True
        assert check_hit.reason == "spend_cap_exceeded"
    finally:
        await fake_redis.aclose()


async def test_redis_spend_ledger_fails_closed_with_scrubbed_error_alert(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """T1.6 — RedisSpendLedger fails closed with spend_ledger_unavailable + scrubbed ERROR log."""
    caplog.set_level(logging.ERROR)
    secret_pw = "spend-ledger-secret-pw"
    secret_url = f"redis://default:{secret_pw}@redis.internal:6379/0"

    class _DownRedis:
        async def ping(self) -> bool:
            raise RedisConnectionError(f"ping down {secret_url}")

        async def get(self, _key: str) -> str | None:
            raise RedisConnectionError(f"GET down {secret_url} password={secret_pw}")

        def pipeline(self, *, transaction: bool = False) -> Any:
            raise RedisConnectionError(f"PIPE down {secret_url}")

    ledger = RedisSpendLedger(
        client=cast(Redis, _DownRedis()),
        redis_url=secret_url,
    )
    res = await ledger.check_spend_cap(cap_usd=Decimal("5.00"))
    assert res.spend_cap_active is True
    assert res.reason == "spend_ledger_unavailable"
    assert res.degraded is True
    assert any(rec.levelno == logging.ERROR for rec in caplog.records)
    assert secret_pw not in caplog.text

    # record_spend degrades without raising 500
    recorded = await ledger.record_spend(Decimal("0.0005"))
    assert recorded == Decimal("0")
    assert secret_pw not in caplog.text

    # Factory behavior: unset redis_url -> InMemory; configured unreachable -> RedisSpendLedger
    offline_settings = AppSettings(_env_file=None, redis_url=None)
    assert isinstance(await create_quota_store(offline_settings), InMemoryDailyQuotaStore)
    assert isinstance(await create_spend_ledger(offline_settings), InMemorySpendLedger)

    bad_url_settings = AppSettings(_env_file=None, redis_url=secret_url)
    down_ledger = await create_spend_ledger(
        bad_url_settings,
        redis_client=cast(Redis, _DownRedis()),
    )
    assert isinstance(down_ledger, RedisSpendLedger)
    down_check = await down_ledger.check_spend_cap(cap_usd=Decimal("5.00"))
    assert down_check.spend_cap_active is True
    assert down_check.reason == "spend_ledger_unavailable"
    assert secret_pw not in caplog.text


def test_hexagonal_boundary_zero_redis_imports_in_domain_agent_api() -> None:
    """T1.8 — domain/, agent/, and api/ contain zero redis imports (INV-02)."""
    src_root = Path(__file__).resolve().parents[2] / "src" / "commerce_ai"
    for pkg in ("domain", "agent", "api"):
        pkg_dir = src_root / pkg
        py_files = sorted(pkg_dir.rglob("*.py"))
        assert len(py_files) >= 1
        for file_path in py_files:
            tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
            imported: list[str] = []
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported.extend(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module is not None:
                    imported.append(node.module)
            for mod in imported:
                assert mod != "redis" and not mod.startswith("redis."), (
                    f"Forbidden redis import {mod!r} found in {pkg}/{file_path.name}"
                )
