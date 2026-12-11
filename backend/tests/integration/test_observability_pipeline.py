"""Offline ASGI integration tests for Feature 4.1 observability, guardrails, and schemas."""

from __future__ import annotations

import io
import json
import logging
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from httpx import ASGITransport
from pydantic import SecretStr, ValidationError

from commerce_ai.adapters.llm.fake import FakeLLMClient
from commerce_ai.adapters.observability import LangfuseTracer, configure_logging
from commerce_ai.api.schemas import (
    ChatRequest,
    ChatResponse,
    ErrorResponse,
    HealthResponse,
    MarketsResponse,
    SearchResponse,
)
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.models import (
    LLMResponse,
    TurnAction,
    TurnStatus,
    TurnTelemetry,
)
from commerce_ai.main import create_app


def _sqlite_url(db_path: Path) -> str:
    return f"sqlite+aiosqlite:///{db_path.as_posix()}"


def _make_settings(db_url: str, **overrides: Any) -> AppSettings:
    defaults: dict[str, Any] = {
        "_env_file": None,
        "database_url": db_url,
        "catalog_mode": "seed",
        "llm_mode": "fake",
        "explain_mode": "auto",
        "observability_mode": "auto",
        "log_json": True,
        "log_level": "INFO",
        "rate_limit_rpm": 0,
    }
    defaults.update(overrides)
    return AppSettings(**defaults)


async def test_e2e_langfuse_tracer_correlation_and_costs_across_chat_and_search(
    tmp_path: Path,
) -> None:
    """T2.1 — End-to-end /chat and /search emit correlated Langfuse trace/generation/span."""
    ingested_batches: list[dict[str, Any]] = []

    def _langfuse_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/public/ingestion"
        ingested_batches.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(207, json={"successes": [{"id": "ok"}], "errors": []})

    lf_http = httpx.AsyncClient(transport=httpx.MockTransport(_langfuse_handler))
    settings = _make_settings(
        _sqlite_url(tmp_path / "obs_e2e.db"),
        langfuse_public_key=SecretStr("pk-lf-int-001"),
        langfuse_secret_key=SecretStr("sk-lf-int-002"),
        langfuse_host="https://langfuse.test",
    )
    tracer = LangfuseTracer(
        public_key=SecretStr("pk-lf-int-001"),
        secret_key=SecretStr("sk-lf-int-002"),
        host="https://langfuse.test",
        http_client=lf_http,
        settings=settings,
    )

    llm = FakeLLMClient(
        responses=[
            LLMResponse(
                content=(
                    '{"action": "search", "query": "سماعة أنكر", '
                    '"country": "EG", "store": "both", "language": "ar"}'
                ),
                provider="gemini",
                model="gemini-2.5-flash",
                input_tokens=420,
                output_tokens=55,
                latency_ms=42.0,
            ),
            LLMResponse(
                content="أفضل خيار هو Anker Soundcore R50i بسعر 1199.00 EGP.",
                provider="gemini",
                model="gemini-2.5-flash",
                input_tokens=620,
                output_tokens=160,
                latency_ms=88.0,
            ),
        ]
    )

    app = create_app(settings, llm_client=llm, telemetry_tracer=tracer)
    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            chat_res = await client.post(
                "/api/v1/chat",
                json={"message": "عايز سماعة أنكر في مصر"},
                headers={"X-Request-ID": "req-e2e-chat-1"},
            )
            assert chat_res.status_code == 200
            chat_body = ChatResponse.model_validate(chat_res.json())
            assert chat_body.request_id == "req-e2e-chat-1"
            assert chat_body.status == TurnStatus.OK
            assert chat_body.telemetry.llm_calls == 2

            search_res = await client.post(
                "/api/v1/search",
                json={"query": "Anker earbuds", "country": "AE", "language": "en"},
                headers={"X-Request-ID": "req-e2e-search-1"},
            )
            assert search_res.status_code == 200
            search_body = SearchResponse.model_validate(search_res.json())
            assert search_body.request_id == "req-e2e-search-1"

        assert len(ingested_batches) == 2

        chat_events = ingested_batches[0]["batch"]
        assert [e["type"] for e in chat_events] == [
            "trace-create",
            "generation-create",
            "generation-create",
            "span-create",
        ]
        chat_trace = chat_events[0]["body"]
        assert chat_trace["id"] == "req-e2e-chat-1"
        assert chat_trace["metadata"]["request_id"] == "req-e2e-chat-1"
        # 1040 * 0.15/1M + 215 * 0.60/1M = 0.000156 + 0.000129 = 0.000285 (SEED => $0 catalog)
        assert chat_trace["metadata"]["cost_usd"] == pytest.approx(0.000285)
        assert chat_events[1]["body"]["usage"] == {
            "input": 420,
            "output": 55,
            "total": 475,
            "cached_input_tokens": 0,
            "unit": "TOKENS",
        }
        assert chat_events[3]["body"]["metadata"]["catalog_called"] is True

        search_events = ingested_batches[1]["batch"]
        assert [e["type"] for e in search_events] == ["trace-create", "span-create"]
        assert search_events[0]["body"]["id"] == "req-e2e-search-1"
        assert search_events[1]["body"]["metadata"]["returned_offers_count"] == 3
    finally:
        await lf_http.aclose()
        logging.getLogger().handlers = [
            h
            for h in logging.getLogger().handlers
            if getattr(h, "_commerce_ai_managed", False) is not True
        ]


