"""Comprehensive Phase 6 offline end-to-end integration tests (PI.1 Scenarios 1-6)."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import fakeredis.aioredis
import httpx
import pytest
from httpx import ASGITransport
from pydantic import SecretStr

from commerce_ai.adapters.cache.memory import InMemoryTTLCache
from commerce_ai.adapters.cache.redis_store import RedisCacheStore
from commerce_ai.adapters.catalog.cached_provider import CachedCatalogProvider
from commerce_ai.adapters.catalog.seed_provider import SeedCatalogProvider
from commerce_ai.adapters.llm.fake import FakeLLMClient
from commerce_ai.adapters.lock import InMemoryDistributedLock, RedisDistributedLock
from commerce_ai.adapters.quota import InMemorySpendLedger
from commerce_ai.api.feedback import hash_session_id
from commerce_ai.api.schemas import (
    ChatResponse,
    ErrorResponse,
    FeedbackResponse,
    SearchResponse,
    StreamIntentEvent,
    StreamOffersEvent,
    StreamSummaryEvent,
)
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.models import (
    CatalogSearchResult,
    CatalogSourceMode,
    CountryCode,
    CurrencyCode,
    FeedbackRating,
    FeedbackRecord,
    SearchIntent,
    SearchTraceRecord,
    SpendCheckResult,
    TurnAction,
    TurnStatus,
    TurnTraceRecord,
)
from commerce_ai.domain.ports import CacheStore, CatalogProvider, DistributedLock, SpendLedger
from commerce_ai.main import create_app


class _ManualClock:
    def __init__(self, start: float = 10_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class _CountingCatalogProvider:
    """CatalogProvider spy counting upstream calls and optionally tagging LIVE provenance."""

    def __init__(
        self,
        inner: CatalogProvider,
        *,
        source_mode: CatalogSourceMode | None = None,
    ) -> None:
        self._inner = inner
        self._source_mode = source_mode
        self.calls: int = 0

    async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
        self.calls += 1
        result = await self._inner.search_offers(intent)
        if self._source_mode is not None:
            return result.model_copy(
                update={
                    "source_mode": self._source_mode,
                    "billable_credits": 1 if self._source_mode == CatalogSourceMode.LIVE else 0,
                }
            )
        return result


class _RecordingCacheStore:
    """CacheStore wrapper recording every set(key, ttl_seconds) invocation."""

    def __init__(self, inner: CacheStore) -> None:
        self._inner = inner
        self.set_calls: list[tuple[str, int]] = []

    async def get(self, key: str) -> str | None:
        return await self._inner.get(key)

    async def set(self, key: str, value: str, ttl_seconds: int) -> None:
        self.set_calls.append((key, ttl_seconds))
        await self._inner.set(key, value, ttl_seconds)

    async def delete(self, key: str) -> None:
        await self._inner.delete(key)


class _SpySpendLedger:
    """SpendLedger spy tracking check_spend_cap and record_spend invocations."""

    def __init__(self, inner: SpendLedger) -> None:
        self._inner = inner
        self.check_calls: int = 0
        self.record_calls: int = 0
        self.recorded_amounts: list[Decimal] = []

    async def check_spend_cap(self, *, cap_usd: Decimal) -> SpendCheckResult:
        self.check_calls += 1
        return await self._inner.check_spend_cap(cap_usd=cap_usd)

    async def record_spend(self, amount_usd: Decimal) -> Decimal:
        self.record_calls += 1
        self.recorded_amounts.append(amount_usd)
        return await self._inner.record_spend(amount_usd)

    async def aclose(self) -> None:
        await self._inner.aclose()


class _RecordingTracer:
    """In-memory TelemetryTracer recording turn traces and thumbs feedback."""

    def __init__(self) -> None:
        self.turn_traces: list[TurnTraceRecord] = []
        self.search_traces: list[SearchTraceRecord] = []
        self.feedback_records: list[FeedbackRecord] = []

    async def record_chat_turn(self, trace: TurnTraceRecord) -> None:
        self.turn_traces.append(trace)

    async def record_direct_search(self, trace: SearchTraceRecord) -> None:
        self.search_traces.append(trace)

    async def record_feedback(self, record: FeedbackRecord) -> None:
        self.feedback_records.append(record)

    async def aclose(self) -> None:
        return None


_IN_MEMORY_SQLITE_URL = "sqlite+aiosqlite:///:memory:"


def _make_settings(**overrides: Any) -> AppSettings:
    defaults: dict[str, Any] = {
        "_env_file": None,
        "database_url": _IN_MEMORY_SQLITE_URL,
        "catalog_mode": "seed",
        "llm_mode": "fake",
        "explain_mode": "template",
        "observability_mode": "noop",
        "response_cache_enabled": True,
        "log_json": True,
        "rate_limit_rpm": 60,
        "daily_ip_quota": 500,
        "daily_session_quota": 150,
        "spend_cap_enabled": True,
        "daily_spend_cap_usd": Decimal("5.00"),
        "serper_cost_per_call_usd": Decimal("0.0005"),
        "session_signing_secret": SecretStr("phase6-e2e-signing-secret-32-bytes!!"),
    }
    defaults.update(overrides)
    return AppSettings(**defaults)


def _parse_sse_frames(raw_sse: str) -> list[tuple[str, dict[str, Any]]]:
    frames: list[tuple[str, dict[str, Any]]] = []
    for block in raw_sse.strip().split("\n\n"):
        if not block.strip():
            continue
        event_name = ""
        data_raw = ""
        for line in block.splitlines():
            if line.startswith("event:"):
                event_name = line[len("event:") :].strip()
            elif line.startswith("data:"):
                data_raw = line[len("data:") :].strip()
        if event_name:
            frames.append((event_name, json.loads(data_raw)))
    return frames


def _assert_utc_datetime(value: datetime | None, *, expected: datetime | None = None) -> None:
    assert value is not None
    assert value.tzinfo is not None
    assert value.utcoffset() == timedelta(0)
    if expected is not None:
        assert value == expected


async def _post_chat_stream(
    client: httpx.AsyncClient,
    *,
    payload: dict[str, Any],
    headers: dict[str, str] | None = None,
) -> tuple[httpx.Headers, list[tuple[str, dict[str, Any]]], str]:
    async with client.stream(
        "POST",
        "/api/v1/chat/stream",
        json=payload,
        headers=headers,
    ) as response:
        assert response.status_code == 200
        raw_text = (await response.aread()).decode("utf-8")
        return response.headers, _parse_sse_frames(raw_text), raw_text


async def test_phase6_pi1_stream_l2_hit_zero_spend_and_feedback_ownership(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PI.1 #1-4 — Stream L2 miss -> new-session L2 hit (0 spend) -> owner 👍 200 -> foreign 404."""
    t0 = datetime(2026, 7, 1, 12, 0, tzinfo=UTC)
    utc_holder = [t0]
    mono_clock = _ManualClock(start=5000.0)
    shared_cache = _RecordingCacheStore(InMemoryTTLCache(clock=mono_clock))

    async def _fake_create_cache_store(_settings: AppSettings) -> CacheStore:
        return shared_cache

    monkeypatch.setattr("commerce_ai.main.create_cache_store", _fake_create_cache_store)

    intent_json = (
        '{"action": "search", "scope": "shopping", "query": "سماعة بلوتوث أنكر", '
        '"country": "EG", "store": "both", "is_new_product": true, "language": "ar"}'
    )
    llm = FakeLLMClient(responses=[intent_json, intent_json])
    spy_spend = _SpySpendLedger(InMemorySpendLedger())
    tracer = _RecordingTracer()
    settings = _make_settings()
    app = create_app(
        settings,
        llm_client=llm,
        spend_ledger=spy_spend,
        telemetry_tracer=tracer,
    )
    caplog.set_level(logging.INFO)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        assert isinstance(app.state.catalog_provider, CachedCatalogProvider)
        upstream = _CountingCatalogProvider(
            SeedCatalogProvider(clock=lambda: utc_holder[0]),
            source_mode=CatalogSourceMode.LIVE,
        )
        app.state.catalog_provider._provider = upstream
        app.state.catalog_provider._utc_clock = lambda: utc_holder[0]
        app.state.workflow._utc_clock = lambda: utc_holder[0]

        # 1. Stream first shopping turn (L2 miss)
        req_id_1 = "p6-pi1-stream-miss-1"
        headers_1, frames_1, raw_text_1 = await _post_chat_stream(
            client,
            payload={"message": "عايز سماعة بلوتوث أنكر في مصر", "country": "EG", "language": "ar"},
            headers={"X-Request-ID": req_id_1},
        )
        assert "text/event-stream" in headers_1["content-type"]
        assert "no-cache" in headers_1["cache-control"]
        assert "no-transform" in headers_1["cache-control"]
        assert headers_1["x-accel-buffering"] == "no"
        assert headers_1["x-request-id"] == req_id_1
        tok_1 = headers_1["x-session-token"]
        assert re.fullmatch(r"v1\.[0-9a-f]{32}\.[A-Za-z0-9_-]{43}", tok_1) is not None

        assert "\\u06" not in raw_text_1
        assert [name for name, _ in frames_1] == ["intent", "offers", "summary", "done"]

        intent_evt_1 = StreamIntentEvent.model_validate(frames_1[0][1])
        offers_evt_1 = StreamOffersEvent.model_validate(frames_1[1][1])
        summary_evt_1 = StreamSummaryEvent.model_validate(frames_1[2][1])
        done_1 = ChatResponse.model_validate(frames_1[3][1])

        assert intent_evt_1.action == TurnAction.SEARCH
        assert intent_evt_1.intent is not None
        assert intent_evt_1.language == "ar"

        assert offers_evt_1.cache_layer == "miss"
        assert offers_evt_1.catalog_called is True
        assert offers_evt_1.catalog_cache_hit is False
        assert len(offers_evt_1.top_offers) == 3

        assert summary_evt_1.action == TurnAction.SEARCH
        assert summary_evt_1.status == TurnStatus.OK
        assert summary_evt_1.used_template_summary is True

        assert done_1.request_id == req_id_1
        assert done_1.status == TurnStatus.OK
        assert done_1.action == TurnAction.SEARCH
        assert done_1.telemetry.cache_layer == "miss"
        assert done_1.telemetry.catalog_called is True
        assert done_1.telemetry.catalog_cache_hit is False
        assert done_1.telemetry.used_template_summary is True
        assert len(done_1.top_offers) == 3
        assert all(o.offer.currency == CurrencyCode.EGP for o in done_1.top_offers)
        for ranked in offers_evt_1.top_offers:
            _assert_utc_datetime(ranked.offer.fetched_at, expected=t0)
        for ranked in done_1.top_offers:
            _assert_utc_datetime(ranked.offer.fetched_at, expected=t0)

        assert upstream.calls == 1
        assert spy_spend.record_calls == 1
        spend_after_miss = await spy_spend.check_spend_cap(cap_usd=settings.daily_spend_cap_usd)
        assert spend_after_miss.current_spend_usd == Decimal("0.0005")
        assert tracer.turn_traces[-1].cost is not None
        assert tracer.turn_traces[-1].cost.total_cost_usd == Decimal("0.0005")

        # 2. Repeat same turn in a NEW session -> L2 hit, identical offers, cache_layer="l2", 0$
        mono_clock.advance(60.0)
        utc_holder[0] = t0 + timedelta(seconds=60)
        caplog.clear()

        req_id_2 = "p6-pi1-stream-l2-hit-2"
        headers_2, frames_2, _ = await _post_chat_stream(
            client,
            payload={"message": "عايز سماعة بلوتوث أنكر في مصر", "country": "EG", "language": "ar"},
            headers={"X-Request-ID": req_id_2},
        )
        assert headers_2["x-request-id"] == req_id_2
        tok_2 = headers_2["x-session-token"]
        assert tok_2 != tok_1

        sid_1 = app.state.session_signer.verify(tok_1)
        sid_2 = app.state.session_signer.verify(tok_2)
        assert sid_1 is not None and sid_2 is not None and sid_1 != sid_2

        assert [name for name, _ in frames_2] == ["intent", "offers", "summary", "done"]

        offers_evt_2 = StreamOffersEvent.model_validate(frames_2[1][1])
        done_2 = ChatResponse.model_validate(frames_2[3][1])

        assert offers_evt_2.cache_layer == "l2"
        assert offers_evt_2.catalog_called is False
        assert offers_evt_2.catalog_cache_hit is True
        assert offers_evt_2.top_offers == offers_evt_1.top_offers

        assert done_2.request_id == req_id_2
        assert done_2.status == TurnStatus.OK
        assert done_2.action == TurnAction.SEARCH
        assert done_2.reply == done_1.reply
        assert done_2.top_offers == done_1.top_offers
        for ranked in done_2.top_offers:
            _assert_utc_datetime(ranked.offer.fetched_at, expected=t0)
        assert done_2.telemetry.cache_layer == "l2"
        assert done_2.telemetry.catalog_called is False
        assert done_2.telemetry.catalog_cache_hit is True
        assert done_2.telemetry.used_template_summary is True

        assert upstream.calls == 1
        assert spy_spend.record_calls == 1
        spend_after_hit = await spy_spend.check_spend_cap(cap_usd=settings.daily_spend_cap_usd)
        assert spend_after_hit.current_spend_usd == Decimal("0.0005")
        assert tracer.turn_traces[-1].cache_layer == "l2"
        assert tracer.turn_traces[-1].cost is not None
        assert tracer.turn_traces[-1].cost.total_cost_usd == Decimal("0")
        assert tracer.turn_traces[-1].cost.catalog_search_cost_usd == Decimal("0")
        assert tracer.turn_traces[-1].cost.llm_total_cost_usd == Decimal("0")

        hit_logs = [
            rec.msg
            for rec in caplog.records
            if isinstance(rec.msg, dict)
            and rec.msg.get("event") == "chat_turn_completed"
            and rec.msg.get("request_id") == req_id_2
        ]
        assert len(hit_logs) == 1
        assert hit_logs[0]["endpoint"] == "chat_stream"
        assert hit_logs[0]["cache_layer"] == "l2"
        assert hit_logs[0]["cost_usd"] == 0.0
        assert hit_logs[0]["catalog_cost_usd"] == 0.0
        assert hit_logs[0]["llm_cost_usd"] == 0.0
        assert not [
            rec.msg
            for rec in caplog.records
            if isinstance(rec.msg, dict)
            and rec.msg.get("event") == "spend_recorded"
            and rec.msg.get("request_id") == req_id_2
        ]
        saved_s2 = await app.state.session_repository.get_session(sid_2)
        assert saved_s2 is not None
        assert saved_s2.last_intent == done_2.active_intent
        assert saved_s2.last_ranked_offers == done_2.top_offers

        # 3. Send 👍 for req_id_1 using the owning session -> 200
        caplog.clear()
        fb_up = await client.post(
            "/api/v1/feedback",
            json={"request_id": req_id_1, "rating": "up", "country": "EG", "language": "ar"},
            headers={"X-Session-Token": tok_1, "X-Request-ID": "p6-pi1-fb-up"},
        )
        assert fb_up.status_code == 200
        fb_body = FeedbackResponse.model_validate(fb_up.json())
        assert fb_body.request_id == req_id_1
        assert fb_body.rating == FeedbackRating.UP
        assert fb_body.status == "recorded"

        assert len(tracer.feedback_records) == 1
        assert tracer.feedback_records[0] == FeedbackRecord(
            request_id=req_id_1,
            session_hash=hash_session_id(sid_1, settings=settings),
            rating=FeedbackRating.UP,
        )
        fb_logs = [
            rec.msg
            for rec in caplog.records
            if isinstance(rec.msg, dict) and rec.msg.get("event") == "feedback_recorded"
        ]
        assert len(fb_logs) == 1
        assert fb_logs[0]["request_id"] == req_id_1
        assert fb_logs[0]["rating"] == "up"
        assert fb_logs[0]["session_hash"] == hash_session_id(sid_1, settings=settings)

        # 4. Send feedback for foreign request_id -> 404 feedback_target_not_found
        foreign_from_s2 = await client.post(
            "/api/v1/feedback",
            json={"request_id": req_id_1, "rating": "up", "country": "EG", "language": "ar"},
            headers={"X-Session-Token": tok_2, "X-Request-ID": "p6-pi1-fb-foreign-1"},
        )
        foreign_from_s1 = await client.post(
            "/api/v1/feedback",
            json={"request_id": req_id_2, "rating": "down", "country": "EG", "language": "ar"},
            headers={"X-Session-Token": tok_1, "X-Request-ID": "p6-pi1-fb-foreign-2"},
        )
        unknown_req = await client.post(
            "/api/v1/feedback",
            json={
                "request_id": "p6-pi1-unknown-id",
                "rating": "down",
                "country": "EG",
                "language": "ar",
            },
            headers={"X-Session-Token": tok_2, "X-Request-ID": "p6-pi1-fb-unknown"},
        )
        for bad_res in (foreign_from_s2, foreign_from_s1, unknown_req):
            assert bad_res.status_code == 404
            assert ErrorResponse.model_validate(bad_res.json()).error_code == (
                "feedback_target_not_found"
            )
        assert len(tracer.feedback_records) == 1


