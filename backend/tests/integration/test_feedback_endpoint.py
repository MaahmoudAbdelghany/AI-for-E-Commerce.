"""Offline integration tests for POST /api/v1/feedback and standardized log events."""

from __future__ import annotations

import io
import json
import logging
from decimal import Decimal
from typing import Any

import httpx
import pytest
from httpx import ASGITransport
from pydantic import SecretStr

from commerce_ai.adapters.cache.memory import InMemoryTTLCache
from commerce_ai.adapters.catalog.seed_provider import SeedCatalogProvider
from commerce_ai.adapters.llm.fake import FakeLLMClient
from commerce_ai.adapters.observability import LangfuseTracer, configure_logging
from commerce_ai.api.feedback import build_feedback_binding_key, hash_session_id
from commerce_ai.api.schemas import ChatResponse, ErrorResponse, FeedbackResponse
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.errors import CacheStoreError
from commerce_ai.domain.models import (
    CatalogSearchResult,
    CatalogSourceMode,
    FeedbackRecord,
    QuotaCheckResult,
    SearchIntent,
    SearchTraceRecord,
    SpendCheckResult,
    TurnTraceRecord,
)
from commerce_ai.main import create_app


class _ManualClock:
    def __init__(self, initial: float = 1000.0) -> None:
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class _SpyTracer:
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


class _SpyCatalogProvider:
    def __init__(self) -> None:
        self._inner = SeedCatalogProvider()
        self.calls = 0

    async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
        self.calls += 1
        return await self._inner.search_offers(intent)


class _SpyQuotaStore:
    def __init__(self, *, allowed: bool = True) -> None:
        self.allowed = allowed
        self.calls = 0

    async def check_and_increment(
        self,
        scope: str,
        identifier: str,
        *,
        limit: int,
    ) -> QuotaCheckResult:
        self.calls += 1
        return QuotaCheckResult(
            allowed=self.allowed,
            current_count=1 if self.allowed else limit + 1,
            limit=limit,
            retry_after_seconds=0 if self.allowed else 3600,
        )

    async def aclose(self) -> None:
        return None


class _SpySpendLedger:
    def __init__(self, *, spend_cap_active: bool = False) -> None:
        self.spend_cap_active = spend_cap_active
        self.check_calls = 0
        self.record_calls = 0
        self.total_usd = Decimal("0")

    async def check_spend_cap(self, *, cap_usd: Decimal) -> SpendCheckResult:
        self.check_calls += 1
        return SpendCheckResult(
            spend_cap_active=self.spend_cap_active,
            cap_exceeded=self.spend_cap_active,
            reason="spend_cap_exceeded" if self.spend_cap_active else None,
            current_spend_usd=self.total_usd,
            cap_usd=cap_usd,
        )

    async def record_spend(self, amount_usd: Decimal) -> Decimal:
        self.record_calls += 1
        self.total_usd += amount_usd
        return self.total_usd

    async def aclose(self) -> None:
        return None


class _BrokenWriteCacheStore(InMemoryTTLCache):
    async def set(self, key: str, value: str, ttl_seconds: int) -> None:
        raise CacheStoreError("redis://:secretpw@redis:6379/0 write outage")


class _BrokenReadCacheStore(InMemoryTTLCache):
    async def get(self, key: str) -> str | None:
        raise CacheStoreError("redis://:secretpw@redis:6379/0 read outage")


_IN_MEMORY_SQLITE_URL = "sqlite+aiosqlite:///:memory:"


def _make_settings(**overrides: Any) -> AppSettings:
    defaults: dict[str, Any] = {
        "_env_file": None,
        "database_url": _IN_MEMORY_SQLITE_URL,
        "catalog_mode": "seed",
        "llm_mode": "fake",
        "explain_mode": "template",
        "observability_mode": "noop",
        "log_json": True,
        "rate_limit_rpm": 60,
        "session_signing_secret": SecretStr("f62-integration-secret-at-least-32-bytes!"),
    }
    defaults.update(overrides)
    return AppSettings(**defaults)


def _cleanup_managed_loggers() -> None:
    logging.getLogger().handlers = [
        h
        for h in logging.getLogger().handlers
        if getattr(h, "_commerce_ai_managed", False) is not True
    ]