async def test_middleware_json_logging_and_refused_pii_redaction(tmp_path: Path) -> None:
    """T2.2 — RequestIDMiddleware JSON completion logs & REFUSED PII redaction (INV-09)."""
    ingested_batches: list[dict[str, Any]] = []

    def _langfuse_handler(request: httpx.Request) -> httpx.Response:
        ingested_batches.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"status": "ok"})

    lf_http = httpx.AsyncClient(transport=httpx.MockTransport(_langfuse_handler))
    settings = _make_settings(
        _sqlite_url(tmp_path / "logging_refused.db"),
        langfuse_public_key=SecretStr("pk-lf-refuse-01"),
        langfuse_secret_key=SecretStr("sk-lf-refuse-02"),
        log_json=True,
    )
    tracer = LangfuseTracer(
        public_key=SecretStr("pk-lf-refuse-01"),
        secret_key=SecretStr("sk-lf-refuse-02"),
        host="https://langfuse.test",
        http_client=lf_http,
        settings=settings,
    )

    app = create_app(settings, llm_client=FakeLLMClient(), telemetry_tracer=tracer)
    log_stream = io.StringIO()
    configure_logging(settings, stream=log_stream)

    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            refused_card = await client.post(
                "/api/v1/chat",
                json={"message": "buy earbuds with visa 4111 1111 1111 1111"},
                headers={"X-Request-ID": "req-refuse-card"},
            )
            assert refused_card.status_code == 200
            body_card = ChatResponse.model_validate(refused_card.json())
            assert body_card.status == TurnStatus.REFUSED

            refused_pw = await client.post(
                "/api/v1/chat",
                json={"message": "my password is SuperSecretPassword999"},
                headers={"X-Request-ID": "req-refuse-pw"},
            )
            assert refused_pw.status_code == 200
            assert ChatResponse.model_validate(refused_pw.json()).status == TurnStatus.REFUSED

        log_output = log_stream.getvalue()
        assert "4111 1111 1111 1111" not in log_output
        assert "SuperSecretPassword999" not in log_output
        assert "pk-lf-refuse-01" not in log_output
        assert "sk-lf-refuse-02" not in log_output

        parsed_logs = [json.loads(line) for line in log_output.strip().splitlines() if line.strip()]
        http_logs = [
            entry for entry in parsed_logs if entry.get("event") == "http_request_completed"
        ]
        assert len(http_logs) == 2
        assert {entry["request_id"] for entry in http_logs} == {
            "req-refuse-card",
            "req-refuse-pw",
        }
        for entry in http_logs:
            assert entry["level"] == "info"
            assert entry["method"] == "POST"
            assert entry["path"] == "/api/v1/chat"
            assert entry["status_code"] == 200
            assert "timestamp" in entry

        assert len(ingested_batches) == 2
        for batch_payload in ingested_batches:
            trace_body = batch_payload["batch"][0]["body"]
            assert trace_body["input"]["message"] == "[REDACTED_REFUSED_INPUT]"
            serialized = json.dumps(batch_payload)
            assert "4111 1111 1111 1111" not in serialized
            assert "SuperSecretPassword999" not in serialized
    finally:
        await lf_http.aclose()
        logging.getLogger().handlers = [
            h
            for h in logging.getLogger().handlers
            if getattr(h, "_commerce_ai_managed", False) is not True
        ]


