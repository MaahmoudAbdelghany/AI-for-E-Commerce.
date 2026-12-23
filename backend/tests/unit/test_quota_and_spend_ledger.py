"""Unit tests for Group 2: daily quota store, global spend ledger, and hexagonal boundaries."""

from __future__ import annotations

import io
import json
import logging
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import fakeredis.aioredis
import pytest
from pydantic import SecretStr
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from commerce_ai.adapters.observability.logging import configure_logging
from commerce_ai.adapters.quota import (
    FailClosedSpendLedger,
    InMemoryDailyQuotaStore,
    InMemorySpendLedger,
    RedisDailyQuotaStore,
    RedisSpendLedger,
    create_quota_store,
    create_spend_ledger,
)
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.ports import DailyQuotaStore, SpendLedger
from tests.conftest import get_src_imported_modules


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

    # RedisDailyQuotaStore backed by fakeredis with exact TTL check and F-85 HMAC keys
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    redis_clock = _FakeClock(datetime(2026, 12, 10, 23, 55, 0, tzinfo=UTC))  # 300s until midnight
    hmac_secret = b"unit-quota-hmac-secret-key-32-bytes!!"
    redis_store = RedisDailyQuotaStore(
        client=fake_redis,
        key_prefix="test:quota",
        clock=redis_clock,
        hmac_key=hmac_secret,
    )
    assert isinstance(redis_store, DailyQuotaStore)

    try:
        for idx in range(3):
            ok = await redis_store.check_and_increment("ip", "198.51.100.5", limit=3)
            assert ok.allowed is True
            assert ok.current_count == idx + 1
            assert ok.retry_after_seconds == 300

        from commerce_ai.domain.telemetry import hash_client_ip

        expected_ip_hash = hash_client_ip(
            "198.51.100.5",
            hmac_secret,
            namespace="quota_ip",
            day_key="20261210",
        )
        all_keys = await fake_redis.keys("*")
        assert all_keys == [f"test:quota:ip:20261210:{expected_ip_hash}"]
        assert all("198.51.100.5" not in key for key in all_keys)

        ttl = await fake_redis.ttl(f"test:quota:ip:20261210:{expected_ip_hash}")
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
    log_stream = io.StringIO()
    configure_logging(AppSettings(_env_file=None, log_json=True), stream=log_stream)
    try:
        down_ledger = await create_spend_ledger(
            bad_url_settings,
            redis_client=cast(Redis, _DownRedis()),
        )
        assert isinstance(down_ledger, RedisSpendLedger)
        down_check = await down_ledger.check_spend_cap(cap_usd=Decimal("5.00"))
        assert down_check.spend_cap_active is True
        assert down_check.reason == "spend_ledger_unavailable"

        # Structured JSON events emitted with $.event == "spend_ledger_unavailable"
        raw_log = log_stream.getvalue()
        assert secret_pw not in raw_log
        events = [json.loads(line) for line in raw_log.strip().splitlines() if line.strip()]
        assert any(
            evt.get("event") == "spend_ledger_unavailable" and evt.get("level") == "error"
            for evt in events
        )
    finally:
        logging.getLogger().handlers = [
            h
            for h in logging.getLogger().handlers
            if getattr(h, "_commerce_ai_managed", False) is not True
        ]
    assert secret_pw not in caplog.text