async def test_feedback_chat_stream_roundtrip_latest_wins_and_langfuse() -> None:
    """T2.1, T2.2, T7.3 — /chat and /chat/stream bind request_id; latest rating wins."""
    ingested: list[dict[str, Any]] = []

    def _lf_handler(request: httpx.Request) -> httpx.Response:
        ingested.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(207, json={"successes": [{"id": "1"}], "errors": []})

    lf_http = httpx.AsyncClient(transport=httpx.MockTransport(_lf_handler))
    settings = _make_settings(
        langfuse_public_key=SecretStr("pk-lf-fb-e2e"),
        langfuse_secret_key=SecretStr("sk-lf-fb-e2e"),
    )
    tracer = LangfuseTracer(
        public_key=SecretStr("pk-lf-fb-e2e"),
        secret_key=SecretStr("sk-lf-fb-e2e"),
        host="https://langfuse.test",
        http_client=lf_http,
        settings=settings,
    )
    spy_llm = FakeLLMClient()
    app = create_app(settings, llm_client=spy_llm, telemetry_tracer=tracer)
    log_stream = io.StringIO()
    configure_logging(settings, stream=log_stream)

    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            # 1. REST /api/v1/chat turn
            chat_res = await client.post(
                "/api/v1/chat",
                json={"message": "سماعة أنكر في مصر", "country": "EG", "language": "ar"},
                headers={"X-Request-ID": "req-fb-rest-1"},
            )
            assert chat_res.status_code == 200
            token = chat_res.headers["X-Session-Token"]
            chat_body = ChatResponse.model_validate(chat_res.json())
            assert chat_body.request_id == "req-fb-rest-1"

            # 2. SSE /api/v1/chat/stream turn on same session
            async with client.stream(
                "POST",
                "/api/v1/chat/stream",
                json={"message": "أرخص", "country": "EG", "language": "ar"},
                headers={"X-Request-ID": "req-fb-stream-2", "X-Session-Token": token},
            ) as stream_res:
                assert stream_res.status_code == 200
                raw_sse = (await stream_res.aread()).decode("utf-8")
            assert "req-fb-stream-2" in raw_sse

            llm_calls_before_feedback = spy_llm.call_count

            # 3. Feedback on REST request_id -> 200 without X-Session-Token in response
            fb1 = await client.post(
                "/api/v1/feedback",
                json={"request_id": "req-fb-rest-1", "rating": "up", "country": "EG"},
                headers={"X-Session-Token": token, "X-Request-ID": "req-fb-call-1"},
            )
            assert fb1.status_code == 200
            assert "X-Session-Token" not in fb1.headers
            fb1_body = FeedbackResponse.model_validate(fb1.json())
            assert fb1_body.request_id == "req-fb-rest-1"
            assert fb1_body.rating == "up"
            assert fb1_body.status == "recorded"

            # 4. Repeat feedback on same request_id updates to down (latest wins, same score id)
            fb2 = await client.post(
                "/api/v1/feedback",
                json={"request_id": "req-fb-rest-1", "rating": "down", "country": "EG"},
                headers={"X-Session-Token": token},
            )
            assert fb2.status_code == 200
            assert FeedbackResponse.model_validate(fb2.json()).rating == "down"

            # 5. Feedback on streamed request_id also succeeds (0 LLM calls)
            fb3 = await client.post(
                "/api/v1/feedback",
                json={"request_id": "req-fb-stream-2", "rating": "up", "country": "EG"},
                headers={"X-Session-Token": token},
            )
            assert fb3.status_code == 200
            assert spy_llm.call_count == llm_calls_before_feedback

        score_events = [
            evt["body"]
            for batch_req in ingested
            for evt in batch_req["batch"]
            if evt["type"] == "score-create"
        ]
        assert len(score_events) == 3
        assert score_events[0]["traceId"] == "req-fb-rest-1"
        assert score_events[0]["value"] == 1
        assert score_events[1]["traceId"] == "req-fb-rest-1"
        assert score_events[1]["value"] == 0
        assert score_events[0]["id"] == score_events[1]["id"]
        assert score_events[2]["traceId"] == "req-fb-stream-2"

        logs = [
            json.loads(line) for line in log_stream.getvalue().strip().splitlines() if line.strip()
        ]
        fb_logs = [entry for entry in logs if entry.get("event") == "feedback_recorded"]
        assert len(fb_logs) == 3
        assert [entry["rating"] for entry in fb_logs] == ["up", "down", "up"]
    finally:
        await lf_http.aclose()
        _cleanup_managed_loggers()


