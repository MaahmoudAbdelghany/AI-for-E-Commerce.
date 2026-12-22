"""Cross-bundle integration tests for credit/failure spend metering, CORS DELETE, and purge."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from httpx import ASGITransport
from pydantic import SecretStr

from commerce_ai.adapters.cache.memory import InMemoryTTLCache
from commerce_ai.adapters.catalog.cached_provider import CachedCatalogProvider
from commerce_ai.adapters.catalog.seed_provider import SeedCatalogProvider
from commerce_ai.adapters.catalog.serper_provider import SerperShoppingProvider
from commerce_ai.adapters.llm.fake import FakeLLMClient
from commerce_ai.adapters.llm.gemini import GeminiLLMClient
from commerce_ai.adapters.llm.openai_compat import OpenAICompatibleLLMClient
from commerce_ai.adapters.llm.router import ModelRouterLLMClient
from commerce_ai.adapters.quota.memory import InMemorySpendLedger
from commerce_ai.adapters.session.factory import create_session_repository
from commerce_ai.adapters.session.memory import InMemorySessionStore
from commerce_ai.agent.graph import ShoppingAssistantWorkflow
from commerce_ai.api.schemas import ChatResponse, ErrorResponse, SearchResponse
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.errors import CatalogProviderError, LLMProviderError, SessionStoreError
from commerce_ai.domain.models import (
    CatalogSearchResult,
    CatalogSourceMode,
    CountryCode,
    FeedbackRecord,
    LLMCallUsage,
    LLMRequest,
    LLMResponse,
    SearchIntent,
    SearchTraceRecord,
    SessionState,
    SpendCheckResult,
    TurnStatus,
    TurnTraceRecord,
)
from commerce_ai.domain.pricing import calculate_turn_cost
from commerce_ai.main import create_app


class _RecordingTracer:
    """In-memory TelemetryTracer capturing TurnTraceRecord and SearchTraceRecord."""

    def __init__(self) -> None:
        self.turn_traces: list[TurnTraceRecord] = []
        self.search_traces: list[SearchTraceRecord] = []

    async def record_chat_turn(self, trace: TurnTraceRecord) -> None:
        self.turn_traces.append(trace)

    async def record_direct_search(self, trace: SearchTraceRecord) -> None:
        self.search_traces.append(trace)

    async def record_feedback(self, record: FeedbackRecord) -> None:
        return None

    async def aclose(self) -> None:
        return None


def _make_settings(**overrides: Any) -> AppSettings:
    defaults: dict[str, Any] = {
        "_env_file": None,
        "database_url": "sqlite+aiosqlite:///:memory:",
        "catalog_mode": "seed",
        "llm_mode": "fake",
        "explain_mode": "template",
        "rate_limit_rpm": 0,
        "response_cache_enabled": False,
        "session_signing_secret": SecretStr("wiring-integration-test-signing-key-32b!"),
    }
    defaults.update(overrides)
    return AppSettings(**defaults)


def _sample_serper_success_json(*, credits: int = 2) -> dict[str, Any]:
    return {
        "credits": credits,
        "shopping": [
            {
                "title": "Anker Soundcore R50i Wireless Earbuds",
                "source": "Noon Egypt",
                "link": "https://www.noon.com/egypt-en/anker-r50i/N53411223A/p/",
                "price": "1,199 EGP",
                "rating": 4.7,
                "ratingCount": 420,
                "productId": "r50i-eg-1",
            },
            {
                "title": "Anker Soundcore P20i Wireless Earbuds",
                "source": "Amazon Egypt",
                "link": "https://www.amazon.eg/dp/B0BTYCRJSS",
                "price": "1,350 EGP",
                "rating": 4.6,
                "ratingCount": 310,
                "productId": "p20i-eg-2",
            },
        ],
    }


async def test_router_failover_meters_primary_failed_usage_and_reasoning_tokens() -> None:
    """(a) Failover preserves primary LLMProviderError(usage) + reasoning_tokens without 2x bill."""

    def _gemini_thought_only_empty(_request: httpx.Request) -> httpx.Response:
        # HTTP 200 where Gemini consumed prompt + thoughtsTokenCount with no non-thought text.
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"text": "internal thinking only", "thought": True},
                            ]
                        }
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 300,
                    "candidatesTokenCount": 0,
                    "thoughtsTokenCount": 120,
                },
            },
        )

    def _groq_reasoning_ok(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": "openai/gpt-oss-20b",
                "choices": [
                    {
                        "message": {
                            "content": (
                                '{"action":"search","scope":"shopping","query":"Anker earbuds",'
                                '"country":"EG","store":"both","language":"en"}'
                            )
                        }
                    }
                ],
                "usage": {
                    "prompt_tokens": 300,
                    "completion_tokens": 80,
                    "completion_tokens_details": {"reasoning_tokens": 25},
                },
            },
        )

    gem_http = httpx.AsyncClient(transport=httpx.MockTransport(_gemini_thought_only_empty))
    groq_http = httpx.AsyncClient(transport=httpx.MockTransport(_groq_reasoning_ok))
    try:
        primary = GeminiLLMClient(
            api_key=SecretStr("AIzaTestPrimaryFailoverKey123"),
            model="gemini/gemini-2.5-flash",
            http_client=gem_http,
        )
        fallback = OpenAICompatibleLLMClient(
            api_key=SecretStr("gsk_TestFallbackFailoverKey123"),
            model="groq/openai/gpt-oss-20b",
            http_client=groq_http,
        )
        router = ModelRouterLLMClient(primary=primary, fallback=fallback)

        spend_ledger = InMemorySpendLedger()
        tracer = _RecordingTracer()
        settings = _make_settings()
        app = create_app(
            settings,
            catalog_provider=SeedCatalogProvider(),
            session_repository=InMemorySessionStore(),
            llm_client=router,
            spend_ledger=spend_ledger,
            telemetry_tracer=tracer,
        )

        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            res = await client.post(
                "/api/v1/chat",
                json={"message": "Find Anker earbuds", "country": "EG", "language": "en"},
                headers={"X-Request-ID": "req-wire-failover-1"},
            )
            assert res.status_code == 200
            body = ChatResponse.model_validate(res.json())
            assert body.status == TurnStatus.OK
            assert body.telemetry.llm_calls == 1
            assert body.telemetry.used_rule_intent_fallback is False

        assert len(tracer.turn_traces) == 1
        trace = tracer.turn_traces[0]
        assert len(trace.llm_calls) == 2

        primary_usage, fallback_usage = trace.llm_calls
        assert primary_usage.provider == "gemini"
        assert primary_usage.model == "gemini-2.5-flash"
        assert primary_usage.input_tokens == 300
        assert primary_usage.output_tokens == 120
        assert primary_usage.reasoning_tokens == 120
        assert primary_usage.used_fallback_model is False

        assert fallback_usage.provider == "groq"
        assert fallback_usage.model == "openai/gpt-oss-20b"
        assert fallback_usage.input_tokens == 300
        assert fallback_usage.output_tokens == 80
        assert fallback_usage.reasoning_tokens == 25
        assert fallback_usage.used_fallback_model is True

        # Gemini: 300*$0.30/1M + 120*$2.50/1M = $0.00039
        # Groq gpt-oss-20b: 300*$0.075/1M + 80*$0.30/1M = $0.0000465 (25 reasoning not 2x billed)
        # Total: $0.0004365; SEED catalog = $0.
        assert trace.cost is not None
        assert trace.cost.catalog_search_cost_usd == Decimal("0")
        assert trace.cost.total_cost_usd == Decimal("0.0004365")

        spend_check = await spend_ledger.check_spend_cap(cap_usd=Decimal("5.00"))
        assert spend_check.current_spend_usd == Decimal("0.000437")
    finally:
        await gem_http.aclose()
        await groq_http.aclose()


async def test_router_failed_turns_meter_billed_tokens_on_rule_and_template_fallback() -> None:
    """(a) Primary + fallback billed LLMProviderErrors are metered on rule & template fallbacks."""
    u_primary = LLMCallUsage(
        task_name="intent_extraction",
        provider="gemini",
        model="gemini-2.5-flash",
        input_tokens=400,
        output_tokens=100,
        reasoning_tokens=100,
        latency_ms=35.0,
    )
    u_fallback = LLMCallUsage(
        task_name="intent_extraction",
        provider="groq",
        model="llama-3.3-70b-versatile",
        input_tokens=400,
        output_tokens=50,
        latency_ms=25.0,
    )

    # Case 1: Primary & fallback both raise billed LLMProviderError -> rule fallback + both billed.
    primary_fail = FakeLLMClient(
        responses=[
            LLMProviderError(
                provider="gemini",
                retriable=False,
                reason="HTTP 200 empty text",
                usage=u_primary,
            )
        ]
    )
    fallback_fail = FakeLLMClient(
        responses=[
            LLMProviderError(
                provider="groq",
                retriable=False,
                reason="HTTP 200 empty choices",
                usage=u_fallback,
            )
        ]
    )
    router_both_fail = ModelRouterLLMClient(primary=primary_fail, fallback=fallback_fail)

    spend_ledger = InMemorySpendLedger()
    tracer = _RecordingTracer()
    app = create_app(
        _make_settings(),
        catalog_provider=SeedCatalogProvider(),
        session_repository=InMemorySessionStore(),
        llm_client=router_both_fail,
        spend_ledger=spend_ledger,
        telemetry_tracer=tracer,
    )

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        res = await client.post(
            "/api/v1/chat",
            json={"message": "Find Anker earbuds", "country": "EG", "language": "en"},
            headers={"X-Request-ID": "req-wire-double-fail"},
        )
        assert res.status_code == 200
        body = ChatResponse.model_validate(res.json())
        assert body.status == TurnStatus.OK
        assert body.telemetry.used_rule_intent_fallback is True
        assert body.telemetry.llm_calls == 1

    assert len(tracer.turn_traces) == 1
    trace = tracer.turn_traces[0]
    assert len(trace.llm_calls) == 2
    assert trace.llm_calls[0].provider == "gemini"
    assert trace.llm_calls[0].used_fallback_model is False
    assert trace.llm_calls[1].provider == "groq"
    assert trace.llm_calls[1].used_fallback_model is True
    expected_cost = calculate_turn_cost(
        (u_primary, u_fallback.model_copy(update={"used_fallback_model": True})),
        catalog_called=True,
        catalog_source_mode=CatalogSourceMode.SEED,
        catalog_cache_hit=False,
    )
    assert trace.cost is not None
    assert trace.cost.total_cost_usd == expected_cost.total_cost_usd
    spend_check = await spend_ledger.check_spend_cap(cap_usd=Decimal("5.00"))
    assert spend_check.current_spend_usd > Decimal("0")

    # Case 2: Primary raises billed LLMProviderError, fallback times out -> primary still metered.
    class _SlowFallbackLLM:
        async def complete(self, request: LLMRequest) -> LLMResponse:
            await asyncio.sleep(0.3)
            return LLMResponse(content="late", provider="groq", model="llama-3.3-70b-versatile")

    router_timeout_fb = ModelRouterLLMClient(
        primary=FakeLLMClient(
            responses=[
                LLMProviderError(
                    provider="gemini",
                    retriable=True,
                    reason="MAX_TOKENS empty",
                    usage=u_primary,
                )
            ]
        ),
        fallback=_SlowFallbackLLM(),
        fallback_timeout_seconds=0.05,
    )
    wf_timeout = ShoppingAssistantWorkflow(
        settings=_make_settings(),
        catalog_provider=SeedCatalogProvider(),
        session_repository=InMemorySessionStore(),
        llm_client=router_timeout_fb,
    )
    turn_timeout = await wf_timeout.run_turn(
        message="Find Anker earbuds",
        default_country=CountryCode.EG,
        language_hint="en",
    )
    assert turn_timeout.telemetry.used_rule_intent_fallback is True
    assert turn_timeout.cost is not None
    # 400*$0.30/1M + 100*$2.50/1M = $0.00012 + $0.00025 = $0.00037
    assert turn_timeout.cost.total_cost_usd == Decimal("0.00037")
    assert turn_timeout.tokens_in == 400
    assert turn_timeout.tokens_out == 100

    # Case 3: Call #2 explain fails over & fails to template -> billed tokens still metered.
    u_explain_fail = LLMCallUsage(
        task_name="offer_explanation",
        provider="gemini",
        model="gemini-2.5-flash",
        input_tokens=500,
        output_tokens=200,
        reasoning_tokens=150,
    )
    explain_primary = FakeLLMClient(
        responses=[
            LLMResponse(
                content=(
                    '{"action":"search","scope":"shopping","query":"Anker earbuds",'
                    '"country":"EG","store":"both","language":"en"}'
                ),
                provider="gemini",
                model="gemini-2.5-flash",
                input_tokens=200,
                output_tokens=40,
            ),
            LLMProviderError(
                provider="gemini",
                retriable=False,
                reason="HTTP 200 thought-only empty",
                usage=u_explain_fail,
            ),
        ]
    )
    wf_explain = ShoppingAssistantWorkflow(
        settings=_make_settings(explain_mode="llm"),
        catalog_provider=SeedCatalogProvider(),
        session_repository=InMemorySessionStore(),
        llm_client=explain_primary,
    )
    turn_explain = await wf_explain.run_turn(
        message="Find Anker earbuds",
        default_country=CountryCode.EG,
        language_hint="en",
    )
    assert turn_explain.status == TurnStatus.OK
    assert turn_explain.telemetry.used_template_summary is True
    assert turn_explain.cost is not None
    # Call #1: 200*0.30 + 40*2.50 = 160 / 1M = 0.00016
    # Call #2 failed: 500*0.30 + 200*2.50 = 650 / 1M = 0.00065 -> total = 0.00081
    assert turn_explain.cost.total_cost_usd == Decimal("0.00081")
    assert turn_explain.tokens_in == 700
    assert turn_explain.tokens_out == 240


async def test_spend_ledger_exceptions_never_raise_http_500_inv08() -> None:
    """(a) INV-08 — SpendLedger failures on record_spend / check_spend_cap never return HTTP 500."""

    class _ExplodingRecordSpendLedger:
        async def check_spend_cap(self, *, cap_usd: Decimal) -> SpendCheckResult:
            return SpendCheckResult(spend_cap_active=False, cap_usd=cap_usd)

        async def record_spend(self, amount_usd: Decimal) -> Decimal:
            raise RuntimeError("unexpected redis driver crash")

        async def aclose(self) -> None:
            return None

    class _TwoCreditLiveProvider:
        async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
            seeded = await SeedCatalogProvider().search_offers(intent)
            return CatalogSearchResult(
                offers=seeded.offers,
                source_mode=CatalogSourceMode.LIVE,
                cache_hit=False,
                billable_credits=2,
            )

    app_rec = create_app(
        _make_settings(),
        catalog_provider=_TwoCreditLiveProvider(),
        session_repository=InMemorySessionStore(),
        llm_client=FakeLLMClient(),
        spend_ledger=_ExplodingRecordSpendLedger(),
    )
    async with (
        app_rec.router.lifespan_context(app_rec),
        httpx.AsyncClient(transport=ASGITransport(app=app_rec), base_url="http://test") as client,
    ):
        chat_res = await client.post(
            "/api/v1/chat",
            json={"message": "Find Anker earbuds", "country": "EG", "language": "en"},
        )
        assert chat_res.status_code == 200

        search_res = await client.post(
            "/api/v1/search",
            json={"query": "Anker earbuds", "country": "EG", "language": "en"},
        )
        assert search_res.status_code == 200

    class _ExplodingCheckSpendLedger:
        async def check_spend_cap(self, *, cap_usd: Decimal) -> SpendCheckResult:
            raise RuntimeError("check_spend_cap boom")

        async def record_spend(self, amount_usd: Decimal) -> Decimal:
            return Decimal("0")

        async def aclose(self) -> None:
            return None

    app_chk = create_app(
        _make_settings(),
        catalog_provider=_TwoCreditLiveProvider(),
        session_repository=InMemorySessionStore(),
        llm_client=FakeLLMClient(),
        spend_ledger=_ExplodingCheckSpendLedger(),
    )
    async with (
        app_chk.router.lifespan_context(app_chk),
        httpx.AsyncClient(transport=ASGITransport(app=app_chk), base_url="http://test") as client,
    ):
        # Fails closed into spend_cap degraded mode without HTTP 500.
        chat_res = await client.post(
            "/api/v1/chat",
            json={"message": "Find Anker earbuds", "country": "EG", "language": "en"},
        )
        assert chat_res.status_code == 200
        assert chat_res.headers["X-Degraded-Mode"] == "spend_cap"
        assert ChatResponse.model_validate(chat_res.json()).status == TurnStatus.DEGRADED

        search_res = await client.post(
            "/api/v1/search",
            json={"query": "Anker earbuds", "country": "EG", "language": "en"},
        )
        assert search_res.status_code == 503
        assert ErrorResponse.model_validate(search_res.json()).error_code == "spend_cap_cache_miss"


async def test_chat_and_search_bill_exact_catalog_credits_and_singleflight_coalescing() -> None:
    """(b) Exact billable_credits: credits=2, CatalogProviderError(2), Seed(0), coalesced(0)."""
    # 1. Serper HTTP 200 with credits=2 -> $0.0020 on BOTH /chat and /search.
    serper_ok_http = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(200, json=_sample_serper_success_json(credits=2))
        )
    )
    # 2. Serper HTTP 500 x2 (max_retries=1) -> CatalogProviderError(billable_credits=2) -> $0.0020.
    serper_err_http = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _req: httpx.Response(500, text="upstream down"))
    )
    try:
        serper_2cr = SerperShoppingProvider(
            api_key=SecretStr("serper-test-key-2cr"),
            max_retries=0,
            http_client=serper_ok_http,
        )
        ledger_2cr = InMemorySpendLedger()
        app_2cr = create_app(
            _make_settings(),
            catalog_provider=serper_2cr,
            session_repository=InMemorySessionStore(),
            llm_client=FakeLLMClient(),
            spend_ledger=ledger_2cr,
        )
        async with (
            app_2cr.router.lifespan_context(app_2cr),
            httpx.AsyncClient(
                transport=ASGITransport(app=app_2cr), base_url="http://test"
            ) as client,
        ):
            r_chat = await client.post(
                "/api/v1/chat",
                json={"message": "Find Anker earbuds", "country": "EG", "language": "en"},
            )
            assert r_chat.status_code == 200
            after_chat = await ledger_2cr.check_spend_cap(cap_usd=Decimal("5.00"))
            assert after_chat.current_spend_usd == Decimal("0.0020")

            r_search = await client.post(
                "/api/v1/search",
                json={"query": "Anker earbuds", "country": "EG", "language": "en"},
            )
            assert r_search.status_code == 200
            after_search = await ledger_2cr.check_spend_cap(cap_usd=Decimal("5.00"))
            assert after_search.current_spend_usd == Decimal("0.0040")

        # 2. CatalogProviderError(billable_credits=2) billed on /chat (200) and /search (503).
        serper_fail_2cr = SerperShoppingProvider(
            api_key=SecretStr("serper-test-key-fail2"),
            max_retries=1,
            http_client=serper_err_http,
        )
        ledger_err = InMemorySpendLedger()
        app_err = create_app(
            _make_settings(),
            catalog_provider=serper_fail_2cr,
            session_repository=InMemorySessionStore(),
            llm_client=FakeLLMClient(),
            spend_ledger=ledger_err,
        )
        async with (
            app_err.router.lifespan_context(app_err),
            httpx.AsyncClient(
                transport=ASGITransport(app=app_err), base_url="http://test"
            ) as client,
        ):
            r_chat_err = await client.post(
                "/api/v1/chat",
                json={"message": "Find Anker earbuds", "country": "EG", "language": "en"},
            )
            assert r_chat_err.status_code == 200
            assert ChatResponse.model_validate(r_chat_err.json()).status == TurnStatus.DEGRADED
            err_after_chat = await ledger_err.check_spend_cap(cap_usd=Decimal("5.00"))
            assert err_after_chat.current_spend_usd == Decimal("0.0020")

            r_search_err = await client.post(
                "/api/v1/search",
                json={"query": "Anker earbuds", "country": "EG", "language": "en"},
            )
            assert r_search_err.status_code == 503
            assert (
                ErrorResponse.model_validate(r_search_err.json()).error_code
                == "catalog_unavailable"
            )
            err_after_search = await ledger_err.check_spend_cap(cap_usd=Decimal("5.00"))
            assert err_after_search.current_spend_usd == Decimal("0.0040")

        # 2b. Zero-credit CatalogProviderError (e.g. HTTP 401 / breaker open) bills $0.
        class _ZeroCreditErrorCatalog:
            async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
                raise CatalogProviderError(
                    provider="serper",
                    retriable=False,
                    reason="HTTP 401 unauthorized",
                    billable_credits=0,
                )

        ledger_zero_err = InMemorySpendLedger()
        app_zero_err = create_app(
            _make_settings(),
            catalog_provider=_ZeroCreditErrorCatalog(),
            session_repository=InMemorySessionStore(),
            llm_client=FakeLLMClient(),
            spend_ledger=ledger_zero_err,
        )
        async with (
            app_zero_err.router.lifespan_context(app_zero_err),
            httpx.AsyncClient(
                transport=ASGITransport(app=app_zero_err), base_url="http://test"
            ) as client,
        ):
            r_401_search = await client.post(
                "/api/v1/search",
                json={"query": "Anker earbuds", "country": "EG", "language": "en"},
            )
            assert r_401_search.status_code == 503
            zero_check = await ledger_zero_err.check_spend_cap(cap_usd=Decimal("5.00"))
            assert zero_check.current_spend_usd == Decimal("0")

        # 3. SeedCatalogProvider bills 0 credits on both /chat and /search.
        ledger_seed = InMemorySpendLedger()
        app_seed = create_app(
            _make_settings(),
            catalog_provider=SeedCatalogProvider(),
            session_repository=InMemorySessionStore(),
            llm_client=FakeLLMClient(),
            spend_ledger=ledger_seed,
        )
        async with (
            app_seed.router.lifespan_context(app_seed),
            httpx.AsyncClient(
                transport=ASGITransport(app=app_seed), base_url="http://test"
            ) as client,
        ):
            assert (
                await client.post(
                    "/api/v1/chat",
                    json={"message": "Find Anker earbuds", "country": "EG", "language": "en"},
                )
            ).status_code == 200
            assert (
                await client.post(
                    "/api/v1/search",
                    json={"query": "Anker earbuds", "country": "EG", "language": "en"},
                )
            ).status_code == 200
            seed_spend = await ledger_seed.check_spend_cap(cap_usd=Decimal("5.00"))
            assert seed_spend.current_spend_usd == Decimal("0")

        # 4. Coalesced single-flight follower bills 0 credits (total spend billed strictly once).
        leader_started = asyncio.Event()
        follower_missed_cache = asyncio.Event()
        release_leader = asyncio.Event()
        upstream_calls = 0

        class _SignalingCache(InMemoryTTLCache):
            def __init__(self) -> None:
                super().__init__(max_entries=32)
                self.gets = 0

            async def get(self, key: str) -> str | None:
                self.gets += 1
                val = await super().get(key)
                if self.gets >= 2 and val is None:
                    follower_missed_cache.set()
                return val

        class _GatedTwoCreditProvider:
            async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
                nonlocal upstream_calls
                upstream_calls += 1
                leader_started.set()
                await release_leader.wait()
                seeded = await SeedCatalogProvider().search_offers(intent)
                return CatalogSearchResult(
                    offers=seeded.offers,
                    source_mode=CatalogSourceMode.LIVE,
                    cache_hit=False,
                    billable_credits=2,
                )

        cached_sf = CachedCatalogProvider(
            provider=_GatedTwoCreditProvider(),
            cache=_SignalingCache(),
            ttl_seconds=600,
        )
        ledger_sf = InMemorySpendLedger()
        app_sf = create_app(
            _make_settings(),
            catalog_provider=cached_sf,
            session_repository=InMemorySessionStore(),
            llm_client=FakeLLMClient(),
            spend_ledger=ledger_sf,
        )
        async with (
            app_sf.router.lifespan_context(app_sf),
            httpx.AsyncClient(
                transport=ASGITransport(app=app_sf), base_url="http://test"
            ) as client,
        ):

            async def _do_search(req_id: str) -> httpx.Response:
                return await client.post(
                    "/api/v1/search",
                    json={"query": "Anker earbuds", "country": "EG", "language": "en"},
                    headers={"X-Request-ID": req_id},
                )

            task_leader = asyncio.create_task(_do_search("req-sf-leader"))
            await leader_started.wait()
            task_follower = asyncio.create_task(_do_search("req-sf-follower"))
            await follower_missed_cache.wait()
            await asyncio.sleep(0)
            release_leader.set()
            res_leader, res_follower = await asyncio.gather(task_leader, task_follower)

        assert res_leader.status_code == 200
        assert res_follower.status_code == 200
        assert upstream_calls == 1
        bodies = [
            SearchResponse.model_validate(res_leader.json()),
            SearchResponse.model_validate(res_follower.json()),
        ]
        assert sorted(b.cache_hit for b in bodies) == [False, True]
        sf_spend = await ledger_sf.check_spend_cap(cap_usd=Decimal("5.00"))
        assert sf_spend.current_spend_usd == Decimal("0.0020")

        # 4b. Coalesced single-flight follower through ShoppingAssistantWorkflow (graph.py).
        wf_leader_started = asyncio.Event()
        wf_follower_missed = asyncio.Event()
        wf_release = asyncio.Event()
        wf_upstream_calls = 0

        class _WfSignalingCache(InMemoryTTLCache):
            def __init__(self) -> None:
                super().__init__(max_entries=32)
                self.gets = 0

            async def get(self, key: str) -> str | None:
                self.gets += 1
                val = await super().get(key)
                if self.gets >= 2 and val is None:
                    wf_follower_missed.set()
                return val

        class _WfGatedTwoCreditProvider:
            async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
                nonlocal wf_upstream_calls
                wf_upstream_calls += 1
                wf_leader_started.set()
                await wf_release.wait()
                seeded = await SeedCatalogProvider().search_offers(intent)
                return CatalogSearchResult(
                    offers=seeded.offers,
                    source_mode=CatalogSourceMode.LIVE,
                    cache_hit=False,
                    billable_credits=2,
                )

        wf_cached = CachedCatalogProvider(
            provider=_WfGatedTwoCreditProvider(),
            cache=_WfSignalingCache(),
            ttl_seconds=600,
        )
        wf_sf = ShoppingAssistantWorkflow(
            settings=_make_settings(),
            catalog_provider=wf_cached,
            session_repository=InMemorySessionStore(),
            llm_client=FakeLLMClient(),
        )
        t1 = asyncio.create_task(
            wf_sf.run_turn(
                message="Find Anker earbuds",
                session_id="sf-sess-1",
                default_country=CountryCode.EG,
                language_hint="en",
            )
        )
        await wf_leader_started.wait()
        t2 = asyncio.create_task(
            wf_sf.run_turn(
                message="Find Anker earbuds",
                session_id="sf-sess-2",
                default_country=CountryCode.EG,
                language_hint="en",
            )
        )
        await wf_follower_missed.wait()
        await asyncio.sleep(0)
        wf_release.set()
        turn_1, turn_2 = await asyncio.gather(t1, t2)
        assert wf_upstream_calls == 1
        assert turn_1.cost is not None and turn_2.cost is not None
        wf_catalog_costs = sorted(
            [turn_1.cost.catalog_search_cost_usd, turn_2.cost.catalog_search_cost_usd]
        )
        assert wf_catalog_costs == [Decimal("0"), Decimal("0.0020")]
    finally:
        await serper_ok_http.aclose()
        await serper_err_http.aclose()


async def test_cors_preflight_allows_delete_on_session_endpoint() -> None:
    """(d) CORS preflight OPTIONS /api/v1/session allows DELETE and X-Session-Token."""
    settings = _make_settings(cors_allowed_origins=["https://shop.example.com"])
    app = create_app(
        settings,
        catalog_provider=SeedCatalogProvider(),
        session_repository=InMemorySessionStore(),
        llm_client=FakeLLMClient(),
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        preflight = await client.options(
            "/api/v1/session",
            headers={
                "Origin": "https://shop.example.com",
                "Access-Control-Request-Method": "DELETE",
                "Access-Control-Request-Headers": "X-Session-Token",
            },
        )
        assert preflight.status_code == 200
        assert preflight.headers.get("access-control-allow-origin") == "https://shop.example.com"
        allowed_methods = {
            m.strip().upper()
            for m in (preflight.headers.get("access-control-allow-methods") or "").split(",")
            if m.strip()
        }
        assert "DELETE" in allowed_methods
        allowed_headers = (preflight.headers.get("access-control-allow-headers") or "").lower()
        assert "x-session-token" in allowed_headers


async def test_lifespan_runs_best_effort_startup_session_purge_non_fatally(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """(e) main._lifespan runs startup purge_expired_sessions() and never crashes on error."""
    # 1. Healthy SQLite repo: expired row is purged on lifespan startup; active row survives.
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'lifespan_purge.db').as_posix()}"
    settings = _make_settings(database_url=db_url)
    repo = create_session_repository(settings)
    await repo.initialize()
    assert repo._primary is not None
    now_holder = [1_700_000_000.0]
    repo._primary._clock = lambda: now_holder[0]
    repo._primary._cleanup_interval_seconds = 99999.0
    await repo.save_session(SessionState(session_id="expired-boot-1"), ttl_seconds=60)
    await repo.save_session(SessionState(session_id="active-boot-1"), ttl_seconds=3600)
    now_holder[0] += 120.0

    app_ok = create_app(
        settings,
        catalog_provider=SeedCatalogProvider(),
        llm_client=FakeLLMClient(),
        session_repository=repo,
    )
    async with app_ok.router.lifespan_context(app_ok):
        assert await repo.get_session("expired-boot-1") is None
        assert await repo.get_session("active-boot-1") is not None
    await repo.close()

    # 2. Failing purge_expired_sessions() during startup logs warning and never crashes (INV-08).
    class _FailingPurgeSessionRepo(InMemorySessionStore):
        async def purge_expired_sessions(self) -> int:
            raise SessionStoreError("startup purge simulated db outage")

    caplog.set_level("WARNING")
    app_err = create_app(
        _make_settings(),
        catalog_provider=SeedCatalogProvider(),
        llm_client=FakeLLMClient(),
        session_repository=_FailingPurgeSessionRepo(),
    )
    async with (
        app_err.router.lifespan_context(app_err),
        httpx.AsyncClient(transport=ASGITransport(app=app_err), base_url="http://test") as client,
    ):
        health = await client.get("/health")
        assert health.status_code == 200
    assert "Best-effort startup session purge failed cleanly" in caplog.text
