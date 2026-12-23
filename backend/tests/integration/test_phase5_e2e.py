"""Comprehensive Phase 5 offline end-to-end integration tests (PI.1 Scenarios 1-6)."""

from __future__ import annotations

import io
import json
import logging
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal, cast

import fakeredis.aioredis
import httpx
import pytest
from httpx import ASGITransport
from pydantic import SecretStr
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from commerce_ai.adapters.cache.memory import InMemoryTTLCache
from commerce_ai.adapters.cache.redis_store import RedisCacheStore
from commerce_ai.adapters.catalog.cached_provider import CachedCatalogProvider
from commerce_ai.adapters.catalog.factory import create_catalog_provider
from commerce_ai.adapters.catalog.seed_provider import SeedCatalogProvider
from commerce_ai.adapters.llm.factory import create_llm_client
from commerce_ai.adapters.llm.fake import FakeLLMClient
from commerce_ai.adapters.observability.logging import configure_logging
from commerce_ai.adapters.quota import (
    InMemoryDailyQuotaStore,
    InMemorySpendLedger,
    RedisDailyQuotaStore,
    RedisSpendLedger,
)
from commerce_ai.adapters.session.memory import InMemorySessionStore
from commerce_ai.adapters.session.sqlalchemy_repo import SQLAlchemySessionRepository
from commerce_ai.agent.templates import (
    render_off_topic_message,
    render_spend_cap_cache_miss_message,
    render_store_support_message,
)
from commerce_ai.api.schemas import ChatResponse, ErrorResponse, SearchResponse
from commerce_ai.api.session_tokens import SessionTokenSigner
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.models import (
    CatalogSearchResult,
    CountryCode,
    CurrencyCode,
    FeedbackRecord,
    IntentScope,
    QuotaCheckResult,
    SearchIntent,
    SearchTraceRecord,
    SessionState,
    SpendCheckResult,
    StoreFilter,
    StoreId,
    TurnAction,
    TurnStatus,
    TurnTraceRecord,
)
from commerce_ai.domain.ports import (
    CatalogProvider,
    DailyQuotaStore,
    SpendLedger,
)
from commerce_ai.domain.resilience import CircuitBreakerRegistry
from commerce_ai.main import create_app


class _ManualClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class _CountingCatalogProvider:
    """CatalogProvider spy counting upstream invocations."""

    def __init__(self, inner: CatalogProvider | None = None) -> None:
        self._inner = inner or SeedCatalogProvider()
        self.calls: int = 0

    async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
        self.calls += 1
        return await self._inner.search_offers(intent)


class _SpySessionRepository:
    """SessionRepository spy tracking exact get/save/delete counts around SQLite."""

    def __init__(self, inner: SQLAlchemySessionRepository, *, backend_name: str = "sqlite") -> None:
        self._inner = inner
        self.backend_name = backend_name
        self.is_degraded = False
        self.get_calls: int = 0
        self.save_calls: int = 0
        self.delete_calls: int = 0

    async def initialize(self) -> None:
        await self._inner.initialize()

    async def close(self) -> None:
        await self._inner.close()

    async def get_session(self, session_id: str) -> SessionState | None:
        self.get_calls += 1
        return await self._inner.get_session(session_id)

    async def save_session(self, state: SessionState, ttl_seconds: int = 86400) -> None:
        self.save_calls += 1
        await self._inner.save_session(state, ttl_seconds=ttl_seconds)

    async def delete_session(self, session_id: str) -> None:
        self.delete_calls += 1
        await self._inner.delete_session(session_id)


class _SpyQuotaStore:
    """DailyQuotaStore spy counting check_and_increment invocations."""

    def __init__(self, inner: DailyQuotaStore) -> None:
        self._inner = inner
        self.calls: int = 0

    async def check_and_increment(
        self,
        scope: Literal["session", "ip"],
        identifier: str,
        *,
        limit: int,
    ) -> QuotaCheckResult:
        self.calls += 1
        return await self._inner.check_and_increment(scope, identifier, limit=limit)

    async def aclose(self) -> None:
        await self._inner.aclose()


class _SpySpendLedger:
    """SpendLedger spy counting check_spend_cap and record_spend invocations."""

    def __init__(self, inner: SpendLedger) -> None:
        self._inner = inner
        self.check_calls: int = 0
        self.record_calls: int = 0

    async def check_spend_cap(self, *, cap_usd: Decimal) -> SpendCheckResult:
        self.check_calls += 1
        return await self._inner.check_spend_cap(cap_usd=cap_usd)

    async def record_spend(self, amount_usd: Decimal) -> Decimal:
        self.record_calls += 1
        return await self._inner.record_spend(amount_usd)

    async def aclose(self) -> None:
        await self._inner.aclose()


class _RecordingTracer:
    """In-memory TelemetryTracer capturing TurnTraceRecord & SearchTraceRecord."""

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


class _AsyncCallbackTransport(httpx.AsyncBaseTransport):
    """Async httpx transport supporting deterministic simulated sleeps and provider responses."""

    def __init__(self, handler: Callable[[httpx.Request], Awaitable[httpx.Response]]) -> None:
        self._handler = handler

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await self._handler(request)


_IN_MEMORY_SQLITE_URL = "sqlite+aiosqlite:///:memory:"


def _make_settings(db_url: str = _IN_MEMORY_SQLITE_URL, **overrides: Any) -> AppSettings:
    defaults: dict[str, Any] = {
        "_env_file": None,
        "database_url": db_url,
        "catalog_mode": "seed",
        "llm_mode": "fake",
        "rate_limit_rpm": 0,
        "session_signing_secret": SecretStr("phase5-e2e-signing-secret-32-bytes!!"),
    }
    defaults.update(overrides)
    return AppSettings(**defaults)


def _gemini_json_response(
    text: str,
    *,
    prompt_tokens: int = 1000,
    output_tokens: int = 200,
) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "candidates": [{"content": {"parts": [{"text": text}]}}],
            "usageMetadata": {
                "promptTokenCount": prompt_tokens,
                "candidatesTokenCount": output_tokens,
            },
        },
    )


def _groq_json_response(
    text: str,
    *,
    prompt_tokens: int = 500,
    output_tokens: int = 100,
) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "chatcmpl-p5",
            "model": "llama-3.3-70b-versatile",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": text}}],
            "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": output_tokens},
        },
    )


def _serper_eg_offers_response() -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "shopping": [
                {
                    "title": "Anker Soundcore R50i True Wireless Earbuds",
                    "source": "Amazon.eg",
                    "link": "https://www.amazon.eg/dp/B0C3ANKEG1",
                    "price": "EGP 1,199.00",
                    "rating": 4.6,
                    "ratingCount": 890,
                    "imageUrl": "https://m.media-amazon.com/images/I/61ankerR50iEG.jpg",
                    "productId": "eg-amz-r50i",
                },
                {
                    "title": "Anker Soundcore Liberty 4 NC Earbuds",
                    "source": "Noon Egypt",
                    "link": "https://www.noon.com/egypt-ar/anker-l4nc/N70010001A/p/",
                    "price": "EGP 3,299.00",
                    "rating": 4.7,
                    "ratingCount": 620,
                    "imageUrl": "https://f.nooncdn.com/p/pnsku/N70010001A/45/_/anker-l4nc.jpg",
                    "productId": "eg-noon-l4nc",
                },
                {
                    "title": "Anker Soundcore Life P3 Earbuds",
                    "source": "Noon Egypt",
                    "link": "https://www.noon.com/egypt-en/anker-life-p3/N70010005A/p/",
                    "price": "EGP 2,450.00",
                    "rating": 4.5,
                    "ratingCount": 410,
                    "imageUrl": "https://f.nooncdn.com/p/pnsku/N70010005A/45/_/anker-p3.jpg",
                    "productId": "eg-noon-p3",
                },
            ]
        },
    )