async def test_feedback_first_writer_wins_and_404_byte_identical() -> None:
    """T2.3, T2.4, T3.6 — First-writer-wins & identical 404 for unknown/expired/foreign."""
    clock = _ManualClock(5000.0)
    settings = _make_settings(feedback_binding_ttl_seconds=60)
    tracer = _SpyTracer()
    app = create_app(settings, telemetry_tracer=tracer)
    manual_cache = InMemoryTTLCache(clock=clock)

    log_stream = io.StringIO()
    configure_logging(settings, stream=log_stream)

    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            # Override cache/feedback store after lifespan startup so manual clock controls TTL.
            app.state.cache_store = manual_cache
            app.state.feedback_store = manual_cache
            # Session A creates turn with X-Request-ID="shared-req-id"
            res_a = await client.post(
                "/api/v1/chat",
                json={"message": "مرحبا"},
                headers={"X-Request-ID": "shared-req-id"},
            )
            assert res_a.status_code == 200
            tok_a = res_a.headers["X-Session-Token"]

            # Session B tries to hijack "shared-req-id" -> rejected by first-writer-wins
            res_b = await client.post(
                "/api/v1/chat",
                json={"message": "مرحبا"},
                headers={"X-Request-ID": "shared-req-id"},
            )
            assert res_b.status_code == 200
            tok_b = res_b.headers["X-Session-Token"]
            assert tok_a != tok_b

            # Session B fails on "shared-req-id" -> 404 (foreign)
            foreign_404 = await client.post(
                "/api/v1/feedback",
                json={"request_id": "shared-req-id", "rating": "up", "language": "ar"},
                headers={"X-Session-Token": tok_b, "X-Request-ID": "probe-404-id"},
            )
            # Unknown id -> 404
            unknown_404 = await client.post(
                "/api/v1/feedback",
                json={"request_id": "does-not-exist", "rating": "up", "language": "ar"},
                headers={"X-Session-Token": tok_b, "X-Request-ID": "probe-404-id"},
            )
            # Failed 401/422 chat turn never writes a binding
            failed_chat = await client.post(
                "/api/v1/chat",
                json={"message": "hello"},
                headers={"X-Request-ID": "req-401-never-bound", "X-Session-Token": "v1.bad.sig"},
            )
            assert failed_chat.status_code == 401
            unbound_404 = await client.post(
                "/api/v1/feedback",
                json={"request_id": "req-401-never-bound", "rating": "up", "language": "ar"},
                headers={"X-Session-Token": tok_b, "X-Request-ID": "probe-404-id"},
            )

            # Session A still owns "shared-req-id"
            owner_ok = await client.post(
                "/api/v1/feedback",
                json={"request_id": "shared-req-id", "rating": "up"},
                headers={"X-Session-Token": tok_a},
            )
            assert owner_ok.status_code == 200

            # Advance clock past 60s TTL -> binding expires -> 404 byte-identical
            clock.advance(61.0)
            expired_404 = await client.post(
                "/api/v1/feedback",
                json={"request_id": "shared-req-id", "rating": "up", "language": "ar"},
                headers={"X-Session-Token": tok_a, "X-Request-ID": "probe-404-id"},
            )

        assert foreign_404.status_code == 404
        assert unknown_404.status_code == 404
        assert unbound_404.status_code == 404
        assert expired_404.status_code == 404
        assert (
            foreign_404.content == unknown_404.content == unbound_404.content == expired_404.content
        )
        assert ErrorResponse.model_validate(foreign_404.json()).error_code == (
            "feedback_target_not_found"
        )
        # Only the single valid owner feedback called tracer + feedback_recorded.
        assert len(tracer.feedback_records) == 1
        logs = [
            json.loads(line) for line in log_stream.getvalue().strip().splitlines() if line.strip()
        ]
        fb_logs = [entry for entry in logs if entry.get("event") == "feedback_recorded"]
        assert len(fb_logs) == 1
    finally:
        _cleanup_managed_loggers()