async def test_f06_create_spend_ledger_fails_closed_when_redis_unset_in_staging_or_prod() -> None:
    """F-06 / F-09 — Unset redis_url in staging/production returns FailClosedSpendLedger."""
    log_stream = io.StringIO()
    configure_logging(AppSettings(_env_file=None, log_json=True), stream=log_stream)
    try:
        staging_settings = AppSettings(
            _env_file=None,
            app_env="staging",
            session_signing_secret=SecretStr("staging-secret-key-at-least-32-bytes!!"),
            redis_url=None,
        )
        staging_ledger = await create_spend_ledger(staging_settings)
        assert isinstance(staging_ledger, FailClosedSpendLedger)
        assert not isinstance(staging_ledger, InMemorySpendLedger)

        staging_check = await staging_ledger.check_spend_cap(cap_usd=Decimal("5.00"))
        assert staging_check.spend_cap_active is True
        assert staging_check.reason == "spend_ledger_unavailable"
        assert staging_check.degraded is True

        # Recording spend on FailClosedSpendLedger degrades safely and logs spend_record_failed
        recorded = await staging_ledger.record_spend(Decimal("0.0025"))
        assert recorded == Decimal("0")

        # Defense-in-depth for production if AppSettings validator is bypassed via model_construct
        prod_bypass = AppSettings.model_construct(
            app_env="production",
            redis_url=None,
            spend_ledger_key_prefix="commerce_ai:spend",
        )
        prod_ledger = await create_spend_ledger(prod_bypass)
        assert isinstance(prod_ledger, FailClosedSpendLedger)

        events = [
            json.loads(line) for line in log_stream.getvalue().strip().splitlines() if line.strip()
        ]
        unavailable_events = [
            evt
            for evt in events
            if evt.get("event") == "spend_ledger_unavailable" and evt.get("level") == "error"
        ]
        record_failed_events = [
            evt
            for evt in events
            if evt.get("event") == "spend_record_failed" and evt.get("level") == "error"
        ]
        assert len(unavailable_events) >= 3
        assert len(record_failed_events) >= 1
    finally:
        logging.getLogger().handlers = [
            h
            for h in logging.getLogger().handlers
            if getattr(h, "_commerce_ai_managed", False) is not True
        ]