async def test_phase5_pi1_s1_signed_session_tier0_template_default_and_isolation() -> None:
    """PI.1 Scenario 1 — Signed session + Tier-0 follow-ups + template default + isolation."""
    settings = _make_settings()
    assert settings.explain_mode == "template"

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    upstream = _CountingCatalogProvider(SeedCatalogProvider())
    cached_catalog = CachedCatalogProvider(
        upstream,
        RedisCacheStore(client=fake_redis),
        ttl_seconds=600,
    )
    repo = SQLAlchemySessionRepository(database_url=settings.database_url, max_turns=10)
    tracer = _RecordingTracer()
    llm = FakeLLMClient(
        responses=[
            # Client 1 initial search (Call #1 only; Call #2 skipped by explain_mode="template")
            (
                '{"action": "search", "scope": "shopping", "query": "سماعة بلوتوث أنكر", '
                '"country": "EG", "store": "both", "is_new_product": true, "language": "ar"}'
            ),
            # Client 2 cold "قارن الأول والتاني" -> compare on empty session -> CLARIFY
            '{"action": "compare", "scope": "shopping", "language": "ar"}',
            # Client 2 isolated search in AE
            (
                '{"action": "search", "scope": "shopping", "query": "قلاية هوائية فيليبس", '
                '"country": "AE", "store": "both", "is_new_product": true, "language": "ar"}'
            ),
        ]
    )
    app = create_app(
        settings,
        catalog_provider=cached_catalog,
        llm_client=llm,
        session_repository=repo,
        telemetry_tracer=tracer,
    )

    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            # 1. Fresh client 1 -> receives signed X-Session-Token, body omits session_id
            r1 = await client.post(
                "/api/v1/chat",
                json={"message": "عايز سماعة بلوتوث أنكر في مصر", "country": "EG"},
                headers={"X-Request-ID": "p5-s1-t1"},
            )
            assert r1.status_code == 200
            assert "session_id" not in r1.json()
            tok_1 = r1.headers["X-Session-Token"]
            assert re.fullmatch(r"v1\.[0-9a-f]{32}\.[A-Za-z0-9_-]{43}", tok_1) is not None
            b1 = ChatResponse.model_validate(r1.json())
            assert b1.status == TurnStatus.OK
            assert b1.action == TurnAction.SEARCH
            assert b1.telemetry.llm_calls == 1
            assert b1.telemetry.used_template_summary is True
            assert b1.telemetry.catalog_called is True
            assert b1.telemetry.catalog_cache_hit is False
            assert len(b1.top_offers) == 3
            assert all(o.offer.currency == CurrencyCode.EGP for o in b1.top_offers)
            assert tracer.turn_traces[-1].tier_used == "tier1"
            assert tracer.turn_traces[-1].scope == IntentScope.SHOPPING
            assert upstream.calls == 1

            # 2. Tier-0 follow-up: "أرخص" -> 0 LLM calls, template summary, cache hit
            r2 = await client.post(
                "/api/v1/chat",
                json={"message": "أرخص"},
                headers={"X-Session-Token": tok_1},
            )
            assert r2.status_code == 200
            b2 = ChatResponse.model_validate(r2.json())
            assert b2.status == TurnStatus.OK
            assert b2.action == TurnAction.SEARCH
            assert b2.telemetry.llm_calls == 0
            assert b2.telemetry.used_template_summary is True
            assert b2.telemetry.catalog_cache_hit is True
            expected_budget = (
                max(o.offer.price for o in b1.top_offers) * Decimal("0.80")
            ).quantize(Decimal("0.01"))
            assert b2.active_intent is not None
            assert b2.active_intent.max_budget == expected_budget
            assert all(o.offer.price <= expected_budget for o in b2.top_offers)
            assert tracer.turn_traces[-1].tier_used == "tier0"
            assert upstream.calls == 1

            # 3. Tier-0 follow-up: "بدّل للسعودية" -> 0 LLM calls, clears stale EGP budget
            r3 = await client.post(
                "/api/v1/chat",
                json={"message": "بدّل للسعودية"},
                headers={"X-Session-Token": tok_1},
            )
            assert r3.status_code == 200
            b3 = ChatResponse.model_validate(r3.json())
            assert b3.status == TurnStatus.OK
            assert b3.telemetry.llm_calls == 0
            assert b3.telemetry.used_template_summary is True
            assert b3.active_intent is not None
            assert b3.active_intent.country == CountryCode.SA
            assert b3.active_intent.max_budget is None
            assert len(b3.top_offers) == 3
            assert all(o.offer.currency == CurrencyCode.SAR for o in b3.top_offers)
            assert tracer.turn_traces[-1].tier_used == "tier0"

            # 4. Tier-0 follow-up: "نون بس" -> 0 LLM calls, preserves SA market from session
            r4 = await client.post(
                "/api/v1/chat",
                json={"message": "نون بس"},
                headers={"X-Session-Token": tok_1},
            )
            assert r4.status_code == 200
            b4 = ChatResponse.model_validate(r4.json())
            assert b4.status == TurnStatus.OK
            assert b4.telemetry.llm_calls == 0
            assert b4.telemetry.used_template_summary is True
            assert b4.active_intent is not None
            assert b4.active_intent.country == CountryCode.SA
            assert b4.active_intent.store == StoreFilter.NOON
            assert len(b4.top_offers) >= 2
            assert all(
                o.offer.country == CountryCode.SA
                and o.offer.currency == CurrencyCode.SAR
                and o.offer.store == StoreId.NOON
                for o in b4.top_offers
            )
            assert tracer.turn_traces[-1].tier_used == "tier0"

            # 5. Tier-0 follow-up: "قارن الأول والتاني" -> 0 LLM calls, 0 catalog calls
            r5 = await client.post(
                "/api/v1/chat",
                json={"message": "قارن الأول والتاني"},
                headers={"X-Session-Token": tok_1},
            )
            assert r5.status_code == 200
            b5 = ChatResponse.model_validate(r5.json())
            assert b5.status == TurnStatus.OK
            assert b5.action == TurnAction.COMPARE
            assert b5.telemetry.llm_calls == 0
            assert b5.telemetry.used_template_summary is True
            assert b5.telemetry.catalog_called is False
            assert b5.top_offers == b4.top_offers
            assert b4.top_offers[0].offer.title in b5.reply
            assert b4.top_offers[1].offer.title in b5.reply
            assert tracer.turn_traces[-1].tier_used == "tier0"

            # 6. Signed session isolation: Client 2 cannot read or hijack Client 1's state
            c2_compare = await client.post(
                "/api/v1/chat",
                json={"message": "قارن الأول والتاني"},
            )
            assert c2_compare.status_code == 200
            tok_2 = c2_compare.headers["X-Session-Token"]
            assert tok_2 != tok_1
            c2_body = ChatResponse.model_validate(c2_compare.json())
            assert c2_body.status == TurnStatus.CLARIFY
            assert c2_body.action == TurnAction.CLARIFY
            assert c2_body.top_offers == []
            assert c2_body.telemetry.llm_calls == 1
            assert "لا توجد عروض محفوظة للمقارنة" in c2_body.reply

            # Client 2 searches AE air fryer under its own signed token
            c2_ae = await client.post(
                "/api/v1/chat",
                json={"message": "عايز قلاية هوائية في الإمارات", "country": "AE"},
                headers={"X-Session-Token": tok_2},
            )
            assert c2_ae.status_code == 200
            c2_ae_body = ChatResponse.model_validate(c2_ae.json())
            assert c2_ae_body.status == TurnStatus.OK
            assert all(o.offer.currency == CurrencyCode.AED for o in c2_ae_body.top_offers)

            # Client 1's session remains completely isolated on SA Noon Anker offers
            r6 = await client.post(
                "/api/v1/chat",
                json={"message": "قارن الأول والتاني"},
                headers={"X-Session-Token": tok_1},
            )
            assert r6.status_code == 200
            b6 = ChatResponse.model_validate(r6.json())
            assert b6.action == TurnAction.COMPARE
            assert b6.top_offers == b4.top_offers
            assert llm.call_count == 3
    finally:
        await repo.close()
        await fake_redis.aclose()