async def test_feedback_quota_spend_independence_and_rpm_limit() -> None:
    """T2.5 & T2.6 — Feedback bypasses daily quotas/spend cap while obeying per-IP RPM."""
    settings = _make_settings(
        rate_limit_rpm=3,
        daily_session_quota=1,
        daily_ip_quota=1,
    )
    spy_catalog = _SpyCatalogProvider()
    spy_quota = _SpyQuotaStore(allowed=True)
    spy_spend = _SpySpendLedger(spend_cap_active=False)
    app = create_app(
        settings,
        catalog_provider=spy_catalog,
        daily_quota_store=spy_quota,  # type: ignore[arg-type]
        spend_ledger=spy_spend,  # type: ignore[arg-type]
    )

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        # 1st chat request consumes quota slot 1/1 and RPM slot 1/3
        chat_res = await client.post(
            "/api/v1/chat",
            json={"message": "مرحبا"},
            headers={"X-Request-ID": "req-q-1"},
        )
        assert chat_res.status_code == 200
        tok = chat_res.headers["X-Session-Token"]

        # Exhaust daily quota + activate spend cap
        spy_quota.allowed = False
        spy_spend.spend_cap_active = True
        quota_before = spy_quota.calls
        spend_check_before = spy_spend.check_calls
        spend_rec_before = spy_spend.record_calls
        catalog_before = spy_catalog.calls

        # Feedback STILL succeeds under exhausted daily quota and active spend_cap_mode!
        fb_ok = await client.post(
            "/api/v1/feedback",
            json={"request_id": "req-q-1", "rating": "up"},
            headers={"X-Session-Token": tok},
        )
        assert fb_ok.status_code == 200
        assert spy_quota.calls == quota_before
        assert spy_spend.check_calls == spend_check_before
        assert spy_spend.record_calls == spend_rec_before
        assert spy_catalog.calls == catalog_before

        # 3rd request hits RPM slot 3/3, 4th triggers 429 rate_limit_exceeded + Retry-After
        fb_ok2 = await client.post(
            "/api/v1/feedback",
            json={"request_id": "req-q-1", "rating": "down"},
            headers={"X-Session-Token": tok},
        )
        assert fb_ok2.status_code == 200

        fb_429 = await client.post(
            "/api/v1/feedback",
            json={"request_id": "req-q-1", "rating": "up"},
            headers={"X-Session-Token": tok},
        )
        assert fb_429.status_code == 429
        assert int(fb_429.headers["Retry-After"]) >= 1
        assert ErrorResponse.model_validate(fb_429.json()).error_code == "rate_limit_exceeded"