async def test_f09_record_spend_latch_recovery_flush_and_utc_rollover() -> None:
    """F-09 — Failed record_spend buffers micro-dollars, latches fail-closed, flushes, rolls."""
    secret_pw = "f09-latch-redis-secret-pw"
    secret_url = f"redis://default:{secret_pw}@redis.internal:6379/0"
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)

    class _WriteFlakyRedis:
        def __init__(self) -> None:
            self.fail_writes = False
            self.fail_reads = False
            self.write_calls = 0

        async def ping(self) -> bool:
            if self.fail_reads or self.fail_writes:
                raise RedisConnectionError(f"PING down {secret_url}")
            return True

        async def get(self, key: str) -> Any:
            if self.fail_reads:
                raise RedisConnectionError(f"GET down {secret_url} password={secret_pw}")
            return await fake_redis.get(key)

        def pipeline(self, *, transaction: bool = False) -> Any:
            self.write_calls += 1
            if self.fail_writes:
                raise RedisConnectionError(f"PIPE down {secret_url} password={secret_pw}")
            return fake_redis.pipeline(transaction=transaction)

        async def expire(self, key: str, seconds: int) -> Any:
            if self.fail_writes:
                raise RedisConnectionError(f"EXPIRE down {secret_url}")
            return await fake_redis.expire(key, seconds)

    flaky = _WriteFlakyRedis()
    clock = _FakeClock(datetime(2026, 12, 10, 23, 50, 0, tzinfo=UTC))
    ledger = RedisSpendLedger(
        client=cast(Redis, flaky),
        redis_url=secret_url,
        key_prefix="test:f09",
        cooldown_seconds=30.0,
        clock=clock,
    )

    log_stream = io.StringIO()
    configure_logging(AppSettings(_env_file=None, log_json=True), stream=log_stream)
    try:
        # 1. Initial healthy spend: $2.00 recorded in Redis
        total_1 = await ledger.record_spend(Decimal("2.00"))
        assert total_1 == Decimal("2.00")

        # 2. Redis writes fail -> 1st write opens circuit breaker, 2nd buffers with 0 Redis calls
        flaky.fail_writes = True
        assert await ledger.record_spend(Decimal("1.50")) == Decimal("0")
        assert ledger.is_circuit_open is True
        calls_after_open = flaky.write_calls
        assert await ledger.record_spend(Decimal("1.00")) == Decimal("0")
        assert flaky.write_calls == calls_after_open  # Fast-failed while circuit open!
        assert ledger._pending_unrecorded_micro_by_day == {"20261210": 2_500_000}

        # 3. check_spend_cap fast-fails closed during cooldown (0 Redis calls) and also stays
        #    latched when a half-open probe fails to flush after cooldown expiry.
        latched_fast = await ledger.check_spend_cap(cap_usd=Decimal("5.00"))
        assert latched_fast.spend_cap_active is True
        assert latched_fast.cap_exceeded is False
        assert latched_fast.degraded is True
        assert latched_fast.reason == "spend_record_failed"
        assert flaky.write_calls == calls_after_open

        clock.advance(31.0)
        latched_probe = await ledger.check_spend_cap(cap_usd=Decimal("5.00"))
        assert latched_probe.spend_cap_active is True
        assert latched_probe.degraded is True
        assert latched_probe.reason == "spend_record_failed"
        assert flaky.write_calls == calls_after_open + 1
        assert ledger._pending_unrecorded_micro_by_day == {"20261210": 2_500_000}

        # 4. Redis writes recover + cooldown elapses -> half-open probe flushes $2.50 -> $4.50 < $5
        flaky.fail_writes = False
        clock.advance(31.0)
        recovered_under = await ledger.check_spend_cap(cap_usd=Decimal("5.00"))
        assert recovered_under.spend_cap_active is False
        assert recovered_under.cap_exceeded is False
        assert recovered_under.degraded is False
        assert ledger.is_circuit_open is False
        assert recovered_under.current_spend_usd == Decimal("4.500000")
        assert ledger._pending_unrecorded_micro_by_day == {}
        assert await fake_redis.get("test:f09:20261210") == "4500000"
        assert 0 < await fake_redis.ttl("test:f09:20261210") <= 600

        # 5. Another write outage pushing spend over cap -> flush on recovery enforces cap!
        flaky.fail_writes = True
        assert await ledger.record_spend(Decimal("0.60")) == Decimal("0")
        assert ledger._pending_unrecorded_micro_by_day == {"20261210": 600_000}
        flaky.fail_writes = False
        clock.advance(31.0)
        recovered_over = await ledger.check_spend_cap(cap_usd=Decimal("5.00"))
        assert recovered_over.spend_cap_active is True
        assert recovered_over.cap_exceeded is True
        assert recovered_over.degraded is False
        assert recovered_over.reason == "spend_cap_exceeded"
        assert recovered_over.current_spend_usd == Decimal("5.100000")
        assert ledger._pending_unrecorded_micro_by_day == {}

        # 6. Recovery flush via subsequent record_spend also flushes buffered delta + clears latch
        flaky.fail_writes = True
        assert await ledger.record_spend(Decimal("0.20")) == Decimal("0")
        flaky.fail_writes = False
        clock.advance(31.0)
        flushed_by_record = await ledger.record_spend(Decimal("0.30"))
        assert flushed_by_record == Decimal("5.600000")
        assert ledger._pending_unrecorded_micro_by_day == {}

        # 7. UTC day rollover prunes stale prior-day buffered spend and clears the latch
        flaky.fail_writes = True
        assert await ledger.record_spend(Decimal("0.40")) == Decimal("0")
        assert ledger._pending_unrecorded_micro_by_day == {"20261210": 400_000}
        flaky.fail_writes = False
        clock.advance(605.0)  # Crosses into 20261211 UTC (> 30s cooldown as well)
        next_day_check = await ledger.check_spend_cap(cap_usd=Decimal("5.00"))
        assert next_day_check.spend_cap_active is False
        assert next_day_check.degraded is False
        assert next_day_check.current_spend_usd == Decimal("0")
        assert ledger._pending_unrecorded_micro_by_day == {}

        # 8. Verify JSON structured logs: $.event == "spend_record_failed" and zero secret leak
        raw_log = log_stream.getvalue()
        assert secret_pw not in raw_log
        events = [json.loads(line) for line in raw_log.strip().splitlines() if line.strip()]
        record_failed = [
            evt
            for evt in events
            if evt.get("event") == "spend_record_failed" and evt.get("level") == "error"
        ]
        assert len(record_failed) >= 4
        assert any(evt.get("stage") == "record_spend" for evt in record_failed)
        assert any(evt.get("stage") == "check_spend_cap_flush" for evt in record_failed)
    finally:
        await fake_redis.aclose()
        logging.getLogger().handlers = [
            h
            for h in logging.getLogger().handlers
            if getattr(h, "_commerce_ai_managed", False) is not True
        ]