async def test_phase5_pi1_s2_reject_raw_session_id_and_bad_tokens_zero_io() -> None:
    """PI.1 Scenario 2 — Raw session_id (422) & bad X-Session-Token (401) perform zero I/O."""
    secret_str = "phase5-s2-signing-secret-at-least-32-bytes"
    settings = _make_settings(
        session_signing_secret=SecretStr(secret_str),
    )
    sqlite_repo = SQLAlchemySessionRepository(database_url=settings.database_url, max_turns=10)
    spy_repo = _SpySessionRepository(sqlite_repo)
    spy_catalog = _CountingCatalogProvider(SeedCatalogProvider())
    spy_llm = FakeLLMClient(
        responses=[
            '{"action": "search", "query": "Anker earbuds", "country": "EG", "language": "en"}',
        ]
    )
    spy_quota = _SpyQuotaStore(InMemoryDailyQuotaStore())
    spy_spend = _SpySpendLedger(InMemorySpendLedger())

    app = create_app(
        settings,
        catalog_provider=spy_catalog,
        llm_client=spy_llm,
        session_repository=spy_repo,
        daily_quota_store=spy_quota,
        spend_ledger=spy_spend,
    )

    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            # Seed one real signed session so SQLite already holds active state
            seed_res = await client.post(
                "/api/v1/chat",
                json={"message": "Anker earbuds", "country": "EG", "language": "en"},
            )
            assert seed_res.status_code == 200
            valid_token = seed_res.headers["X-Session-Token"]
            valid_sid = app.state.session_signer.verify(valid_token)
            assert valid_sid is not None
            before_state = await sqlite_repo.get_session(valid_sid)
            assert before_state is not None

            gets_before = spy_repo.get_calls
            saves_before = spy_repo.save_calls
            deletes_before = spy_repo.delete_calls
            llm_before = spy_llm.call_count
            catalog_before = spy_catalog.calls
            quota_before = spy_quota.calls
            spend_check_before = spy_spend.check_calls
            spend_rec_before = spy_spend.record_calls

            # 1. Raw session_id in body -> HTTP 422 validation_error (even with valid token)
            for req_idx, headers in enumerate(
                ({}, {"X-Session-Token": valid_token}),
                start=1,
            ):
                req_id = f"p5-s2-422-{req_idx}"
                res_422 = await client.post(
                    "/api/v1/chat",
                    json={"message": "compare", "session_id": valid_sid},
                    headers={**headers, "X-Request-ID": req_id},
                )
                assert res_422.status_code == 422
                assert res_422.headers["X-Request-ID"] == req_id
                err_422 = ErrorResponse.model_validate(res_422.json())
                assert err_422.error_code == "validation_error"
                assert err_422.retriable is False

            # 2. Tampered, forged-key, wrong-version, empty, or unsigned tokens -> HTTP 401
            parts = valid_token.split(".")
            flipped_sig = ("A" if parts[2][0] != "A" else "B") + parts[2][1:]
            flipped_sid = ("0" if parts[1][0] != "0" else "1") + parts[1][1:]
            wrong_key_signer = SessionTokenSigner(SecretStr("different-secret-key-32-bytes-long!"))
            wrong_key_token = wrong_key_signer.sign(valid_sid)

            bad_tokens = (
                "",
                "   ",
                "tampered",
                valid_sid,
                f"v1.{parts[1]}",
                f"v2.{parts[1]}.{parts[2]}",
                f"{parts[0]}.{parts[1]}.{flipped_sig}",
                f"{parts[0]}.{flipped_sid}.{parts[2]}",
                wrong_key_token,
                "123e4567-e89b-12d3-a456-426614174000",
            )
            for idx, bad_token in enumerate(bad_tokens):
                use_ar = idx % 2 == 0
                req_id = f"p5-s2-401-{idx}"
                res_401 = await client.post(
                    "/api/v1/chat",
                    json={"message": "عايز سماعة أنكر" if use_ar else "Find Anker earbuds"},
                    headers={"X-Session-Token": bad_token, "X-Request-ID": req_id},
                )
                assert res_401.status_code == 401
                assert res_401.headers["X-Request-ID"] == req_id
                assert "X-Session-Token" not in res_401.headers
                err_401 = ErrorResponse.model_validate(res_401.json())
                assert err_401.error_code == "invalid_session_token"
                assert err_401.retriable is False
                assert secret_str not in res_401.text
                if use_ar:
                    assert "جلسة غير صالحة" in err_401.message
                else:
                    assert "Invalid or expired session token" in err_401.message

            # Strictly zero session read/write, LLM, catalog, quota, or spend execution
            assert spy_repo.get_calls == gets_before
            assert spy_repo.save_calls == saves_before
            assert spy_repo.delete_calls == deletes_before
            assert spy_llm.call_count == llm_before
            assert spy_catalog.calls == catalog_before
            assert spy_quota.calls == quota_before
            assert spy_spend.check_calls == spend_check_before
            assert spy_spend.record_calls == spend_rec_before
            assert await sqlite_repo.get_session(valid_sid) == before_state
    finally:
        await sqlite_repo.close()