async def test_standardized_turn_and_spend_logs_across_chat_stream_and_search() -> None:
    """T2.7 — /chat, /chat/stream, and /search emit standardized chat_turn_completed + spend."""
    settings = _make_settings(
        catalog_mode="seed",
        llm_mode="live",
        gemini_api_key=SecretStr("AIzaFakeUnitTestKey123456"),
    )

    async def _llm_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": (
                                        '{"action":"search","scope":"shopping",'
                                        '"query":"Anker earbuds","country":"EG",'
                                        '"store":"both","language":"en"}'
                                    )
                                }
                            ]
                        }
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 400,
                    "cachedContentTokenCount": 100,
                    "candidatesTokenCount": 50,
                },
            },
        )

    class _LiveTaggedSeedCatalog:
        async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
            res = await SeedCatalogProvider().search_offers(intent)
            return res.model_copy(
                update={
                    "source_mode": CatalogSourceMode.LIVE,
                    "cache_hit": False,
                    "billable_credits": 1,
                }
            )

    from commerce_ai.adapters.llm.gemini import GeminiLLMClient

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(_llm_handler))
    gemini_client = GeminiLLMClient(
        api_key=SecretStr("AIzaFakeUnitTestKey123456"),
        http_client=http_client,
    )
    app = create_app(
        settings,
        catalog_provider=_LiveTaggedSeedCatalog(),  # type: ignore[arg-type]
        llm_client=gemini_client,
    )
    log_stream = io.StringIO()
    configure_logging(settings, stream=log_stream)

    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            r_chat = await client.post(
                "/api/v1/chat",
                json={"message": "Find Anker earbuds", "country": "EG", "language": "en"},
                headers={"X-Request-ID": "req-log-chat"},
            )
            assert r_chat.status_code == 200
            tok = r_chat.headers["X-Session-Token"]
            sid = app.state.session_signer.verify(tok)
            assert sid is not None
            expected_hash = hash_session_id(sid, settings=settings)
            assert len(expected_hash) == 32

            async with client.stream(
                "POST",
                "/api/v1/chat/stream",
                json={"message": "cheaper", "country": "EG", "language": "en"},
                headers={"X-Request-ID": "req-log-stream", "X-Session-Token": tok},
            ) as r_stream:
                assert r_stream.status_code == 200
                await r_stream.aread()

            r_search = await client.post(
                "/api/v1/search",
                json={"query": "Anker earbuds", "country": "EG", "language": "en"},
                headers={"X-Request-ID": "req-log-search"},
            )
            assert r_search.status_code == 200

        events = [
            json.loads(line) for line in log_stream.getvalue().strip().splitlines() if line.strip()
        ]
        turn_events = [e for e in events if e.get("event") == "chat_turn_completed"]
        spend_events = [e for e in events if e.get("event") == "spend_recorded"]

        assert len(turn_events) == 2
        chat_evt = next(e for e in turn_events if e["request_id"] == "req-log-chat")
        stream_evt = next(e for e in turn_events if e["request_id"] == "req-log-stream")

        assert chat_evt["endpoint"] == "chat"
        assert chat_evt["session_hash"] == expected_hash
        assert chat_evt["tier"] == "tier1"
        assert chat_evt["llm_fallback_used"] is False
        assert chat_evt["status"] == "ok"
        assert chat_evt["degraded"] is False
        assert chat_evt["scope"] == "shopping"
        assert chat_evt["llm_calls"] == 1
        assert chat_evt["tokens_in"] == 400
        assert chat_evt["tokens_out"] == 50
        assert chat_evt["llm_provider"] == "gemini"
        assert chat_evt["cost_usd"] > 0.0
        assert chat_evt["llm_cost_usd"] > 0.0
        assert chat_evt["catalog_cost_usd"] == pytest.approx(0.0010)
        assert chat_evt["breaker_open"] is False
        assert isinstance(chat_evt["breaker_states"], dict)
        assert chat_evt["country"] == "EG"
        assert sid not in json.dumps(events)

        assert stream_evt["endpoint"] == "chat_stream"
        assert stream_evt["tier"] == "tier0"
        assert stream_evt["llm_calls"] == 0
        assert stream_evt["llm_provider"] == "none"

        assert {e["source"] for e in spend_events} == {"chat", "chat_stream", "search"}
        for s_evt in spend_events:
            assert type(s_evt["cost_usd"]) is float
            assert s_evt["cost_usd"] > 0.0
    finally:
        await http_client.aclose()
        _cleanup_managed_loggers()