def test_hexagonal_boundary_zero_redis_imports_in_domain_agent_api() -> None:
    """T1.8 — domain/, agent/, and api/ contain zero redis imports (INV-02)."""
    src_root = Path(__file__).resolve().parents[2] / "src" / "commerce_ai"
    for pkg in ("domain", "agent", "api"):
        pkg_dir = src_root / pkg
        py_files = sorted(pkg_dir.rglob("*.py"))
        assert len(py_files) >= 1
        for file_path in py_files:
            for mod in get_src_imported_modules(file_path):
                assert mod != "redis" and not mod.startswith("redis."), (
                    f"Forbidden redis import {mod!r} found in {pkg}/{file_path.name}"
                )


async def test_f85_hmac_ip_ipv6_64_session_quota_keys_and_env_prefix() -> None:
    """F-85 / F-73 — Keyed HMAC (never unsalted SHA-256), IPv6 /64 bucketing, and app_env prefix."""
    import hashlib

    from commerce_ai.domain.telemetry import (
        hash_client_ip,
        hash_quota_session_id,
        normalize_client_ip_bucket,
        pseudonymize_session_id,
    )

    # 1. Pure-stdlib IPv6 /64 + IPv4 normalization
    assert normalize_client_ip_bucket(" 203.0.113.42 ") == "203.0.113.42"
    assert normalize_client_ip_bucket("::ffff:203.0.113.42") == "203.0.113.42"
    assert (
        normalize_client_ip_bucket("2001:db8:abcd:0012::1")
        == normalize_client_ip_bucket("2001:db8:abcd:12:ffff:ffff:ffff:fffe")
        == "2001:db8:abcd:12::/64"
    )
    assert normalize_client_ip_bucket("2001:db8:abcd:13::1") == "2001:db8:abcd:13::/64"
    assert normalize_client_ip_bucket("   ") == "unknown"

    # 2. Domain-separated keyed HMAC (never unsalted SHA-256)
    key = b"f85-test-telemetry-hmac-key-32bytes!"
    other_key = b"f85-other-telemetry-hmac-key-32byte!"
    raw_ip = "203.0.113.42"
    raw_sid = "0123456789abcdef0123456789abcdef"

    ip_rl_hash = hash_client_ip(raw_ip, key, namespace="rl")
    ip_quota_hash = hash_client_ip(raw_ip, key, namespace="quota_ip", day_key="20261222")
    ip_quota_next_day = hash_client_ip(raw_ip, key, namespace="quota_ip", day_key="20261223")
    sid_quota_hash = hash_quota_session_id(raw_sid, key)
    sid_tel_hash = pseudonymize_session_id(raw_sid, key=key)

    assert len(ip_rl_hash) == len(ip_quota_hash) == len(sid_quota_hash) == 32
    assert ip_rl_hash != hashlib.sha256(raw_ip.encode()).hexdigest()[:32]
    assert ip_quota_hash != hashlib.sha256(raw_ip.encode()).hexdigest()[:32]
    assert sid_quota_hash != hashlib.sha256(raw_sid.encode()).hexdigest()[:32]
    assert ip_rl_hash != ip_quota_hash != ip_quota_next_day
    assert sid_quota_hash != sid_tel_hash
    assert hash_client_ip(raw_ip, other_key, namespace="rl") != ip_rl_hash
    assert hash_client_ip("2001:db8:abcd:12::1", key) == hash_client_ip(
        "2001:db8:abcd:12:9999::2", key
    )

    # 3. Same-/64 IPv6 addresses collide in 1 quota bucket & zero raw IP/sid in memory or Redis
    clock = _FakeClock(datetime(2026, 12, 22, 12, 0, 0, tzinfo=UTC))
    mem_store = InMemoryDailyQuotaStore(clock=clock, hmac_key=key)
    assert (await mem_store.check_and_increment("ip", "2001:db8:abcd:12::1", limit=2)).allowed
    assert (
        await mem_store.check_and_increment("ip", "2001:db8:abcd:12:ffff::99", limit=2)
    ).current_count == 2
    assert not (await mem_store.check_and_increment("ip", "2001:db8:abcd:12::77", limit=2)).allowed
    assert (await mem_store.check_and_increment("ip", "2001:db8:abcd:13::1", limit=2)).allowed
    assert (await mem_store.check_and_increment("session", raw_sid, limit=5)).allowed

    mem_keys_serialized = repr(list(mem_store._counts.keys()))
    assert "2001:db8" not in mem_keys_serialized
    assert raw_sid not in mem_keys_serialized

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    try:
        staging_settings = AppSettings(
            _env_file=None,
            app_env="staging",
            session_signing_secret=SecretStr("staging-f85-signing-secret-32bytes!!"),
            redis_url="redis://localhost:6379/0",
        )
        redis_quota = await create_quota_store(
            staging_settings,
            redis_client=fake_redis,
            clock=clock,
        )
        assert isinstance(redis_quota, RedisDailyQuotaStore)
        r1 = await redis_quota.check_and_increment("ip", "2001:db8:cafe:1::a", limit=2)
        r2 = await redis_quota.check_and_increment("ip", "2001:db8:cafe:1:dead::b", limit=2)
        r3 = await redis_quota.check_and_increment("ip", "2001:db8:cafe:1::c", limit=2)
        s1 = await redis_quota.check_and_increment("session", raw_sid, limit=2)
        assert r1.allowed and r2.allowed and r2.current_count == 2
        assert not r3.allowed
        assert s1.allowed

        redis_keys = await fake_redis.keys("*")
        assert len(redis_keys) == 2
        assert all(k.startswith("commerce_ai:staging:quota:") for k in redis_keys)
        assert all("2001:db8" not in k and raw_sid not in k for k in redis_keys)
    finally:
        await fake_redis.aclose()