async def test_phase6_pi1_sale_mode_ttl_600s_for_l1_and_l2_with_fetched_at(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PI.1 #5 — sale_mode=True sets 600 s L1/L2 TTL and stamps UTC fetched_at."""
    t0 = datetime(2026, 7, 1, 14, 0, tzinfo=UTC)
    utc_holder = [t0]
    mono_clock = _ManualClock(start=20_000.0)
    recording_cache = _RecordingCacheStore(InMemoryTTLCache(clock=mono_clock))

    async def _fake_create_cache_store(_settings: AppSettings) -> CacheStore:
        return recording_cache

    monkeypatch.setattr("commerce_ai.main.create_cache_store", _fake_create_cache_store)

    intent_json = (
        '{"action": "search", "scope": "shopping", "query": "Anker earbuds", '
        '"country": "EG", "store": "both", "is_new_product": true, "language": "en"}'
    )
    settings = _make_settings(
        sale_mode=True,
    )
    assert settings.cache_ttl_seconds == 1800
    assert settings.sale_mode_cache_ttl_seconds == 600
    assert settings.effective_cache_ttl_seconds == 600

    llm = FakeLLMClient(responses=[intent_json, intent_json, intent_json])
    app = create_app(settings, llm_client=llm)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        assert isinstance(app.state.catalog_provider, CachedCatalogProvider)
        upstream = _CountingCatalogProvider(SeedCatalogProvider(clock=lambda: utc_holder[0]))
        app.state.catalog_provider._provider = upstream
        app.state.catalog_provider._utc_clock = lambda: utc_holder[0]
        app.state.workflow._utc_clock = lambda: utc_holder[0]

        # Cold turn at t0 populates L1 and L2 with ttl_seconds=600 and stamps fetched_at=t0.
        _, frames_1, _ = await _post_chat_stream(
            client,
            payload={"message": "Find Anker earbuds in Egypt", "country": "EG", "language": "en"},
            headers={"X-Request-ID": "p6-sale-miss-1"},
        )

        done_1 = ChatResponse.model_validate(frames_1[-1][1])
        assert done_1.telemetry.cache_layer == "miss"
        assert upstream.calls == 1
        assert len(done_1.top_offers) == 3
        for ranked in done_1.top_offers:
            _assert_utc_datetime(ranked.offer.fetched_at, expected=t0)

        l1_writes = [(key, ttl) for key, ttl in recording_cache.set_calls if key.startswith("l1:")]
        l2_writes = [(key, ttl) for key, ttl in recording_cache.set_calls if key.startswith("l2:")]
        assert len(l1_writes) == 1 and l1_writes[0][1] == 600
        assert len(l2_writes) == 1 and l2_writes[0][1] == 600
        l1_key = l1_writes[0][0]
        l2_key = l2_writes[0][0]

        # At t0 + 599s (< 600s), both L2 (chat/stream) and L1 (/search) are still fresh hits.
        mono_clock.advance(599.0)
        utc_holder[0] = t0 + timedelta(seconds=599)

        _, frames_2, _ = await _post_chat_stream(
            client,
            payload={"message": "Find Anker earbuds in Egypt", "country": "EG", "language": "en"},
            headers={"X-Request-ID": "p6-sale-l2-hit"},
        )

        done_2 = ChatResponse.model_validate(frames_2[-1][1])
        assert done_2.telemetry.cache_layer == "l2"
        assert upstream.calls == 1
        for ranked in done_2.top_offers:
            _assert_utc_datetime(ranked.offer.fetched_at, expected=t0)

        search_fresh = await client.post(
            "/api/v1/search",
            json={"query": "Anker earbuds", "country": "EG", "language": "en"},
        )
        assert search_fresh.status_code == 200
        search_fresh_body = SearchResponse.model_validate(search_fresh.json())
        assert search_fresh_body.cache_hit is True
        assert upstream.calls == 1
        for ranked in search_fresh_body.ranking_result.ranked_offers:
            _assert_utc_datetime(ranked.offer.fetched_at, expected=t0)

        # At t0 + 601s (> 600s), both L1 and L2 entries have expired (never waiting for 1800s).
        mono_clock.advance(2.0)
        t_expired = t0 + timedelta(seconds=601)
        utc_holder[0] = t_expired
        assert await recording_cache.get(l1_key) is None
        assert await recording_cache.get(l2_key) is None

        # 1) /search proves L1 expired at 600s and re-fetches with fresh fetched_at=t_expired.
        search_expired = await client.post(
            "/api/v1/search",
            json={"query": "Anker earbuds", "country": "EG", "language": "en"},
        )
        assert search_expired.status_code == 200
        search_expired_body = SearchResponse.model_validate(search_expired.json())
        assert search_expired_body.cache_hit is False
        assert upstream.calls == 2
        for ranked in search_expired_body.ranking_result.ranked_offers:
            _assert_utc_datetime(ranked.offer.fetched_at, expected=t_expired)

        # 2) New-session /chat/stream proves L2 also expired at 600s (misses L2 -> hits new L1).
        _, frames_3, _ = await _post_chat_stream(
            client,
            payload={"message": "Find Anker earbuds in Egypt", "country": "EG", "language": "en"},
            headers={"X-Request-ID": "p6-sale-l2-expired"},
        )

        done_3 = ChatResponse.model_validate(frames_3[-1][1])
        assert done_3.telemetry.cache_layer == "l1"
        assert done_3.telemetry.catalog_cache_hit is True
        assert upstream.calls == 2
        for ranked in done_3.top_offers:
            _assert_utc_datetime(ranked.offer.fetched_at, expected=t_expired)

        assert all(ttl == 600 for key, ttl in recording_cache.set_calls if key.startswith("l1:"))
        assert all(ttl == 600 for key, ttl in recording_cache.set_calls if key.startswith("l2:"))


async def test_phase6_pi1_concurrent_identical_intents_singleflight_one_upstream_fetch() -> None:
    """PI.1 #6 — Concurrent identical cold intents across 2 providers coalesce into 1 fetch."""
    t0 = datetime(2026, 7, 1, 16, 0, tzinfo=UTC)
    seed = SeedCatalogProvider(clock=lambda: t0)
    intent = SearchIntent(query="Anker earbuds", country=CountryCode.EG, language="en")

    async def _verify_two_instances(
        lock_factory: Callable[[], DistributedLock],
        cache: CacheStore,
    ) -> None:
        holder_entered = asyncio.Event()
        waiter_saw_lock_held = asyncio.Event()
        release_holder = asyncio.Event()
        upstream_calls = 0

        class _ContentionSpyLock:
            def __init__(self, inner: DistributedLock) -> None:
                self._inner = inner
                self.acquire_calls: list[tuple[str, int]] = []
                self.release_calls: list[tuple[str, str]] = []

            async def acquire(self, key: str, *, ttl_ms: int) -> str | None:
                self.acquire_calls.append((key, ttl_ms))
                token = await self._inner.acquire(key, ttl_ms=ttl_ms)
                if token is None:
                    waiter_saw_lock_held.set()
                return token

            async def release(self, key: str, token: str) -> bool:
                self.release_calls.append((key, token))
                return await self._inner.release(key, token)

            async def aclose(self) -> None:
                await self._inner.aclose()

        class _SlowBarrierUpstream:
            async def search_offers(self, search_intent: SearchIntent) -> CatalogSearchResult:
                nonlocal upstream_calls
                upstream_calls += 1
                holder_entered.set()
                await release_holder.wait()
                return await seed.search_offers(search_intent)

        spy_lock = _ContentionSpyLock(lock_factory())
        upstream = _SlowBarrierUpstream()
        provider_a = CachedCatalogProvider(
            upstream,
            cache,
            ttl_seconds=600,
            utc_clock=lambda: t0,
            distributed_lock=spy_lock,
            lock_ttl_ms=3000,
            lock_poll_interval_ms=10,
        )
        provider_b = CachedCatalogProvider(
            upstream,
            cache,
            ttl_seconds=600,
            utc_clock=lambda: t0,
            distributed_lock=spy_lock,
            lock_ttl_ms=3000,
            lock_poll_interval_ms=10,
        )

        task_a = asyncio.create_task(provider_a.search_offers(intent))
        task_b = asyncio.create_task(provider_b.search_offers(intent))
        try:
            await asyncio.wait_for(holder_entered.wait(), timeout=2.0)
            await asyncio.wait_for(waiter_saw_lock_held.wait(), timeout=2.0)
            release_holder.set()
            res_a, res_b = await asyncio.wait_for(asyncio.gather(task_a, task_b), timeout=2.0)
        finally:
            release_holder.set()

        assert upstream_calls == 1
        assert len(spy_lock.acquire_calls) == 2
        assert len(spy_lock.release_calls) == 1
        expected_lock_key = f"commerce_ai:lock:catalog:{provider_a.cache_key(intent)}"
        assert all(key == expected_lock_key and ttl == 3000 for key, ttl in spy_lock.acquire_calls)

        assert {res_a.cache_hit, res_b.cache_hit} == {False, True}
        assert len(res_a.offers) >= 1
        assert res_a.offers == res_b.offers
        for offer in res_a.offers:
            _assert_utc_datetime(offer.fetched_at, expected=t0)

        # Follow-up read on either provider serves L1 cleanly with zero upstream or lock calls.
        warm_b = await provider_b.search_offers(intent)
        assert warm_b.cache_hit is True
        assert warm_b.offers == res_a.offers
        assert upstream_calls == 1
        assert len(spy_lock.acquire_calls) == 2

    # (a) Process-local InMemoryDistributedLock + InMemoryTTLCache
    await _verify_two_instances(InMemoryDistributedLock, InMemoryTTLCache())

    # (b) RedisDistributedLock + RedisCacheStore over shared FakeRedis
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    try:
        redis_cache = RedisCacheStore(client=fake_redis)
        await _verify_two_instances(
            lambda: RedisDistributedLock(client=fake_redis, key_prefix="commerce_ai:lock:catalog"),
            redis_cache,
        )
    finally:
        await fake_redis.aclose()