async def test_feedback_error_edges_401_422_503_outages_fallback_and_openapi(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """T3.1-T3.5, T3.7, T7.1 — 401/422/503, binding/tracer resilience, None cache, OpenAPI."""
    settings = _make_settings()
    caplog.set_level(logging.WARNING)

    # Custom catalog_provider leaves app.state.cache_store=None -> uses app.state.feedback_store.
    custom_app = create_app(settings, catalog_provider=SeedCatalogProvider())
    assert custom_app.state.cache_store is None
    assert isinstance(custom_app.state.feedback_store, InMemoryTTLCache)

    async with (
        custom_app.router.lifespan_context(custom_app),
        httpx.AsyncClient(
            transport=ASGITransport(app=custom_app),
            base_url="http://test",
        ) as client,
    ):
        # T7.1 OpenAPI contract verification
        openapi = (await client.get("/openapi.json")).json()
        fb_op = openapi["paths"]["/api/v1/feedback"]["post"]
        assert {"200", "401", "404", "422", "429", "503"}.issubset(set(fb_op["responses"].keys()))
        req_schema = openapi["components"]["schemas"]["FeedbackRequest"]
        assert req_schema.get("additionalProperties") is False

        # T3.7 Chat + Feedback round-trip works when app.state.cache_store is None
        chat_res = await client.post(
            "/api/v1/chat",
            json={"message": "مرحبا"},
            headers={"X-Request-ID": "req-fallback-store-1"},
        )
        assert chat_res.status_code == 200
        tok = chat_res.headers["X-Session-Token"]
        fb_ok = await client.post(
            "/api/v1/feedback",
            json={"request_id": "req-fallback-store-1", "rating": "up"},
            headers={"X-Session-Token": tok},
        )
        assert fb_ok.status_code == 200

        # T3.1 Missing / malformed / tampered token -> 401 without reading binding store
        read_spy = _BrokenReadCacheStore()
        custom_app.state.feedback_store = read_spy
        for bad_headers in (
            {},
            {"X-Session-Token": "malformed"},
            {"X-Session-Token": f"{tok[:-1]}{'A' if tok[-1] != 'A' else 'B'}"},
        ):
            r_401 = await client.post(
                "/api/v1/feedback",
                json={"request_id": "req-fallback-store-1", "rating": "up"},
                headers=bad_headers,
            )
            assert r_401.status_code == 401
            assert "X-Session-Token" not in r_401.headers
            assert ErrorResponse.model_validate(r_401.json()).error_code == "invalid_session_token"

        # T3.5 Binding store outage on read -> 503 feedback_unavailable (retriable=True)
        r_503 = await client.post(
            "/api/v1/feedback",
            json={"request_id": "req-fallback-store-1", "rating": "up"},
            headers={"X-Session-Token": tok},
        )
        assert r_503.status_code == 503
        err_503 = ErrorResponse.model_validate(r_503.json())
        assert err_503.error_code == "feedback_unavailable"
        assert err_503.retriable is True
        assert "secretpw" not in r_503.text

        # T3.2 Extra free-text / bad rating / bad request_id -> 422
        for bad_body in (
            {"request_id": "req-1", "rating": "up", "comment": "my email is a@b.com"},
            {"request_id": "req-1", "rating": "meh"},
            {"request_id": "bad id!", "rating": "up"},
        ):
            r_422 = await client.post(
                "/api/v1/feedback",
                json=bad_body,
                headers={"X-Session-Token": tok},
            )
            assert r_422.status_code == 422

    # T3.3 Binding CacheStore write outage during /chat and /chat/stream still returns 200
    write_broken_app = create_app(settings)
    write_broken_app.state.cache_store = _BrokenWriteCacheStore()
    write_broken_app.state.feedback_store = _BrokenWriteCacheStore()
    async with (
        write_broken_app.router.lifespan_context(write_broken_app),
        httpx.AsyncClient(
            transport=ASGITransport(app=write_broken_app),
            base_url="http://test",
        ) as wb_client,
    ):
        chat_wb = await wb_client.post(
            "/api/v1/chat",
            json={"message": "مرحبا"},
            headers={"X-Request-ID": "req-wb-1"},
        )
        assert chat_wb.status_code == 200
        async with wb_client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={"message": "مرحبا"},
            headers={"X-Request-ID": "req-wb-2"},
        ) as stream_wb:
            assert stream_wb.status_code == 200
            assert "done" in (await stream_wb.aread()).decode("utf-8")
    assert "secretpw" not in caplog.text

    # T3.4 Langfuse tracer HTTP 500 during /feedback still returns 200 + emits feedback_recorded
    lf_fail_http = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(500, text="boom sk-lf-secret"))
    )
    lf_settings = _make_settings(
        langfuse_public_key=SecretStr("pk-lf-fail"),
        langfuse_secret_key=SecretStr("sk-lf-secret"),
    )
    lf_tracer = LangfuseTracer(
        public_key=SecretStr("pk-lf-fail"),
        secret_key=SecretStr("sk-lf-secret"),
        host="https://langfuse.test",
        http_client=lf_fail_http,
        settings=lf_settings,
    )
    lf_app = create_app(lf_settings, telemetry_tracer=lf_tracer)
    lf_log_stream = io.StringIO()
    configure_logging(lf_settings, stream=lf_log_stream)
    try:
        async with (
            lf_app.router.lifespan_context(lf_app),
            httpx.AsyncClient(
                transport=ASGITransport(app=lf_app),
                base_url="http://test",
            ) as lf_client,
        ):
            turn_res = await lf_client.post(
                "/api/v1/chat",
                json={"message": "مرحبا"},
                headers={"X-Request-ID": "req-lf-500"},
            )
            assert turn_res.status_code == 200
            fb_res = await lf_client.post(
                "/api/v1/feedback",
                json={"request_id": "req-lf-500", "rating": "up"},
                headers={"X-Session-Token": turn_res.headers["X-Session-Token"]},
            )
            assert fb_res.status_code == 200
            assert FeedbackResponse.model_validate(fb_res.json()).status == "recorded"

        fb_events = [
            json.loads(line)
            for line in lf_log_stream.getvalue().strip().splitlines()
            if line.strip()
        ]
        assert any(
            e.get("event") == "feedback_recorded" and e.get("request_id") == "req-lf-500"
            for e in fb_events
        )
        assert "sk-lf-secret" not in caplog.text
        assert build_feedback_binding_key("req-lf-500") == "commerce_ai:feedback:req-lf-500"
    finally:
        await lf_fail_http.aclose()
        _cleanup_managed_loggers()


