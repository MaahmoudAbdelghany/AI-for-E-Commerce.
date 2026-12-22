"""End-to-end offline integration tests for Feature 5.2 scope, Tier-0, deadline & breakers."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Any

import httpx
from httpx import ASGITransport
from pydantic import SecretStr

from commerce_ai.adapters.cache.memory import InMemoryTTLCache
from commerce_ai.adapters.catalog.cached_provider import CachedCatalogProvider
from commerce_ai.adapters.catalog.seed_provider import SeedCatalogProvider
from commerce_ai.adapters.catalog.serper_provider import SerperShoppingProvider
from commerce_ai.adapters.llm.fake import FakeLLMClient
from commerce_ai.agent.templates import render_off_topic_message, render_store_support_message
from commerce_ai.api.schemas import ChatResponse
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.models import (
    CatalogSearchResult,
    CatalogSourceMode,
    CountryCode,
    CurrencyCode,
    SearchIntent,
    TurnAction,
    TurnStatus,
)
from commerce_ai.domain.ports import CatalogProvider
from commerce_ai.domain.resilience import (
    CircuitBreakerRegistry,
    DeadlineBudget,
    bind_deadline_budget,
    reset_deadline_budget,
)
from commerce_ai.main import create_app

_IN_MEMORY_SQLITE_URL = "sqlite+aiosqlite:///:memory:"


async def test_fastapi_scope_template_default_and_spend_cap_smoke() -> None:
    """T7.1 & T7.2 — ASGI /api/v1/chat scope routing, default template mode, and spend_cap."""
    fake_llm = FakeLLMClient(
        responses=[
            '{"action": "search", "query": "Anker earbuds", "country": "EG", "language": "en"}',
            "Should not be consumed in default template mode",
        ]
    )
    default_settings = AppSettings(
        _env_file=None,
        database_url=_IN_MEMORY_SQLITE_URL,
        catalog_mode="seed",
        llm_mode="fake",
        rate_limit_rpm=0,
    )
    assert default_settings.explain_mode == "template"

    app = create_app(default_settings, llm_client=fake_llm)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        # T7.1a: out_of_scope essay -> 200 OFF_TOPIC, 0 LLM calls, empty top_offers
        oos_res = await client.post(
            "/api/v1/chat",
            json={"message": "اكتبلي مقال عن الفضاء", "country": "EG"},
        )
        assert oos_res.status_code == 200
        oos_body = ChatResponse.model_validate(oos_res.json())
        assert oos_body.status == TurnStatus.OFF_TOPIC
        assert oos_body.action == TurnAction.OFF_TOPIC
        assert oos_body.top_offers == []
        assert oos_body.telemetry.llm_calls == 0
        assert oos_body.reply == render_off_topic_message(language="ar")

        # T7.1b: store_support refund -> 200 OFF_TOPIC, store support template, 0 LLM calls
        sup_res = await client.post(
            "/api/v1/chat",
            json={"message": "عايز أرجع طلب أمازون", "country": "EG"},
        )
        assert sup_res.status_code == 200
        sup_body = ChatResponse.model_validate(sup_res.json())
        assert sup_body.status == TurnStatus.OFF_TOPIC
        assert sup_body.action == TurnAction.OFF_TOPIC
        assert sup_body.top_offers == []
        assert sup_body.telemetry.llm_calls == 0
        assert sup_body.reply == render_store_support_message(language="ar")

        # T7.1c: valid search under default AppSettings uses template summary (1 LLM call total)
        search_res = await client.post(
            "/api/v1/chat",
            json={"message": "Anker earbuds", "country": "EG", "language": "en"},
        )
        assert search_res.status_code == 200
        search_body = ChatResponse.model_validate(search_res.json())
        assert search_body.status == TurnStatus.OK
        assert search_body.telemetry.llm_calls == 1
        assert search_body.telemetry.used_template_summary is True
        assert fake_llm.call_count == 1
        token = search_res.headers["X-Session-Token"]

        # T7.2: Trigger spend_cap_mode via spend_ledger exceeding cap
        await app.state.spend_ledger.record_spend(Decimal("10.00"))
        cap_tier0 = await client.post(
            "/api/v1/chat",
            json={"message": "أرخص", "country": "EG"},
            headers={"X-Session-Token": token},
        )
        assert cap_tier0.status_code == 200
        assert cap_tier0.headers["X-Degraded-Mode"] == "spend_cap"
        cap_body = ChatResponse.model_validate(cap_tier0.json())
        assert cap_body.telemetry.llm_calls == 0
        assert cap_body.telemetry.used_template_summary is True
        assert cap_body.telemetry.degraded_reason is not None
        assert "spend_cap_exceeded" in cap_body.telemetry.degraded_reason
        assert fake_llm.call_count == 1


async def test_e2e_per_container_circuit_breakers_and_deadline_budget() -> None:
    """T2.4 & T3.3 — Per-container Gemini/Groq/Serper breakers trip, skip HTTP, and bound 3.0s."""
    gemini_attempts = 0
    groq_attempts = 0
    serper_attempts = 0

    def _mock_transport_handler(request: httpx.Request) -> httpx.Response:
        nonlocal gemini_attempts, groq_attempts, serper_attempts
        url = str(request.url)
        if "generativelanguage.googleapis.com" in url:
            gemini_attempts += 1
            return httpx.Response(503, json={"error": "gemini down"})
        if "api.groq.com" in url:
            groq_attempts += 1
            return httpx.Response(503, json={"error": "groq down"})
        if "google.serper.dev" in url:
            serper_attempts += 1
            return httpx.Response(503, json={"message": "serper down"})
        raise AssertionError(f"Unexpected URL: {url}")

    shared_http = httpx.AsyncClient(transport=httpx.MockTransport(_mock_transport_handler))
    settings = AppSettings(
        _env_file=None,
        database_url=_IN_MEMORY_SQLITE_URL,
        catalog_mode="serper",
        serper_api_key=SecretStr("serper-k"),
        llm_mode="live",
        gemini_api_key=SecretStr("gem-k"),
        groq_api_key=SecretStr("groq-k"),
        rate_limit_rpm=0,
        request_deadline_seconds=3.0,
        circuit_breaker_consecutive_failures=5,
        circuit_breaker_min_samples=5,
    )
    breakers = CircuitBreakerRegistry.from_settings(settings)

    from commerce_ai.adapters.catalog.factory import create_catalog_provider
    from commerce_ai.adapters.llm.factory import create_llm_client

    llm_client = create_llm_client(settings, http_client=shared_http, circuit_breakers=breakers)
    catalog_provider = create_catalog_provider(
        settings,
        cache=InMemoryTTLCache(),
        http_client=shared_http,
        circuit_breakers=breakers,
    )
    app = create_app(
        settings,
        catalog_provider=catalog_provider,
        llm_client=llm_client,
        circuit_breakers=breakers,
    )

    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            # 5 failing requests trip gemini (5x1), groq (5x1), and serper (5x2 attempts)
            for idx in range(5):
                res = await client.post(
                    "/api/v1/chat",
                    json={"message": f"Anker earbuds {idx}", "country": "EG", "language": "en"},
                )
                assert res.status_code == 200
                body = ChatResponse.model_validate(res.json())
                assert body.status == TurnStatus.DEGRADED
                assert body.top_offers == []
                assert body.telemetry.used_rule_intent_fallback is True
                assert body.telemetry.used_template_summary is True

            assert breakers.snapshot() == {
                "gemini": "open",
                "groq": "open",
                "serper": "open",
            }
            gem_before = gemini_attempts
            groq_before = groq_attempts
            serper_before = serper_attempts

            # 6th request executes 0 upstream HTTP calls across all 3 open breakers
            fast_fail = await client.post(
                "/api/v1/chat",
                json={"message": "Anker earbuds 99", "country": "EG", "language": "en"},
            )
            assert fast_fail.status_code == 200
            fast_body = ChatResponse.model_validate(fast_fail.json())
            assert fast_body.status == TurnStatus.DEGRADED
            assert gemini_attempts == gem_before
            assert groq_attempts == groq_before
            assert serper_attempts == serper_before
    finally:
        await shared_http.aclose()


async def test_single_flight_waiter_budget_timeout_preserves_peer_fetch() -> None:
    """Shielded single-flight caller expiring on DeadlineBudget does not abort peer caller."""

    class _SlowSeedCatalog(CatalogProvider):
        def __init__(self) -> None:
            self._inner = SeedCatalogProvider()
            self.calls = 0
            self.started = asyncio.Event()
            self.release = asyncio.Event()

        async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
            self.calls += 1
            self.started.set()
            await self.release.wait()
            return await self._inner.search_offers(intent)

    upstream = _SlowSeedCatalog()
    cached = CachedCatalogProvider(upstream, InMemoryTTLCache(), ttl_seconds=60)
    intent = SearchIntent(query="Anker earbuds", country=CountryCode.EG, language="en")

    async def _peer_caller() -> CatalogSearchResult:
        token = bind_deadline_budget(DeadlineBudget(5.0))
        try:
            return await cached.search_offers(intent)
        finally:
            reset_deadline_budget(token)

    async def _short_waiter() -> Any:
        token = bind_deadline_budget(DeadlineBudget(0.05))
        try:
            return await cached.search_offers(intent)
        except Exception as exc:
            return exc
        finally:
            reset_deadline_budget(token)

    peer_task = asyncio.create_task(_peer_caller())
    await upstream.started.wait()
    waiter_res = await _short_waiter()
    assert "exceeded request deadline budget" in str(waiter_res)

    upstream.release.set()
    peer_res = await peer_task
    assert upstream.calls == 1
    assert len(peer_res.offers) > 0
    assert peer_res.billable_credits == 0
    assert all(o.currency == CurrencyCode.EGP for o in peer_res.offers)
    assert isinstance(SerperShoppingProvider(api_key=SecretStr("k")), CatalogProvider)

    # Also verify LIVE single-flight leader timeout transfers billing to surviving peer (1x total).
    live_started = asyncio.Event()
    live_release = asyncio.Event()

    class _SlowLiveCatalog(CatalogProvider):
        def __init__(self) -> None:
            self._inner = SeedCatalogProvider()

        async def search_offers(self, search_intent: SearchIntent) -> CatalogSearchResult:
            live_started.set()
            await live_release.wait()
            raw = await self._inner.search_offers(search_intent)
            return CatalogSearchResult(
                offers=raw.offers,
                source_mode=CatalogSourceMode.LIVE,
                cache_hit=False,
                billable_credits=2,
            )

    cached_live = CachedCatalogProvider(_SlowLiveCatalog(), InMemoryTTLCache(), ttl_seconds=60)

    async def _short_leader() -> Any:
        token = bind_deadline_budget(DeadlineBudget(0.05))
        try:
            return await cached_live.search_offers(intent)
        except Exception as exc:
            return exc
        finally:
            reset_deadline_budget(token)

    async def _long_follower() -> CatalogSearchResult:
        token = bind_deadline_budget(DeadlineBudget(5.0))
        try:
            return await cached_live.search_offers(intent)
        finally:
            reset_deadline_budget(token)

    leader_task = asyncio.create_task(_short_leader())
    await live_started.wait()
    follower_task = asyncio.create_task(_long_follower())
    leader_exc = await leader_task
    assert "exceeded request deadline budget" in str(leader_exc)
    assert getattr(leader_exc, "billable_credits", None) == 0

    live_release.set()
    follower_res = await follower_task
    assert follower_res.cache_hit is False
    assert follower_res.billable_credits == 2