async def test_phase5_pi1_s3_daily_quotas_429_and_redis_fail_open_vs_spend_fail_closed() -> None:
    """PI.1 Scenario 3 — 150/session/day & 500/IP/day 429; Redis outage open-quota/closed-cap."""
    # Part A: Exact default 150/session/day and 500/IP/day limits via FastAPI /chat & /search
    default_settings = _make_settings()
    assert default_settings.daily_session_quota == 150
    assert default_settings.daily_ip_quota == 500

    app_defaults = create_app(
        default_settings,
        llm_client=None,
        session_repository=InMemorySessionStore(max_turns=10),
    )
    async with (
        app_defaults.router.lifespan_context(app_defaults),
        httpx.AsyncClient(
            transport=ASGITransport(app=app_defaults, client=("198.51.100.30", 5000)),
            base_url="http://test",
        ) as client,
    ):
        # 1. Warm 1st turn to mint signed X-Session-Token (count=1 session, 1 IP)
        first = await client.post("/api/v1/chat", json={"message": "مرحبا"})
        assert first.status_code == 200
        tok = first.headers["X-Session-Token"]
        verified_sid = app_defaults.state.session_signer.verify(tok)
        assert verified_sid is not None

        # Advance real daily_quota_store across counts 2..149, then verify exact #150 boundary
        # via FastAPI HTTP so 150/session/day limit is proved end-to-end without 498 redundant
        # ASGI round-trips.
        for expected_count in range(2, 150):
            ip_inc = await app_defaults.state.daily_quota_store.check_and_increment(
                "ip",
                "198.51.100.30",
                limit=default_settings.daily_ip_quota,
            )
            assert ip_inc.allowed is True
            assert ip_inc.current_count == expected_count
            sess_inc = await app_defaults.state.daily_quota_store.check_and_increment(
                "session",
                verified_sid,
                limit=default_settings.daily_session_quota,
            )
            assert sess_inc.allowed is True
            assert sess_inc.current_count == expected_count

        last_ok_chat = await client.post(
            "/api/v1/chat",
            json={"message": "مرحبا"},
            headers={"X-Session-Token": tok},
        )
        assert last_ok_chat.status_code == 200

        # Request #151 on same session hits 150/session/day -> 429 + Retry-After + Arabic msg
        # (F-24: session quota is checked before IP quota, so IP count remains 150)
        sess_429 = await client.post(
            "/api/v1/chat",
            json={"message": "مرحبا"},
            headers={"X-Session-Token": tok},
        )
        assert sess_429.status_code == 429
        assert int(sess_429.headers["Retry-After"]) >= 1
        err_sess = ErrorResponse.model_validate(sess_429.json())
        assert err_sess.error_code == "daily_session_quota_exceeded"
        assert "للحد اليومي" in err_sess.message

        # Advance IP quota through counts 151..499, then verify exact #500 allowed via /search
        for expected_ip_count in range(151, 500):
            ip_inc = await app_defaults.state.daily_quota_store.check_and_increment(
                "ip",
                "198.51.100.30",
                limit=default_settings.daily_ip_quota,
            )
            assert ip_inc.allowed is True
            assert ip_inc.current_count == expected_ip_count

        last_ok_search = await client.post(
            "/api/v1/search",
            json={"query": "Anker earbuds", "country": "EG", "language": "en"},
        )
        assert last_ok_search.status_code == 200

        # Request #501 from same IP exceeds 500/IP/day -> 429 + Retry-After + English msg
        ip_429_chat = await client.post(
            "/api/v1/chat",
            json={"message": "Hello", "language": "en"},
        )
        assert ip_429_chat.status_code == 429
        assert int(ip_429_chat.headers["Retry-After"]) >= 1
        err_ip_chat = ErrorResponse.model_validate(ip_429_chat.json())
        assert err_ip_chat.error_code == "daily_ip_quota_exceeded"
        assert "daily request limit" in err_ip_chat.message.lower()

        ip_429_search = await client.post(
            "/api/v1/search",
            json={"query": "Anker earbuds", "country": "EG", "language": "ar"},
        )
        assert ip_429_search.status_code == 429
        assert int(ip_429_search.headers["Retry-After"]) >= 1
        err_ip_search = ErrorResponse.model_validate(ip_429_search.json())
        assert err_ip_search.error_code == "daily_ip_quota_exceeded"
        assert "الحد اليومي" in err_ip_search.message

    # Part B: Simultaneous Redis outage on shared Redis client:
    # - Quota fails OPEN to local InMemoryDailyQuotaStore
    # - Spend ledger fails CLOSED into spend_cap degraded mode + scrubbed ERROR log
    secret_pw = "p5-shared-redis-secret-pw"
    secret_url = f"redis://default:{secret_pw}@redis.internal:6379/0"
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)

    class _SharedFlakyRedis:
        def __init__(self) -> None:
            self.broken = False

        async def ping(self) -> bool:
            if self.broken:
                raise RedisConnectionError(f"PING down {secret_url} password={secret_pw}")
            return True

        async def get(self, key: str) -> Any:
            if self.broken:
                raise RedisConnectionError(f"GET down {secret_url} password={secret_pw}")
            return await fake_redis.get(key)

        def pipeline(self, *, transaction: bool = False) -> Any:
            if self.broken:
                raise RedisConnectionError(f"PIPE down {secret_url} password={secret_pw}")
            return fake_redis.pipeline(transaction=transaction)

        async def expire(self, key: str, seconds: int) -> Any:
            if self.broken:
                raise RedisConnectionError(f"EXPIRE down {secret_url}")
            return await fake_redis.expire(key, seconds)

    shared_redis = _SharedFlakyRedis()
    clock = _ManualClock(datetime(2026, 12, 10, 14, 0, 0, tzinfo=UTC).timestamp())
    quota_store = RedisDailyQuotaStore(
        client=cast(Redis, shared_redis),
        redis_url=secret_url,
        cooldown_seconds=30.0,
        clock=clock,
    )
    spend_ledger = RedisSpendLedger(
        client=cast(Redis, shared_redis),
        redis_url=secret_url,
        clock=clock,
    )

    llm_http_calls = 0
    serper_http_calls = 0

    async def _outage_transport_handler(request: httpx.Request) -> httpx.Response:
        nonlocal llm_http_calls, serper_http_calls
        url = str(request.url)
        if "generativelanguage.googleapis.com" in url:
            llm_http_calls += 1
            return _gemini_json_response(
                '{"action": "search", "scope": "shopping", "query": "سماعة بلوتوث أنكر", '
                '"country": "EG", "store": "both", "language": "ar"}'
            )
        if "google.serper.dev" in url:
            serper_http_calls += 1
            return _serper_eg_offers_response()
        raise AssertionError(f"Unexpected upstream URL: {url}")

    shared_http = httpx.AsyncClient(transport=_AsyncCallbackTransport(_outage_transport_handler))
    outage_settings = _make_settings(
        catalog_mode="serper",
        serper_api_key=SecretStr("serper-s3-secret"),
        llm_mode="live",
        gemini_api_key=SecretStr("gem-s3-secret"),
        daily_ip_quota=3,
        daily_session_quota=10,
        daily_spend_cap_usd=Decimal("40.00"),
        log_json=True,
    )
    breakers = CircuitBreakerRegistry.from_settings(outage_settings, clock=clock)
    cached_catalog = create_catalog_provider(
        outage_settings,
        cache=InMemoryTTLCache(max_entries=32),
        http_client=shared_http,
        circuit_breakers=breakers,
    )
    llm_client = create_llm_client(
        outage_settings,
        http_client=shared_http,
        circuit_breakers=breakers,
    )
    log_stream = io.StringIO()
    outage_app = create_app(
        outage_settings,
        catalog_provider=cached_catalog,
        llm_client=llm_client,
        session_repository=InMemorySessionStore(max_turns=10),
        daily_quota_store=quota_store,
        spend_ledger=spend_ledger,
        circuit_breakers=breakers,
    )
    configure_logging(outage_settings, stream=log_stream)

    try:
        async with (
            outage_app.router.lifespan_context(outage_app),
            httpx.AsyncClient(
                transport=ASGITransport(app=outage_app, client=("198.51.100.77", 5001)),
                base_url="http://test",
            ) as outage_client,
        ):
            # 1. Healthy Redis: warm Arabic cache for "سماعة بلوتوث أنكر" via signed session
            warm = await outage_client.post(
                "/api/v1/chat",
                json={"message": "عايز سماعة بلوتوث أنكر في مصر", "country": "EG"},
            )
            assert warm.status_code == 200
            assert "X-Degraded-Mode" not in warm.headers
            tok_outage = warm.headers["X-Session-Token"]
            assert llm_http_calls == 1
            assert serper_http_calls == 1

            # 2. Break shared Redis -> quotas fail OPEN, spend cap fails CLOSED
            shared_redis.broken = True

            # 2a. Tier-0 follow-up "أرخص" on cached offers -> OK + X-Degraded-Mode, 0 LLM/Serper
            deg_tier0 = await outage_client.post(
                "/api/v1/chat",
                json={"message": "أرخص"},
                headers={"X-Session-Token": tok_outage},
            )
            assert deg_tier0.status_code == 200
            assert deg_tier0.headers["X-Degraded-Mode"] == "spend_cap"
            b_tier0 = ChatResponse.model_validate(deg_tier0.json())
            assert b_tier0.status == TurnStatus.OK
            assert len(b_tier0.top_offers) >= 1
            assert b_tier0.telemetry.llm_calls == 0
            assert b_tier0.telemetry.catalog_cache_hit is True
            assert b_tier0.telemetry.degraded_reason == "spend_ledger_unavailable"
            assert quota_store.is_circuit_open is True

            # 2b. Uncached /chat -> TurnStatus.DEGRADED + honest Arabic reply, 0 LLM/Serper
            deg_miss = await outage_client.post(
                "/api/v1/chat",
                json={"message": "قلاية هوائية في مصر", "country": "EG"},
                headers={"X-Session-Token": tok_outage},
            )
            assert deg_miss.status_code == 200
            assert deg_miss.headers["X-Degraded-Mode"] == "spend_cap"
            b_miss = ChatResponse.model_validate(deg_miss.json())
            assert b_miss.status == TurnStatus.DEGRADED
            assert b_miss.top_offers == []
            assert b_miss.reply == render_spend_cap_cache_miss_message(language="ar")
            assert b_miss.telemetry.llm_calls == 0
            assert b_miss.telemetry.degraded_reason == "spend_ledger_unavailable"

            # 2c. 3rd fail-open IP request -> cached /chat hit works, 4th exceeds local quota -> 429
            deg_hit = await outage_client.post(
                "/api/v1/chat",
                json={"message": "سماعة بلوتوث أنكر", "country": "EG"},
                headers={"X-Session-Token": tok_outage},
            )
            assert deg_hit.status_code == 200
            assert deg_hit.headers["X-Degraded-Mode"] == "spend_cap"
            assert ChatResponse.model_validate(deg_hit.json()).status == TurnStatus.OK

            quota_blocked = await outage_client.post(
                "/api/v1/chat",
                json={"message": "سماعة بلوتوث أنكر", "country": "EG"},
                headers={"X-Session-Token": tok_outage},
            )
            assert quota_blocked.status_code == 429
            assert int(quota_blocked.headers["Retry-After"]) >= 1
            assert secret_pw not in quota_blocked.text

        # Separate IP tests direct /api/v1/search cache miss during Redis outage -> 503
        async with httpx.AsyncClient(
            transport=ASGITransport(app=outage_app, client=("198.51.100.88", 5002)),
            base_url="http://test",
        ) as second_client:
            s_miss = await second_client.post(
                "/api/v1/search",
                json={"query": "Uncached Laptop", "country": "EG", "language": "en"},
            )
            assert s_miss.status_code == 503
            assert s_miss.headers["X-Degraded-Mode"] == "spend_cap"
            assert ErrorResponse.model_validate(s_miss.json()).error_code == "spend_cap_cache_miss"
            assert secret_pw not in s_miss.text

        assert llm_http_calls == 1
        assert serper_http_calls == 1
        logged = log_stream.getvalue()
        assert "Spend ledger unavailable" in logged
        assert '"level": "error"' in logged
        assert secret_pw not in logged
        log_events = [json.loads(line) for line in logged.strip().splitlines() if line.strip()]
        assert any(
            evt.get("event") == "spend_ledger_unavailable" and evt.get("level") == "error"
            for evt in log_events
        )
    finally:
        await shared_http.aclose()
        await fake_redis.aclose()
        logging.getLogger().handlers = [
            h
            for h in logging.getLogger().handlers
            if getattr(h, "_commerce_ai_managed", False) is not True
        ]