async def test_f20_f21_f89_atomic_nx_binding_vote_dedup_and_search_feedback() -> None:
    """F-20 / F-21 / F-89 — Atomic SET NX binding, duplicate-vote dedup, and /search feedback."""
    import asyncio

    import fakeredis.aioredis

    from commerce_ai.adapters.cache.redis_store import RedisCacheStore
    from commerce_ai.api.feedback import bind_request_to_session

    # 1. F-21: Atomic SET NX race on RedisCacheStore(fakeredis) — strictly 1 concurrent owner wins.
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    redis_cache = RedisCacheStore(client=fake_redis)
    sid_a = "aaaa1111aaaa1111aaaa1111aaaa1111"
    sid_b = "bbbb2222bbbb2222bbbb2222bbbb2222"
    try:
        winners = await asyncio.gather(
            bind_request_to_session(
                store=redis_cache,
                request_id="req-nx-race-1",
                session_id=sid_a,
                ttl_seconds=300,
            ),
            bind_request_to_session(
                store=redis_cache,
                request_id="req-nx-race-1",
                session_id=sid_b,
                ttl_seconds=300,
            ),
        )
        assert sorted(winners) == [False, True]
    finally:
        await fake_redis.aclose()

    # 2. F-20 + F-89: Direct /search binds request_id for valid X-Session-Token;
    #    repeated identical feedback votes are idempotent without duplicate logs/Langfuse scores.
    settings = _make_settings()
    tracer = _SpyTracer()
    app = create_app(settings, telemetry_tracer=tracer)
    log_stream = io.StringIO()
    configure_logging(settings, stream=log_stream)
    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            _, owner_token = app.state.session_signer.mint()
            _, foreign_token = app.state.session_signer.mint()

            search_res = await client.post(
                "/api/v1/search",
                json={"query": "Anker earbuds", "country": "EG", "language": "en"},
                headers={
                    "X-Session-Token": owner_token,
                    "X-Request-ID": "req-search-fb-1",
                },
            )
            assert search_res.status_code == 200
            assert search_res.json()["request_id"] == "req-search-fb-1"

            # Foreign session cannot rate owner's direct search result -> 404.
            fb_foreign = await client.post(
                "/api/v1/feedback",
                json={"request_id": "req-search-fb-1", "rating": "up"},
                headers={"X-Session-Token": foreign_token},
            )
            assert fb_foreign.status_code == 404

            # First thumbs-up records telemetry + log.
            fb_up_1 = await client.post(
                "/api/v1/feedback",
                json={"request_id": "req-search-fb-1", "rating": "up"},
                headers={"X-Session-Token": owner_token},
            )
            assert fb_up_1.status_code == 200
            assert len(tracer.feedback_records) == 1

            # Identical repeat thumbs-up returns idempotent 200 with ZERO duplicate telemetry/logs!
            fb_up_2 = await client.post(
                "/api/v1/feedback",
                json={"request_id": "req-search-fb-1", "rating": "up"},
                headers={"X-Session-Token": owner_token},
            )
            assert fb_up_2.status_code == 200
            assert FeedbackResponse.model_validate(fb_up_2.json()).status == "recorded"
            assert len(tracer.feedback_records) == 1

            # Changing vote to thumbs-down emits new telemetry + log; repeating down is deduped.
            fb_down_1 = await client.post(
                "/api/v1/feedback",
                json={"request_id": "req-search-fb-1", "rating": "down"},
                headers={"X-Session-Token": owner_token},
            )
            assert fb_down_1.status_code == 200
            assert len(tracer.feedback_records) == 2

            fb_down_2 = await client.post(
                "/api/v1/feedback",
                json={"request_id": "req-search-fb-1", "rating": "down"},
                headers={"X-Session-Token": owner_token},
            )
            assert fb_down_2.status_code == 200
            assert len(tracer.feedback_records) == 2

        events = [
            json.loads(line) for line in log_stream.getvalue().strip().splitlines() if line.strip()
        ]
        fb_logs = [e for e in events if e.get("event") == "feedback_recorded"]
        assert len(fb_logs) == 2
        assert [e["rating"] for e in fb_logs] == ["up", "down"]
    finally:
        _cleanup_managed_loggers()