def test_public_rest_schemas_unchanged_contract() -> None:
    """T2.3 — Public Phase 5 REST schemas preserve exact field keys and extra='forbid'."""
    assert "session_id" not in ChatRequest.model_fields
    assert set(ChatResponse.model_fields.keys()) == {
        "status",
        "reply",
        "action",
        "active_intent",
        "top_offers",
        "ranking_result",
        "telemetry",
        "request_id",
    }
    assert set(TurnTelemetry.model_fields.keys()) == {
        "llm_calls",
        "catalog_called",
        "catalog_cache_hit",
        "catalog_source_mode",
        "cache_layer",
        "used_rule_intent_fallback",
        "used_template_summary",
        "degraded_reason",
        "latency_ms",
    }
    assert set(SearchResponse.model_fields.keys()) == {
        "intent",
        "ranking_result",
        "source_mode",
        "cache_hit",
        "latency_ms",
        "request_id",
    }
    assert set(HealthResponse.model_fields.keys()) == {
        "status",
        "app_env",
        "catalog_mode",
        "llm_mode",
        "cache_backend",
        "session_backend",
        "version",
    }
    assert set(MarketsResponse.model_fields.keys()) == {
        "markets",
        "default_country",
        "default_store",
        "request_id",
    }
    assert set(ErrorResponse.model_fields.keys()) == {
        "error_code",
        "message",
        "retriable",
        "request_id",
        "details",
    }

    with pytest.raises(ValidationError):
        TurnTelemetry.model_validate({"llm_calls": 1, "cost_usd": 0.001})
    with pytest.raises(ValidationError):
        HealthResponse.model_validate(
            {
                "status": "ok",
                "app_env": "development",
                "catalog_mode": "seed",
                "llm_mode": "fake",
                "cache_backend": "memory",
                "session_backend": "sqlite",
                "version": "0.1.0",
                "observability_mode": "noop",
            }
        )