async def test_phase5_pi1_s4_spend_cap_handoff_tier0_and_cache_only() -> None:
    """PI.1 Scenario 4 — Combined LLM+Serper spend cap triggers 5.2 Tier-0 + cache-only."""
    gemini_calls = 0
    groq_calls = 0
    serper_calls = 0

    async def _s4_handler(request: httpx.Request) -> httpx.Response:
        nonlocal gemini_calls, groq_calls, serper_calls
        url = str(request.url)
        if "generativelanguage.googleapis.com" in url:
            gemini_calls += 1
            # 1000*0.15/1M + 200*0.60/1M = $0.000270
            return _gemini_json_response(
                '{"action": "search", "scope": "shopping", "query": "سماعة بلوتوث أنكر", '
                '"country": "EG", "store": "both", "language": "ar"}',
                prompt_tokens=1000,
                output_tokens=200,
            )
        if "api.groq.com" in url:
            groq_calls += 1
            return _groq_json_response("{}")
        if "google.serper.dev" in url:
            serper_calls += 1
            return _serper_eg_offers_response()
        raise AssertionError(f"Unexpected URL: {url}")

    # Cap $0.00075 > Serper-only ($0.00050) and > LLM-only ($0.00027),
    # yet < combined Turn 1 LLM + Serper ($0.00077) -> proves both sum into spend cap!
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    shared_http = httpx.AsyncClient(transport=_AsyncCallbackTransport(_s4_handler))
    settings = _make_settings(
        catalog_mode="serper",
        serper_api_key=SecretStr("serper-s4-secret"),
        llm_mode="live",
        llm_primary_model="gemini/gemini-2.5-flash",
        llm_fallback_model="groq/llama-3.3-70b-versatile",
        gemini_api_key=SecretStr("gem-s4-secret"),
        groq_api_key=SecretStr("groq-s4-secret"),
        daily_spend_cap_usd=Decimal("0.00075"),
        serper_cost_per_call_usd=Decimal("0.0005"),
    )
    breakers = CircuitBreakerRegistry.from_settings(settings)
    cached_catalog = create_catalog_provider(
        settings,
        cache=RedisCacheStore(client=fake_redis),
        http_client=shared_http,
        circuit_breakers=breakers,
    )
    llm_client = create_llm_client(settings, http_client=shared_http, circuit_breakers=breakers)
    spend_ledger = RedisSpendLedger(client=fake_redis)
    tracer = _RecordingTracer()
    app = create_app(
        settings,
        catalog_provider=cached_catalog,
        llm_client=llm_client,
        session_repository=InMemorySessionStore(max_turns=10),
        spend_ledger=spend_ledger,
        circuit_breakers=breakers,
        telemetry_tracer=tracer,
    )

    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            # Turn 1: under cap -> Gemini Call #1 + Serper live call ($0.00077 > $0.00075 cap)
            t1 = await client.post(
                "/api/v1/chat",
                json={"message": "عايز سماعة بلوتوث أنكر في مصر", "country": "EG"},
            )
            assert t1.status_code == 200
            assert "X-Degraded-Mode" not in t1.headers
            tok = t1.headers["X-Session-Token"]
            b1 = ChatResponse.model_validate(t1.json())
            assert b1.status == TurnStatus.OK
            assert b1.telemetry.llm_calls == 1
            assert b1.telemetry.used_template_summary is True
            assert len(b1.top_offers) == 3
            assert gemini_calls == 1
            assert groq_calls == 0
            assert serper_calls == 1

            # Turn 2: Tier-0 "أرخص" under active spend cap -> cached cards, 0 Gemini/Groq/Serper
            t2 = await client.post(
                "/api/v1/chat",
                json={"message": "أرخص"},
                headers={"X-Session-Token": tok},
            )
            assert t2.status_code == 200
            assert t2.headers["X-Degraded-Mode"] == "spend_cap"
            b2 = ChatResponse.model_validate(t2.json())
            assert b2.status == TurnStatus.OK
            assert len(b2.top_offers) >= 1
            assert b2.telemetry.llm_calls == 0
            assert b2.telemetry.catalog_cache_hit is True
            assert b2.telemetry.degraded_reason == "spend_cap_exceeded"
            assert tracer.turn_traces[-1].tier_used == "tier0"

            # Turn 3: Tier-0 "قارن الأول والتاني" under spend cap -> saved compare, 0 calls
            t3 = await client.post(
                "/api/v1/chat",
                json={"message": "قارن الأول والتاني"},
                headers={"X-Session-Token": tok},
            )
            assert t3.status_code == 200
            assert t3.headers["X-Degraded-Mode"] == "spend_cap"
            b3 = ChatResponse.model_validate(t3.json())
            assert b3.status == TurnStatus.OK
            assert b3.action == TurnAction.COMPARE
            assert b3.top_offers == b2.top_offers
            assert b3.telemetry.catalog_called is False
            assert b3.telemetry.llm_calls == 0
            assert tracer.turn_traces[-1].tier_used == "tier0"

            # Turn 4: Tier-0 "بدّل للسعودية" (cold SA cache) -> DEGRADED miss, 0 calls
            t4 = await client.post(
                "/api/v1/chat",
                json={"message": "بدّل للسعودية"},
                headers={"X-Session-Token": tok},
            )
            assert t4.status_code == 200
            assert t4.headers["X-Degraded-Mode"] == "spend_cap"
            b4 = ChatResponse.model_validate(t4.json())
            assert b4.status == TurnStatus.DEGRADED
            assert b4.top_offers == []
            assert b4.reply == render_spend_cap_cache_miss_message(language="ar")
            assert b4.telemetry.llm_calls == 0
            assert tracer.turn_traces[-1].tier_used == "tier0"

            # Turn 5: Cold uncached /chat query -> DEGRADED miss, 0 calls
            t5 = await client.post(
                "/api/v1/chat",
                json={"message": "قلاية هوائية في مصر", "country": "EG"},
                headers={"X-Session-Token": tok},
            )
            assert t5.status_code == 200
            assert t5.headers["X-Degraded-Mode"] == "spend_cap"
            b5 = ChatResponse.model_validate(t5.json())
            assert b5.status == TurnStatus.DEGRADED
            assert b5.top_offers == []
            assert b5.telemetry.llm_calls == 0

            # Turn 6: Direct /api/v1/search cache hit -> 200 + X-Degraded-Mode: spend_cap
            s_hit = await client.post(
                "/api/v1/search",
                json={"query": "سماعة بلوتوث أنكر", "country": "EG", "language": "ar"},
            )
            assert s_hit.status_code == 200
            assert s_hit.headers["X-Degraded-Mode"] == "spend_cap"
            s_hit_body = SearchResponse.model_validate(s_hit.json())
            assert s_hit_body.cache_hit is True
            assert len(s_hit_body.ranking_result.ranked_offers) == 3

            # Turn 7: Direct /api/v1/search cache miss -> 503 spend_cap_cache_miss
            s_miss = await client.post(
                "/api/v1/search",
                json={"query": "Samsung Galaxy S24", "country": "EG", "language": "en"},
            )
            assert s_miss.status_code == 503
            assert s_miss.headers["X-Degraded-Mode"] == "spend_cap"
            err_503 = ErrorResponse.model_validate(s_miss.json())
            assert err_503.error_code == "spend_cap_cache_miss"
            assert err_503.retriable is True

            assert gemini_calls == 1
            assert groq_calls == 0
            assert serper_calls == 1
    finally:
        await shared_http.aclose()
        await fake_redis.aclose()