async def test_f50_f73_redis_quota_and_spend_circuit_breaker_deadline_cap_and_env_prefix() -> None:
    """F-50 / F-73 — <=0.25s timeout cap, DeadlineBudget short-circuit, CB recovery, env prefix."""
    import asyncio

    from commerce_ai.adapters.cache.redis_store import DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS
    from commerce_ai.domain.resilience import (
        DeadlineBudget,
        bind_deadline_budget,
        reset_deadline_budget,
    )

    assert DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS <= 0.25

    hang_gate = asyncio.Event()

    class _HangingPipeline:
        async def __aenter__(self) -> _HangingPipeline:
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        def incr(self, _key: str) -> None:
            return None

        def incrby(self, _key: str, _delta: int) -> None:
            return None

        def ttl(self, _key: str) -> None:
            return None

        async def execute(self) -> Any:
            await hang_gate.wait()
            return [1, 60]

    class _HangingRedis:
        def __init__(self) -> None:
            self.calls = 0

        async def ping(self) -> bool:
            self.calls += 1
            await hang_gate.wait()
            return True

        async def get(self, _key: str) -> str | None:
            self.calls += 1
            await hang_gate.wait()
            return None

        def pipeline(self, *, transaction: bool = False) -> _HangingPipeline:
            self.calls += 1
            return _HangingPipeline()

    clock = _FakeClock(datetime(2026, 12, 22, 12, 0, 0, tzinfo=UTC))
    hanging_quota_redis = _HangingRedis()
    quota_store = RedisDailyQuotaStore(
        client=cast(Redis, hanging_quota_redis),
        operation_timeout_seconds=0.005,
        cooldown_seconds=30.0,
        clock=clock,
    )
    # 1. Hanging Redis fast-fails in <=5ms, trips CB, and 2nd call hits 0 Redis calls
    q1 = await quota_store.check_and_increment("ip", "198.51.100.1", limit=10)
    assert q1.allowed is True
    assert q1.degraded is True
    assert quota_store.is_circuit_open is True
    assert hanging_quota_redis.calls == 1

    q2 = await quota_store.check_and_increment("ip", "198.51.100.1", limit=10)
    assert q2.allowed is True
    assert q2.degraded is True
    assert hanging_quota_redis.calls == 1

    # 2. Exhausted DeadlineBudget short-circuits in 0ms without touching Redis
    fresh_quota_redis = _HangingRedis()
    fresh_quota = RedisDailyQuotaStore(
        client=cast(Redis, fresh_quota_redis),
        clock=clock,
    )
    assert fresh_quota.operation_timeout_seconds <= 0.25
    expired_budget = DeadlineBudget(total_seconds=0.001, clock=clock)
    clock.advance(1.0)
    token_q = bind_deadline_budget(expired_budget)
    try:
        q_expired = await fresh_quota.check_and_increment("ip", "198.51.100.2", limit=10)
    finally:
        reset_deadline_budget(token_q)
    assert q_expired.allowed is True
    assert q_expired.degraded is True
    assert fresh_quota_redis.calls == 0

    # 3. RedisSpendLedger fast-fails closed on hang & respects DeadlineBudget exhaustion
    hanging_spend_redis = _HangingRedis()
    spend_ledger = RedisSpendLedger(
        client=cast(Redis, hanging_spend_redis),
        operation_timeout_seconds=0.005,
        cooldown_seconds=30.0,
        clock=clock,
    )
    s1 = await spend_ledger.check_spend_cap(cap_usd=Decimal("5.00"))
    assert s1.spend_cap_active is True
    assert s1.degraded is True
    assert s1.reason == "spend_ledger_unavailable"
    assert spend_ledger.is_circuit_open is True
    assert hanging_spend_redis.calls == 1

    s2 = await spend_ledger.check_spend_cap(cap_usd=Decimal("5.00"))
    assert s2.spend_cap_active is True
    assert s2.degraded is True
    assert hanging_spend_redis.calls == 1  # Fast-failed with 0 Redis calls!

    fresh_spend_redis = _HangingRedis()
    fresh_spend = RedisSpendLedger(client=cast(Redis, fresh_spend_redis), clock=clock)
    assert fresh_spend.operation_timeout_seconds <= 0.25
    token_s = bind_deadline_budget(expired_budget)
    try:
        s_expired = await fresh_spend.check_spend_cap(cap_usd=Decimal("5.00"))
    finally:
        reset_deadline_budget(token_s)
    assert s_expired.spend_cap_active is True
    assert s_expired.reason == "spend_ledger_unavailable"
    assert fresh_spend_redis.calls == 0

    # 4. Factories cap timeouts to <=0.25s, prefix spend/quota keys with app_env, and
    #    open spend CB on startup ping failure with automatic recovery probing after cooldown.
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)

    class _ToggleStartupSpendRedis:
        def __init__(self) -> None:
            self.available = False
            self.get_calls = 0

        async def ping(self) -> bool:
            if not self.available:
                raise RedisConnectionError("startup down")
            return True

        async def get(self, key: str) -> Any:
            self.get_calls += 1
            if not self.available:
                raise RedisConnectionError("down")
            return await fake_redis.get(key)

        def pipeline(self, *, transaction: bool = False) -> Any:
            return fake_redis.pipeline(transaction=transaction)

        async def expire(self, key: str, seconds: int) -> Any:
            return await fake_redis.expire(key, seconds)

    toggle = _ToggleStartupSpendRedis()
    staging_settings = AppSettings(
        _env_file=None,
        app_env="staging",
        session_signing_secret=SecretStr("staging-f50-signing-secret-32bytes!!"),
        redis_url="redis://localhost:6379/0",
    )
    try:
        ledger_boot_down = await create_spend_ledger(
            staging_settings,
            redis_client=cast(Redis, toggle),
            operation_timeout_seconds=1.0,  # Must be capped to <= 0.25s!
            clock=clock,
        )
        assert isinstance(ledger_boot_down, RedisSpendLedger)
        assert ledger_boot_down.key_prefix == "commerce_ai:staging:spend"
        assert ledger_boot_down.operation_timeout_seconds <= 0.25
        assert ledger_boot_down.is_circuit_open is True

        # During cooldown, fast-fails closed with 0 Redis calls
        during_cd = await ledger_boot_down.check_spend_cap(cap_usd=Decimal("5.00"))
        assert during_cd.spend_cap_active is True
        assert toggle.get_calls == 0

        # Redis recovers + cooldown elapses -> half-open probe succeeds and closes circuit
        toggle.available = True
        clock.advance(31.0)
        recovered = await ledger_boot_down.check_spend_cap(cap_usd=Decimal("5.00"))
        assert recovered.spend_cap_active is False
        assert recovered.degraded is False
        assert ledger_boot_down.is_circuit_open is False
        assert toggle.get_calls == 1
        await ledger_boot_down.record_spend(Decimal("0.25"))
        spend_keys = await fake_redis.keys("*")
        assert len(spend_keys) == 1
        assert spend_keys[0].startswith("commerce_ai:staging:spend:")
    finally:
        await fake_redis.aclose()