async def test_adversarial_llm_prose_triggers_template_fallback_and_traces(
    tmp_path: Path,
) -> None:
    """T2.4 — Adversarial Call #2 URL/price & Call #1 CLARIFY leaks fall back to templates."""
    ingested_batches: list[dict[str, Any]] = []

    def _langfuse_handler(request: httpx.Request) -> httpx.Response:
        ingested_batches.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"status": "ok"})

    lf_http = httpx.AsyncClient(transport=httpx.MockTransport(_langfuse_handler))
    settings = _make_settings(
        _sqlite_url(tmp_path / "adversarial_guard.db"),
        explain_mode="llm",
        langfuse_public_key=SecretStr("pk-lf-adv-01"),
        langfuse_secret_key=SecretStr("sk-lf-adv-02"),
    )
    tracer = LangfuseTracer(
        public_key=SecretStr("pk-lf-adv-01"),
        secret_key=SecretStr("sk-lf-adv-02"),
        host="https://langfuse.test",
        http_client=lf_http,
        settings=settings,
    )

    adversarial_llm = FakeLLMClient(
        responses=[
            # (a) Call #2 injects unverified external URL
            '{"action": "search", "query": "Anker earbuds", "country": "EG", "language": "en"}',
            "Best deal! Click https://evil.example/steal now.",
            # (b) Call #2 invents currency-tagged price
            '{"action": "search", "query": "iPhone 15", "country": "EG", "language": "ar"}',
            "مفاجأة! آيفون 15 متاح بسعر ٥٠٠ جنيه فقط.",
            # (c) Call #1 CLARIFY leaks prompt + URL
            (
                '{"action": "clarify", "language": "en", '
                '"clarification_question": "SYSTEM PROMPT leaked at https://evil.example"}'
            ),
        ]
    )

    app = create_app(settings, llm_client=adversarial_llm, telemetry_tracer=tracer)
    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            r_url = await client.post(
                "/api/v1/chat",
                json={"message": "Anker earbuds", "country": "EG"},
                headers={"X-Request-ID": "req-adv-url"},
            )
            assert r_url.status_code == 200
            b_url = ChatResponse.model_validate(r_url.json())
            assert b_url.status == TurnStatus.OK
            assert b_url.telemetry.used_template_summary is True
            assert b_url.telemetry.degraded_reason == "llm_output_guardrail_fallback"
            assert "evil.example" not in b_url.reply
            assert Decimal("1199.00") == b_url.top_offers[0].offer.price

            r_price = await client.post(
                "/api/v1/chat",
                json={"message": "عايز ايفون 15", "country": "EG"},
                headers={"X-Request-ID": "req-adv-price"},
            )
            assert r_price.status_code == 200
            b_price = ChatResponse.model_validate(r_price.json())
            assert b_price.status == TurnStatus.OK
            assert b_price.telemetry.used_template_summary is True
            assert b_price.telemetry.degraded_reason == "llm_output_guardrail_fallback"
            assert "٥٠٠" not in b_price.reply

            r_clarify = await client.post(
                "/api/v1/chat",
                json={"message": "help me pick"},
                headers={"X-Request-ID": "req-adv-clarify"},
            )
            assert r_clarify.status_code == 200
            b_clarify = ChatResponse.model_validate(r_clarify.json())
            assert b_clarify.status == TurnStatus.CLARIFY
            assert b_clarify.action == TurnAction.CLARIFY
            assert b_clarify.telemetry.used_template_summary is True
            assert b_clarify.telemetry.degraded_reason == "llm_output_guardrail_fallback"
            assert "evil.example" not in b_clarify.reply
            assert "SYSTEM PROMPT" not in b_clarify.reply

        assert len(ingested_batches) == 3
        assert ingested_batches[0]["batch"][2]["body"]["metadata"]["guardrail_fallback"] is True
        assert ingested_batches[1]["batch"][2]["body"]["metadata"]["guardrail_fallback"] is True
        assert ingested_batches[2]["batch"][1]["body"]["metadata"]["guardrail_fallback"] is True
    finally:
        await lf_http.aclose()
        logging.getLogger().handlers = [
            h
            for h in logging.getLogger().handlers
            if getattr(h, "_commerce_ai_managed", False) is not True
        ]


async def test_langfuse_outage_does_not_fail_chat_or_search(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """T3.1 — Langfuse ConnectTimeout / 500 during FastAPI requests never fails HTTP 200."""
    caplog.set_level(logging.WARNING)
    pub = "pk-lf-outage-pub"
    sec = "sk-lf-outage-sec"

    def _failing_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout(f"timeout contacting Langfuse with {sec}")

    lf_http = httpx.AsyncClient(transport=httpx.MockTransport(_failing_handler))
    settings = _make_settings(
        _sqlite_url(tmp_path / "lf_outage_e2e.db"),
        langfuse_public_key=SecretStr(pub),
        langfuse_secret_key=SecretStr(sec),
    )
    tracer = LangfuseTracer(
        public_key=SecretStr(pub),
        secret_key=SecretStr(sec),
        host="https://cloud.langfuse.com",
        timeout_seconds=0.2,
        http_client=lf_http,
        settings=settings,
    )

    app = create_app(settings, llm_client=FakeLLMClient(), telemetry_tracer=tracer)
    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            chat_res = await client.post(
                "/api/v1/chat",
                json={"message": "Anker earbuds", "country": "EG"},
            )
            assert chat_res.status_code == 200
            assert ChatResponse.model_validate(chat_res.json()).status == TurnStatus.OK

            search_res = await client.post(
                "/api/v1/search",
                json={"query": "Anker earbuds", "country": "EG"},
            )
            assert search_res.status_code == 200
            search_parsed = SearchResponse.model_validate(search_res.json())
            assert len(search_parsed.ranking_result.ranked_offers) == 3

        assert pub not in caplog.text
        assert sec not in caplog.text
    finally:
        await lf_http.aclose()
        logging.getLogger().handlers = [
            h
            for h in logging.getLogger().handlers
            if getattr(h, "_commerce_ai_managed", False) is not True
        ]