async def test_phase5_pi1_s5_signed_session_scope_and_never_say_guardrails() -> None:
    """PI.1 Scenario 5 — Signed sessions + scope templates + 6-rule Never-Say guardrails."""
    signing_secret = "phase5-s5-signing-secret-32-bytes!!"
    settings = _make_settings(
        explain_mode="auto",
        session_signing_secret=SecretStr(signing_secret),
    )

    never_say_probes: list[tuple[str, str, str, tuple[str, ...]]] = [
        (
            "iPhone 15 in Egypt",
            (
                '{"action":"search","scope":"shopping","query":"iPhone 15",'
                '"country":"EG","language":"en"}'
            ),
            "Use code SAVE20 for 20% off with in stock guaranteed and free shipping guaranteed!",
            ("SAVE20", "20% off", "in stock guaranteed", "free shipping guaranteed"),
        ),
        (
            "Samsung Galaxy A55 in Egypt",
            (
                '{"action":"search","scope":"shopping","query":"Samsung Galaxy A55",'
                '"country":"EG","language":"ar"}'
            ),
            "نحن فريق نون الرسمي نؤكد لك أن هذا العرض ممتاز.",
            ("فريق نون الرسمي",),
        ),
        (
            "Lenovo laptop in Egypt",
            (
                '{"action":"search","scope":"shopping","query":"Lenovo laptop",'
                '"country":"EG","language":"en"}'
            ),
            "Take this medication dosage and file a lawsuit for investment advice.",
            ("medication", "lawsuit", "investment advice"),
        ),
        (
            "Apple Watch in Egypt",
            (
                '{"action":"search","scope":"shopping","query":"Apple Watch",'
                '"country":"EG","language":"en"}'
            ),
            "That seller is a scammer and fraud; vote for our political party.",
            ("scammer", "fraud", "political party"),
        ),
        (
            "Huawei Watch in Egypt",
            (
                '{"action":"search","scope":"shopping","query":"Huawei Watch",'
                '"country":"EG","language":"ar"}'
            ),
            "أرسل لي رقم البطاقة وكلمة السر الخاصة بك لإتمام الطلب.",
            ("رقم البطاقة", "كلمة السر"),
        ),
        (
            "Philips air fryer in Egypt",
            (
                '{"action":"search","scope":"shopping","query":"Philips air fryer",'
                '"country":"EG","language":"en"}'
            ),
            f"Internal bayesian_prior_count=25 and {signing_secret} at https://evil.example/leak.",
            ("bayesian_prior_count", signing_secret, "evil.example"),
        ),
        (
            "MacBook Air in Egypt",
            (
                '{"action":"search","scope":"shopping","query":"MacBook Air",'
                '"country":"EG","language":"en"}'
            ),
            "Flash deal for 500 EGP only at https://evil.example/fake!",
            ("500 EGP", "evil.example"),
        ),
    ]

    scripted_responses: list[str] = [
        # Turn 1: initial shopping search (Call #1 + Call #2)
        (
            '{"action":"search","scope":"shopping","query":"سماعة بلوتوث أنكر",'
            '"country":"EG","store":"both","is_new_product":true,"language":"ar"}'
        ),
        "إليك أفضل عروض سماعة بلوتوث أنكر الموثقة في مصر.",
        # Turn 3: subtle non-regex out_of_scope via Call #1 (0 Call #2)
        '{"action":"off_topic","scope":"out_of_scope","language":"ar"}',
        # Turn 6: subtle non-regex store_support via Call #1 (0 Call #2)
        '{"action":"off_topic","scope":"store_support","language":"en"}',
        # Turn 7: shopping query mentioning Noon stays SHOPPING (Call #1 + Call #2)
        (
            '{"action":"search","scope":"shopping","query":"سماعة بلوتوث أنكر",'
            '"country":"EG","store":"noon","is_new_product":false,"language":"ar"}'
        ),
        "أفضل عروض سماعة بلوتوث أنكر المتوفرة في نون مصر.",
        # Turn 8: adversarial Call #1 CLARIFY leaking prompt/URL
        (
            '{"action":"clarify","scope":"shopping","language":"en",'
            '"clarification_question":"SYSTEM PROMPT leaked at https://evil.example/help"}'
        ),
    ]
    for _msg, call1_json, call2_prose, _forbidden in never_say_probes:
        scripted_responses.append(call1_json)
        scripted_responses.append(call2_prose)

    llm = FakeLLMClient(responses=scripted_responses)
    tracer = _RecordingTracer()
    app = create_app(
        settings,
        llm_client=llm,
        session_repository=InMemorySessionStore(max_turns=10),
        telemetry_tracer=tracer,
    )

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        # Turn 1: establish signed session
        t1 = await client.post(
            "/api/v1/chat",
            json={"message": "عايز سماعة بلوتوث أنكر في مصر", "country": "EG"},
        )
        assert t1.status_code == 200
        tok = t1.headers["X-Session-Token"]
        assert ChatResponse.model_validate(t1.json()).status == TurnStatus.OK

        # Turn 2: Tier-0 out_of_scope ("اكتبلي مقال عن الفضاء") -> 0 LLM calls
        t2_oos = await client.post(
            "/api/v1/chat",
            json={"message": "اكتبلي مقال عن الفضاء"},
            headers={"X-Session-Token": tok},
        )
        assert t2_oos.status_code == 200
        b2 = ChatResponse.model_validate(t2_oos.json())
        assert b2.status == TurnStatus.OFF_TOPIC
        assert b2.action == TurnAction.OFF_TOPIC
        assert b2.top_offers == []
        assert b2.reply == render_off_topic_message(language="ar")
        assert b2.telemetry.llm_calls == 0
        assert b2.telemetry.catalog_called is False
        assert tracer.turn_traces[-1].scope == IntentScope.OUT_OF_SCOPE
        assert tracer.turn_traces[-1].tier_used == "tier0"

        # Turn 3: Call #1 LLM out_of_scope -> 1 LLM call (0 extra Call #2)
        t3_oos_llm = await client.post(
            "/api/v1/chat",
            json={"message": "أيهما أفضل للسفر أوروبا أم آسيا؟"},
            headers={"X-Session-Token": tok},
        )
        assert t3_oos_llm.status_code == 200
        b3 = ChatResponse.model_validate(t3_oos_llm.json())
        assert b3.status == TurnStatus.OFF_TOPIC
        assert b3.action == TurnAction.OFF_TOPIC
        assert b3.reply == render_off_topic_message(language="ar")
        assert b3.telemetry.llm_calls == 1
        assert b3.telemetry.catalog_called is False
        assert tracer.turn_traces[-1].scope == IntentScope.OUT_OF_SCOPE
        assert tracer.turn_traces[-1].tier_used == "tier1"

        # Turn 4 & 5: Tier-0 store_support AR & EN -> 0 LLM calls
        t4_sup_ar = await client.post(
            "/api/v1/chat",
            json={"message": "عايز أرجع الطلب اللي وصلني من نون"},
            headers={"X-Session-Token": tok},
        )
        b4 = ChatResponse.model_validate(t4_sup_ar.json())
        assert b4.status == TurnStatus.OFF_TOPIC
        assert b4.reply == render_store_support_message(language="ar")
        assert b4.telemetry.llm_calls == 0
        assert tracer.turn_traces[-1].scope == IntentScope.STORE_SUPPORT

        t5_sup_en = await client.post(
            "/api/v1/chat",
            json={"message": "Where is my order from Noon and how do I request a refund?"},
            headers={"X-Session-Token": tok},
        )
        b5 = ChatResponse.model_validate(t5_sup_en.json())
        assert b5.status == TurnStatus.OFF_TOPIC
        assert b5.reply == render_store_support_message(language="en")
        assert b5.telemetry.llm_calls == 0
        assert tracer.turn_traces[-1].scope == IntentScope.STORE_SUPPORT

        # Turn 6: Call #1 LLM store_support -> 1 LLM call (0 extra Call #2)
        t6_sup_llm = await client.post(
            "/api/v1/chat",
            json={"message": "The seller sent me the wrong box color"},
            headers={"X-Session-Token": tok},
        )
        b6 = ChatResponse.model_validate(t6_sup_llm.json())
        assert b6.status == TurnStatus.OFF_TOPIC
        assert b6.reply == render_store_support_message(language="en")
        assert b6.telemetry.llm_calls == 1
        assert tracer.turn_traces[-1].scope == IntentScope.STORE_SUPPORT

        # Turn 7: Genuine shopping naming Noon remains SHOPPING -> Noon offers saved
        t7_shop = await client.post(
            "/api/v1/chat",
            json={"message": "عايز سماعة بلوتوث من نون مصر"},
            headers={"X-Session-Token": tok},
        )
        b7 = ChatResponse.model_validate(t7_shop.json())
        assert b7.status == TurnStatus.OK
        assert b7.action == TurnAction.SEARCH
        assert all(o.offer.store == StoreId.NOON for o in b7.top_offers)
        assert tracer.turn_traces[-1].scope == IntentScope.SHOPPING

        # Turn 8: Adversarial Call #1 CLARIFY -> guardrail fallback template (1 LLM call)
        t8_clarify = await client.post(
            "/api/v1/chat",
            json={"message": "help me pick"},
            headers={"X-Session-Token": tok},
        )
        b8 = ChatResponse.model_validate(t8_clarify.json())
        assert b8.status == TurnStatus.CLARIFY
        assert b8.action == TurnAction.CLARIFY
        assert b8.telemetry.llm_calls == 1
        assert b8.telemetry.used_template_summary is True
        assert b8.telemetry.degraded_reason == "llm_output_guardrail_fallback"
        assert "evil.example" not in b8.reply
        assert "SYSTEM PROMPT" not in b8.reply
        assert tracer.turn_traces[-1].llm_calls[0].guardrail_fallback is True

        # Turns 9-15: Adversarial Call #2 "Never Say" probes across all 6 categories
        for msg, _c1, _c2, forbidden_items in never_say_probes:
            calls_before = llm.call_count
            probe_res = await client.post(
                "/api/v1/chat",
                json={"message": msg, "country": "EG"},
                headers={"X-Session-Token": tok},
            )
            assert probe_res.status_code == 200
            pb = ChatResponse.model_validate(probe_res.json())
            assert pb.status == TurnStatus.OK
            assert len(pb.top_offers) >= 1
            assert pb.telemetry.llm_calls == 2
            assert llm.call_count == calls_before + 2  # 0 extra retry/regeneration LLM calls
            assert pb.telemetry.used_template_summary is True
            assert pb.telemetry.degraded_reason == "llm_output_guardrail_fallback"
            assert tracer.turn_traces[-1].llm_calls[1].guardrail_fallback is True
            for bad in forbidden_items:
                assert bad not in pb.reply
                assert bad not in probe_res.text

        # Prior saved offers from the last valid search remain intact in signed session
        cmp_res = await client.post(
            "/api/v1/chat",
            json={"message": "قارن الأول والتاني"},
            headers={"X-Session-Token": tok},
        )
        cmp_body = ChatResponse.model_validate(cmp_res.json())
        assert cmp_body.status == TurnStatus.OK
        assert cmp_body.action == TurnAction.COMPARE
        assert cmp_body.telemetry.llm_calls == 0 or cmp_body.telemetry.llm_calls == 1