async def test_f50_separate_feedback_store_never_evicts_l1_l2_cache() -> None:
    """F-50 — get_feedback_store() uses dedicated feedback_store, isolating L1/L2 cache."""
    from commerce_ai.api.dependencies import get_feedback_store, get_optional_feedback_store

    settings = _make_settings(redis_url=None)
    app = create_app(settings)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        assert app.state.cache_store is not None
        assert app.state.feedback_store is not None
        assert app.state.feedback_store is not app.state.cache_store

        # Verify dependency accessors resolve dedicated feedback_store (dead-code fix)
        class _DummyReq:
            def __init__(self, app_obj: Any) -> None:
                self.app = app_obj

        dummy_req: Any = _DummyReq(app)
        assert get_feedback_store(dummy_req) is app.state.feedback_store
        assert get_optional_feedback_store(dummy_req) is app.state.feedback_store

        # Seed 50 L1/L2 entries into cache_store
        for idx in range(50):
            await app.state.cache_store.set(f"l1:prod:{idx}", f"offer-{idx}", 300)

        # Write 1,200 feedback bindings (exceeds L1/L2 cache_store's 1024-entry cap!)
        for idx in range(1200):
            await app.state.feedback_store.set(
                f"commerce_ai:feedback:req-{idx}",
                f"sess-{idx}",
                86_400,
            )

        # 100% of L1/L2 cache entries remain intact — zero eviction from feedback traffic!
        for idx in range(50):
            assert await app.state.cache_store.get(f"l1:prod:{idx}") == f"offer-{idx}"

        # End-to-end /chat + /feedback writes binding ONLY to feedback_store, not cache_store
        chat_res = await client.post(
            "/api/v1/chat",
            json={"message": "Anker earbuds", "country": "EG", "language": "en"},
            headers={"X-Request-ID": "req-isolated-fb-1"},
        )
        assert chat_res.status_code == 200
        tok = chat_res.headers["X-Session-Token"]
        assert await app.state.feedback_store.get("commerce_ai:feedback:req-isolated-fb-1")
        assert await app.state.cache_store.get("commerce_ai:feedback:req-isolated-fb-1") is None

        fb_res = await client.post(
            "/api/v1/feedback",
            json={"request_id": "req-isolated-fb-1", "rating": "up"},
            headers={"X-Session-Token": tok},
        )
        assert fb_res.status_code == 200