async def test_f64_in_memory_daily_quota_o1_day_bucketed_cleanup_and_lru_bound() -> None:
    """F-64 — InMemoryDailyQuotaStore uses O(1) day-change rollover (no per-call O(N) scan)."""
    clock = _FakeClock(datetime(2026, 12, 22, 23, 59, 50, tzinfo=UTC))
    store = InMemoryDailyQuotaStore(max_entries=500, clock=clock)

    # Populate 250 distinct keys on day 20261222
    for idx in range(250):
        res = await store.check_and_increment("ip", f"198.51.100.{idx % 250}", limit=10)
        assert res.allowed is True
    assert store._active_day == "20261222"
    assert len(store._counts) == 250

    # Inject a sentinel entry on the same day to prove _prune_old_days_locked returns O(1)
    # without scanning or deleting anything while active_day is unchanged.
    sentinel_key = ("ip", "19990101", "sentinel")
    store._counts[sentinel_key] = 1
    store._prune_old_days_locked("20261222")
    assert sentinel_key in store._counts
    assert len(store._counts) == 251

    # Advance past UTC midnight -> single O(1) rollover clears the entire prior-day bucket
    clock.advance(15.0)
    next_day = await store.check_and_increment("ip", "198.51.100.1", limit=10)
    assert next_day.allowed is True
    assert next_day.current_count == 1
    assert store._active_day == "20261223"
    assert sentinel_key not in store._counts
    assert len(store._counts) == 1

    # Bounded LRU eviction still caps total entries at max_entries
    bounded = InMemoryDailyQuotaStore(max_entries=3, clock=clock)
    for idx in range(5):
        await bounded.check_and_increment("session", f"sess-{idx}", limit=10)
    assert len(bounded._counts) == 3