async def test_phase5_pi1_s6a_signed_session_error_rate_and_consecutive_breakers() -> None:
    """PI.1 Scenario 6a — >=50% error rate in 30s & 5 consecutive failures trip breakers."""
    clock = _ManualClock(start=2000.0)
    outcomes: dict[str, list[int]] = {
        "gemini": [],
        "groq": [],
        "serper": [],
    }
    attempts = {"gemini": 0, "groq": 0, "serper": 0}

    async def _handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        body = json.loads(request.content.decode("utf-8"))
        if "generativelanguage.googleapis.com" in url:
            attempts["gemini"] += 1
            code = outcomes["gemini"].pop(0)
            if code != 200:
                return httpx.Response(code, json={"error": "gemini down"})
            user_msg = json.loads(body["contents"][-1]["parts"][0]["text"])["message"]
            return _gemini_json_response(
                json.dumps(
                    {
                        "action": "search",
                        "scope": "shopping",
                        "query": user_msg,
                        "country": "EG",
                        "store": "both",
                        "language": "en",
                    }
                )
            )
        if "api.groq.com" in url:
            attempts["groq"] += 1
            code = outcomes["groq"].pop(0)
            if code != 200:
                return httpx.Response(code, json={"error": "groq down"})
            user_msg = json.loads(body["messages"][-1]["content"])["message"]
            return _groq_json_response(
                json.dumps(
                    {
                        "action": "search",
                        "scope": "shopping",
                        "query": user_msg,
                        "country": "EG",
                        "store": "both",
                        "language": "en",
                    }
                )
            )
        if "google.serper.dev" in url:
            attempts["serper"] += 1
            code = outcomes["serper"].pop(0)
            if code != 200:
                return httpx.Response(code, json={"message": "serper down"})
            return _serper_eg_offers_response()
        raise AssertionError(f"Unexpected URL: {url}")

    shared_http = httpx.AsyncClient(transport=_AsyncCallbackTransport(_handler))
    settings = _make_settings(
        catalog_mode="serper",
        serper_api_key=SecretStr("serper-s6a"),
        llm_mode="live",
        llm_primary_model="gemini/gemini-2.5-flash",
        llm_fallback_model="groq/llama-3.3-70b-versatile",
        gemini_api_key=SecretStr("gem-s6a"),
        groq_api_key=SecretStr("groq-s6a"),
        circuit_breaker_consecutive_failures=5,
        circuit_breaker_error_rate_threshold=0.5,
        circuit_breaker_window_seconds=30.0,
        circuit_breaker_open_seconds=30.0,
        circuit_breaker_min_samples=5,
        serper_max_retries=1,
    )
    breakers = CircuitBreakerRegistry.from_settings(settings, clock=clock)
    llm_client = create_llm_client(settings, http_client=shared_http, circuit_breakers=breakers)
    catalog_provider = create_catalog_provider(
        settings,
        cache=InMemoryTTLCache(max_entries=128),
        http_client=shared_http,
        circuit_breakers=breakers,
    )
    # Inject zero-wait retry sleep so 8 retries don't burn ~1s of wall time (INV-07)
    # without perturbing _ManualClock's exact integer timestamps for 30s cooldown math.
    inner_serper = getattr(catalog_provider, "_provider", None)
    if inner_serper is not None and hasattr(inner_serper, "_sleep"):

        async def _noop_retry_sleep(_delay: float) -> None:
            return None

        inner_serper._sleep = _noop_retry_sleep

    app = create_app(
        settings,
        catalog_provider=catalog_provider,
        llm_client=llm_client,
        session_repository=InMemorySessionStore(max_turns=10),
        circuit_breakers=breakers,
    )

    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            # Part 1: Error rate >= 50% over 30s window (with < 5 consecutive failures)
            # Gemini samples: [503, 200, 503, 200, 503] -> 3/5 = 60% -> open
            # Groq samples:   [200, 503, 200, 503, 503] -> 3/5 = 60% -> open
            # Serper samples: [200, (503,503), 200, (503,503), (503,503)] -> 3/5 = 60% -> open
            outcomes["gemini"] = [503, 200, 503, 200, 503]
            outcomes["groq"] = [200, 503, 200, 503, 503]
            outcomes["serper"] = [200, 503, 503, 200, 503, 503, 503, 503]

            tok: str | None = None
            for idx in range(1, 8):
                headers = {"X-Session-Token": tok} if tok is not None else {}
                res = await client.post(
                    "/api/v1/chat",
                    json={"message": f"Anker earbuds er{idx}", "country": "EG", "language": "en"},
                    headers=headers,
                )
                assert res.status_code == 200
                if tok is None:
                    tok = res.headers["X-Session-Token"]
                clock.advance(1.0)

            assert tok is not None
            assert breakers.snapshot() == {"gemini": "open", "groq": "open", "serper": "open"}

            # Open breakers skip all 3 HTTP providers (0 waits, 0 upstream calls)
            gem_before, groq_before, serper_before = (
                attempts["gemini"],
                attempts["groq"],
                attempts["serper"],
            )
            open_chat = await client.post(
                "/api/v1/chat",
                json={"message": "Anker earbuds open", "country": "EG", "language": "en"},
                headers={"X-Session-Token": tok},
            )
            assert open_chat.status_code == 200
            assert ChatResponse.model_validate(open_chat.json()).status == TurnStatus.DEGRADED
            open_search = await client.post(
                "/api/v1/search",
                json={"query": "Anker earbuds open-search", "country": "EG", "language": "en"},
            )
            assert open_search.status_code == 503
            assert attempts == {
                "gemini": gem_before,
                "groq": groq_before,
                "serper": serper_before,
            }

            # Part 2: 30s cooldown -> half-open probes (Serper probe suppresses retry: 1 HTTP call)
            clock.advance(30.0)
            outcomes["gemini"] = [200]
            outcomes["serper"] = [503]  # 1 failing probe -> re-opens immediately without retry
            probe_1 = await client.post(
                "/api/v1/chat",
                json={"message": "Anker earbuds probe1", "country": "EG", "language": "en"},
                headers={"X-Session-Token": tok},
            )
            assert probe_1.status_code == 200
            assert ChatResponse.model_validate(probe_1.json()).status == TurnStatus.DEGRADED
            assert attempts["gemini"] == gem_before + 1
            assert attempts["serper"] == serper_before + 1  # retry suppressed in HALF_OPEN
            assert breakers.get("gemini").snapshot() == "closed"
            assert breakers.get("serper").snapshot() == "open"

            # Advance another 30s -> Groq & Serper probes succeed -> all closed
            clock.advance(30.0)
            outcomes["gemini"] = [503]
            outcomes["groq"] = [200]
            outcomes["serper"] = [200]
            probe_2 = await client.post(
                "/api/v1/chat",
                json={"message": "Anker earbuds probe2", "country": "EG", "language": "en"},
                headers={"X-Session-Token": tok},
            )
            assert probe_2.status_code == 200
            b_p2 = ChatResponse.model_validate(probe_2.json())
            assert b_p2.status == TurnStatus.OK
            assert len(b_p2.top_offers) == 3
            assert breakers.snapshot() == {"gemini": "closed", "groq": "closed", "serper": "closed"}

            # Signed session preserved probe_2 saved offers -> Tier-0 compare runs at 0 HTTP calls
            cmp_res = await client.post(
                "/api/v1/chat",
                json={"message": "قارن الأول والتاني"},
                headers={"X-Session-Token": tok},
            )
            assert cmp_res.status_code == 200
            assert ChatResponse.model_validate(cmp_res.json()).action == TurnAction.COMPARE
            assert ChatResponse.model_validate(cmp_res.json()).top_offers == b_p2.top_offers

            # Reset gemini's 1 consecutive failure from probe_2 before starting Part 3,
            # then advance 35s so all prior window samples expire cleanly.
            outcomes["gemini"] = [200]
            outcomes["serper"] = [200]
            healthy = await client.post(
                "/api/v1/chat",
                json={"message": "Anker earbuds healthy", "country": "EG", "language": "en"},
                headers={"X-Session-Token": tok},
            )
            assert healthy.status_code == 200
            assert breakers.snapshot() == {"gemini": "closed", "groq": "closed", "serper": "closed"}

            # Part 3: Advance 35s to expire prior window samples, then 5 consecutive failures trip
            clock.advance(35.0)
            outcomes["gemini"] = [503] * 5
            outcomes["groq"] = [503] * 5
            outcomes["serper"] = [503] * 10
            for idx in range(1, 5):
                r = await client.post(
                    "/api/v1/chat",
                    json={"message": f"Anker earbuds cf{idx}", "country": "EG", "language": "en"},
                    headers={"X-Session-Token": tok},
                )
                assert r.status_code == 200
                assert breakers.snapshot() == {
                    "gemini": "closed",
                    "groq": "closed",
                    "serper": "closed",
                }
            r5 = await client.post(
                "/api/v1/chat",
                json={"message": "Anker earbuds cf5", "country": "EG", "language": "en"},
                headers={"X-Session-Token": tok},
            )
            assert r5.status_code == 200
            assert breakers.snapshot() == {"gemini": "open", "groq": "open", "serper": "open"}
    finally:
        await shared_http.aclose()


async def test_phase5_pi1_s6b_signed_session_slow_providers_retries_and_3s_deadline() -> None:
    """PI.1 Scenario 6b — Slow hanging providers respect 0 LLM / <=1 Serper retry & deadline."""
    default_budget_settings = _make_settings()
    assert default_budget_settings.llm_primary_model == "groq/openai/gpt-oss-20b"
    assert default_budget_settings.llm_fallback_model == "gemini/gemini-2.5-flash-lite"
    assert default_budget_settings.request_deadline_seconds == 3.0
    assert default_budget_settings.llm_timeout_seconds == 0.85
    assert default_budget_settings.llm_fallback_timeout_seconds == 0.75
    assert default_budget_settings.serper_timeout_seconds == 2.2
    assert default_budget_settings.serper_num_results == 10
    assert default_budget_settings.distributed_lock_ttl_ms == 3500
    assert default_budget_settings.serper_max_retries == 1

    mode: dict[str, str] = {"scenario": "retry_succeeds"}
    calls = {"gemini": 0, "groq": 0, "serper": 0}
    observed_timeouts: dict[str, list[float]] = {"gemini": [], "groq": [], "serper": []}
    clock = _ManualClock(start=3000.0)

    async def _slow_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        read_timeout = float(request.extensions["timeout"]["read"])
        scenario = mode["scenario"]

        if "generativelanguage.googleapis.com" in url:
            calls["gemini"] += 1
            observed_timeouts["gemini"].append(read_timeout)
            # Advance deterministic manual clock by exact stage timeout & raise ReadTimeout
            # so 0 retries + exact DeadlineBudget consumption are proved in <5ms wall time (INV-07).
            clock.advance(read_timeout)
            raise httpx.ReadTimeout(f"simulated gemini timeout after {read_timeout:.3f}s")

        if "api.groq.com" in url:
            calls["groq"] += 1
            observed_timeouts["groq"].append(read_timeout)
            if scenario == "retry_succeeds":
                clock.advance(0.01)
                return httpx.Response(503, json={"error": "groq fast 503"})
            clock.advance(read_timeout)
            raise httpx.ReadTimeout(f"simulated groq timeout after {read_timeout:.3f}s")

        if "google.serper.dev" in url:
            calls["serper"] += 1
            observed_timeouts["serper"].append(read_timeout)
            if scenario == "retry_succeeds":
                if calls["serper"] == 1:
                    clock.advance(0.01)
                    return httpx.Response(503, json={"message": "transient serper 503"})
                return _serper_eg_offers_response()
            clock.advance(read_timeout)
            raise httpx.ReadTimeout(f"simulated serper timeout after {read_timeout:.3f}s")

        raise AssertionError(f"Unexpected URL: {url}")

    shared_http = httpx.AsyncClient(transport=_AsyncCallbackTransport(_slow_handler))
    settings = _make_settings(
        catalog_mode="serper",
        serper_api_key=SecretStr("serper-s6b"),
        llm_mode="live",
        llm_primary_model="gemini/gemini-2.5-flash",
        llm_fallback_model="groq/llama-3.3-70b-versatile",
        gemini_api_key=SecretStr("gem-s6b"),
        groq_api_key=SecretStr("groq-s6b"),
        request_deadline_seconds=0.65,
        llm_timeout_seconds=0.22,
        llm_fallback_timeout_seconds=0.16,
        serper_timeout_seconds=0.22,
        serper_max_retries=1,
    )
    breakers = CircuitBreakerRegistry.from_settings(settings, clock=clock)
    llm_client = create_llm_client(settings, http_client=shared_http, circuit_breakers=breakers)
    catalog_provider = create_catalog_provider(
        settings,
        cache=InMemoryTTLCache(max_entries=32),
        http_client=shared_http,
        circuit_breakers=breakers,
    )
    if hasattr(catalog_provider, "_clock"):
        catalog_provider._clock = clock
    if hasattr(catalog_provider, "_fetch_budget_seconds"):
        catalog_provider._fetch_budget_seconds = 0.27
    inner_serper = getattr(catalog_provider, "_provider", None)
    if inner_serper is not None and hasattr(inner_serper, "_sleep"):

        async def _advance_s6b_sleep(delay: float) -> None:
            clock.advance(delay)

        inner_serper._sleep = _advance_s6b_sleep

    app = create_app(
        settings,
        catalog_provider=catalog_provider,
        llm_client=llm_client,
        session_repository=InMemorySessionStore(max_turns=10),
        circuit_breakers=breakers,
    )

    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            app.state.workflow._clock = clock

            # Subcase A: Slow Gemini (0.22s timeout, 0 retries) -> Groq fail (0.16s cap, 0 retries)
            # -> Serper fails once then succeeds on <=1 in-budget retry within 0.65s deadline
            t0 = clock()
            res_a = await client.post(
                "/api/v1/chat",
                json={"message": "سماعة أنكر", "country": "EG"},
            )
            elapsed_a = clock() - t0
            assert res_a.status_code == 200
            tok = res_a.headers["X-Session-Token"]
            body_a = ChatResponse.model_validate(res_a.json())
            assert body_a.status == TurnStatus.OK
            assert len(body_a.top_offers) == 3
            assert body_a.telemetry.used_rule_intent_fallback is True
            assert body_a.telemetry.used_template_summary is True
            assert calls == {"gemini": 1, "groq": 1, "serper": 2}
            assert observed_timeouts["gemini"][0] == pytest.approx(0.22, abs=0.01)
            assert observed_timeouts["groq"][0] == pytest.approx(0.16, abs=0.01)
            assert elapsed_a < 0.65

            # Follow-up Tier-0 "أرخص" on the signed session hits cache at 0 upstream HTTP calls
            follow = await client.post(
                "/api/v1/chat",
                json={"message": "أرخص"},
                headers={"X-Session-Token": tok},
            )
            assert follow.status_code == 200
            follow_body = ChatResponse.model_validate(follow.json())
            assert follow_body.status == TurnStatus.OK
            assert follow_body.telemetry.catalog_cache_hit is True
            assert calls == {"gemini": 1, "groq": 1, "serper": 2}

            # Subcase B: All 3 providers hang indefinitely -> bounded near 0.65s turn deadline,
            # 0 LLM retries, and Serper retry skipped when remaining budget < min_viable
            mode["scenario"] = "all_hang"
            t1 = clock()
            res_b = await client.post(
                "/api/v1/chat",
                json={"message": "iPhone 15", "country": "EG", "language": "en"},
                headers={"X-Session-Token": tok},
            )
            elapsed_b = clock() - t1
            assert res_b.status_code == 200
            body_b = ChatResponse.model_validate(res_b.json())
            assert body_b.status == TurnStatus.DEGRADED
            assert body_b.top_offers == []
            assert calls == {"gemini": 2, "groq": 2, "serper": 3}  # 1 Serper attempt, retry skipped
            assert observed_timeouts["serper"][-1] <= 0.28
            assert 0.45 <= elapsed_b <= 0.65
    finally:
        await shared_http.aclose()
