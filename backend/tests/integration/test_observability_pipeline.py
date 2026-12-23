"""Offline ASGI integration tests for Feature 4.1 observability, guardrails, and schemas."""

from __future__ import annotations

import io
import json
import logging
from decimal import Decimal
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

_IN_MEMORY_SQLITE_URL = "sqlite+aiosqlite:///:memory:"


def _make_settings(db_url: str = _IN_MEMORY_SQLITE_URL, **overrides: Any) -> AppSettings:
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


async def test_e2e_langfuse_tracer_correlation_and_costs_across_chat_and_search() -> None:
    """T2.1 — End-to-end /chat and /search emit correlated Langfuse trace/generation/span."""
    ingested_batches: list[dict[str, Any]] = []

    def _langfuse_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/public/ingestion"
        ingested_batches.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(207, json={"successes": [{"id": "ok"}], "errors": []})

    lf_http = httpx.AsyncClient(transport=httpx.MockTransport(_langfuse_handler))
    settings = _make_settings(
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

        await tracer.flush(timeout_seconds=2.0)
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
        assert chat_trace["environment"] == "development"
        assert chat_trace["release"] == "0.1.0-rc3"
        assert chat_trace["metadata"]["request_id"] == "req-e2e-chat-1"
        assert chat_trace["metadata"]["tier_used"] == "tier1"
        assert chat_trace["metadata"]["scope"] == "shopping"
        assert set(chat_trace["metadata"]["stage_latencies_ms"].keys()) >= {
            "session_load",
            "intent_llm",
            "l2_lookup",
            "catalog",
            "ranking",
            "explain",
            "session_save",
        }
        assert len(chat_trace["metadata"]["top_offers"]) == 3
        assert chat_trace["metadata"]["intent"]["country"] == "EG"
        # 1040 * 0.30/1M + 215 * 2.50/1M = 0.000312 + 0.0005375 = 0.0008495 (SEED => $0 catalog)
        assert chat_trace["metadata"]["cost_usd"] == pytest.approx(0.0008495)
        assert chat_events[1]["body"]["usage"] == {
            "input": 420,
            "output": 55,
            "total": 475,
            "cached_input_tokens": 0,
            "reasoning_tokens": 0,
            "unit": "TOKENS",
        }
        assert chat_events[1]["body"]["usageDetails"] == {
            "input": 420,
            "output": 55,
            "total": 475,
            "cached_input_tokens": 0,
            "reasoning_tokens": 0,
        }
        assert chat_events[1]["body"]["startTime"] < chat_events[1]["body"]["endTime"]
        assert chat_events[2]["body"]["startTime"] < chat_events[2]["body"]["endTime"]
        assert chat_events[1]["body"]["endTime"] != chat_events[2]["body"]["endTime"]
        assert chat_events[3]["body"]["startTime"] < chat_events[3]["body"]["endTime"]
        assert chat_events[3]["body"]["metadata"]["catalog_called"] is True

        search_events = ingested_batches[1]["batch"]
        assert [e["type"] for e in search_events] == ["trace-create", "span-create"]
        assert search_events[0]["body"]["id"] == "req-e2e-search-1"
        assert search_events[0]["body"]["metadata"]["scoring_version"] == "1"
        assert search_events[0]["body"]["metadata"]["catalog_version"] == "1"
        assert search_events[1]["body"]["startTime"] < search_events[1]["body"]["endTime"]
        assert search_events[1]["body"]["metadata"]["returned_offers_count"] == 3
    finally:
        await tracer.aclose()
        await lf_http.aclose()
        logging.getLogger().handlers = [
            h
            for h in logging.getLogger().handlers
            if getattr(h, "_commerce_ai_managed", False) is not True
        ]


async def test_middleware_json_logging_and_refused_pii_redaction() -> None:
    """T2.2 — RequestIDMiddleware JSON completion logs & REFUSED PII redaction (INV-09)."""
    ingested_batches: list[dict[str, Any]] = []

    def _langfuse_handler(request: httpx.Request) -> httpx.Response:
        ingested_batches.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"status": "ok"})

    lf_http = httpx.AsyncClient(transport=httpx.MockTransport(_langfuse_handler))
    settings = _make_settings(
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

        await tracer.flush(timeout_seconds=2.0)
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
            assert trace_body["metadata"]["tier_used"] == "guardrail"
            serialized = json.dumps(batch_payload)
            assert "4111 1111 1111 1111" not in serialized
            assert "SuperSecretPassword999" not in serialized
    finally:
        await tracer.aclose()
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


async def test_adversarial_llm_prose_triggers_template_fallback_and_traces() -> None:
    """T2.4 — Adversarial Call #2 URL/price & Call #1 CLARIFY leaks fall back to templates."""
    ingested_batches: list[dict[str, Any]] = []

    def _langfuse_handler(request: httpx.Request) -> httpx.Response:
        ingested_batches.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"status": "ok"})

    lf_http = httpx.AsyncClient(transport=httpx.MockTransport(_langfuse_handler))
    settings = _make_settings(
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

        await tracer.flush(timeout_seconds=2.0)
        assert len(ingested_batches) == 3
        assert ingested_batches[0]["batch"][2]["body"]["metadata"]["guardrail_fallback"] is True
        assert ingested_batches[1]["batch"][2]["body"]["metadata"]["guardrail_fallback"] is True
        assert ingested_batches[2]["batch"][1]["body"]["metadata"]["guardrail_fallback"] is True
    finally:
        await tracer.aclose()
        await lf_http.aclose()
        logging.getLogger().handlers = [
            h
            for h in logging.getLogger().handlers
            if getattr(h, "_commerce_ai_managed", False) is not True
        ]


async def test_langfuse_outage_does_not_fail_chat_or_search(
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

        await tracer.flush(timeout_seconds=2.0)
        assert pub not in caplog.text
        assert sec not in caplog.text
    finally:
        await tracer.aclose()
        await lf_http.aclose()
        logging.getLogger().handlers = [
            h
            for h in logging.getLogger().handlers
            if getattr(h, "_commerce_ai_managed", False) is not True
        ]


async def test_f11_e2e_unified_keyed_session_hash_and_langfuse_pii_masking() -> None:
    """F-11 — Langfuse sessionId == CloudWatch session_hash (32-hex HMAC) & PII masked E2E."""
    import hashlib

    from commerce_ai.api.feedback import hash_session_id

    ingested_batches: list[dict[str, Any]] = []

    def _langfuse_handler(request: httpx.Request) -> httpx.Response:
        ingested_batches.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(207, json={"successes": [{"id": "ok"}], "errors": []})

    lf_http = httpx.AsyncClient(transport=httpx.MockTransport(_langfuse_handler))
    signing_secret = "f11-e2e-session-signing-secret-32-bytes!!"
    settings = _make_settings(
        langfuse_public_key=SecretStr("pk-lf-f11-e2e"),
        langfuse_secret_key=SecretStr("sk-lf-f11-e2e"),
        langfuse_host="https://langfuse.test",
        session_signing_secret=SecretStr(signing_secret),
        explain_mode="template",
    )
    tracer = LangfuseTracer(
        public_key=SecretStr("pk-lf-f11-e2e"),
        secret_key=SecretStr("sk-lf-f11-e2e"),
        host="https://langfuse.test",
        http_client=lf_http,
        settings=settings,
    )
    llm = FakeLLMClient(
        responses=[
            LLMResponse(
                content=(
                    '{"action": "search", "query": "Anker earbuds 256GB '
                    'buyer@example.com +20 10 1234 5678", '
                    '"country": "EG", "store": "both", "language": "en"}'
                ),
                provider="gemini",
                model="gemini-2.5-flash",
                input_tokens=100,
                output_tokens=30,
                latency_ms=20.0,
            ),
        ]
    )

    app = create_app(settings, llm_client=llm, telemetry_tracer=tracer)
    log_stream = io.StringIO()
    configure_logging(settings, stream=log_stream)

    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            chat_res = await client.post(
                "/api/v1/chat",
                json={
                    "message": (
                        "Anker earbuds under 5000 EGP email buyer@example.com "
                        "phone +20 10 1234 5678 or 0501234567"
                    ),
                    "country": "EG",
                    "language": "en",
                },
                headers={"X-Request-ID": "req-f11-chat-1"},
            )
            assert chat_res.status_code == 200
            token = chat_res.headers["X-Session-Token"]
            raw_sid = app.state.session_signer.verify(token)
            assert raw_sid is not None
            token_sig = token.split(".")[2]

            fb_res = await client.post(
                "/api/v1/feedback",
                json={"request_id": "req-f11-chat-1", "rating": "up", "country": "EG"},
                headers={"X-Session-Token": token},
            )
            assert fb_res.status_code == 200

            search_res = await client.post(
                "/api/v1/search",
                json={
                    "query": "Anker earbuds 2500 SAR +971 50 123 4567 test@shop.ae",
                    "country": "AE",
                    "language": "en",
                },
                headers={"X-Request-ID": "req-f11-search-1"},
            )
            assert search_res.status_code == 200

        await tracer.flush(timeout_seconds=2.0)
        logs = [
            json.loads(line) for line in log_stream.getvalue().strip().splitlines() if line.strip()
        ]
        turn_log = next(
            e
            for e in logs
            if e.get("event") == "chat_turn_completed" and e.get("request_id") == "req-f11-chat-1"
        )
        fb_log = next(
            e
            for e in logs
            if e.get("event") == "feedback_recorded" and e.get("request_id") == "req-f11-chat-1"
        )
        chat_lf_trace = ingested_batches[0]["batch"][0]["body"]
        search_lf_trace = ingested_batches[2]["batch"][0]["body"]

        expected_hash = hash_session_id(raw_sid, settings=settings)
        unsalted_sha256 = hashlib.sha256(raw_sid.encode("utf-8")).hexdigest()

        assert len(expected_hash) == 32
        assert chat_lf_trace["sessionId"] == expected_hash
        assert turn_log["session_hash"] == expected_hash
        assert fb_log["session_hash"] == expected_hash
        assert expected_hash != raw_sid
        assert expected_hash != unsalted_sha256
        assert expected_hash != unsalted_sha256[:32]
        assert expected_hash != token_sig

        # Raw session_id and incidental PII never appear in Langfuse or CloudWatch logs.
        all_lf_json = json.dumps(ingested_batches)
        assert raw_sid not in all_lf_json
        assert raw_sid not in log_stream.getvalue()
        for pii in (
            "buyer@example.com",
            "+20 10 1234 5678",
            "0501234567",
            "+971 50 123 4567",
            "test@shop.ae",
        ):
            assert pii not in all_lf_json
        assert "[REDACTED_EMAIL]" in chat_lf_trace["input"]["message"]
        assert "[REDACTED_PHONE]" in chat_lf_trace["input"]["message"]
        assert "5000 EGP" in chat_lf_trace["input"]["message"]
        assert "[REDACTED_EMAIL]" in chat_lf_trace["metadata"]["intent_query"]
        assert "[REDACTED_PHONE]" in chat_lf_trace["metadata"]["intent_query"]
        assert "256GB" in chat_lf_trace["metadata"]["intent_query"]
        assert "[REDACTED_EMAIL]" in search_lf_trace["input"]["query"]
        assert "[REDACTED_PHONE]" in search_lf_trace["input"]["query"]
        assert "Anker earbuds 2500 SAR" in search_lf_trace["input"]["query"]

        # Verify explicit telemetry_hmac_key takes priority identically across both sinks.
        class _SettingsWithTelemetryKey(AppSettings):
            telemetry_hmac_key: SecretStr | None = None

        explicit_key = "explicit-f11-telemetry-hmac-key-32-bytes!"
        explicit_settings = _SettingsWithTelemetryKey(
            _env_file=None,
            database_url=_IN_MEMORY_SQLITE_URL,
            catalog_mode="seed",
            llm_mode="fake",
            explain_mode="template",
            observability_mode="auto",
            log_json=True,
            rate_limit_rpm=0,
            session_signing_secret=SecretStr(signing_secret),
            telemetry_hmac_key=SecretStr(explicit_key),
            langfuse_public_key=SecretStr("pk-lf-f11-exp"),
            langfuse_secret_key=SecretStr("sk-lf-f11-exp"),
        )
        explicit_batches: list[dict[str, Any]] = []
        exp_http = httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda req: (
                    explicit_batches.append(json.loads(req.content.decode("utf-8")))
                    or httpx.Response(207, json={"successes": [{"id": "ok"}], "errors": []})
                )
            )
        )
        exp_tracer = LangfuseTracer(
            public_key=SecretStr("pk-lf-f11-exp"),
            secret_key=SecretStr("sk-lf-f11-exp"),
            host="https://langfuse.test",
            http_client=exp_http,
            settings=explicit_settings,
        )
        exp_app = create_app(
            explicit_settings, llm_client=FakeLLMClient(), telemetry_tracer=exp_tracer
        )
        exp_log_stream = io.StringIO()
        configure_logging(explicit_settings, stream=exp_log_stream)
        try:
            async with (
                exp_app.router.lifespan_context(exp_app),
                httpx.AsyncClient(
                    transport=ASGITransport(app=exp_app), base_url="http://test"
                ) as exp_client,
            ):
                exp_res = await exp_client.post(
                    "/api/v1/chat",
                    json={"message": "Anker earbuds", "country": "EG", "language": "en"},
                    headers={"X-Request-ID": "req-f11-explicit-key"},
                )
                assert exp_res.status_code == 200
                exp_sid = exp_app.state.session_signer.verify(exp_res.headers["X-Session-Token"])
                assert exp_sid is not None
            await exp_tracer.flush(timeout_seconds=2.0)
            exp_logs = [
                json.loads(line)
                for line in exp_log_stream.getvalue().strip().splitlines()
                if line.strip()
            ]
            exp_turn_log = next(
                e
                for e in exp_logs
                if e.get("request_id") == "req-f11-explicit-key"
                and e.get("event") == "chat_turn_completed"
            )
            exp_lf_sid = explicit_batches[0]["batch"][0]["body"]["sessionId"]
            assert exp_lf_sid == exp_turn_log["session_hash"]
            assert exp_lf_sid == hash_session_id(exp_sid, settings=explicit_settings)
            assert exp_lf_sid != hash_session_id(exp_sid, settings=settings)
        finally:
            await exp_tracer.aclose()
            await exp_http.aclose()
    finally:
        await tracer.aclose()
        await lf_http.aclose()
        logging.getLogger().handlers = [
            h
            for h in logging.getLogger().handlers
            if getattr(h, "_commerce_ai_managed", False) is not True
        ]


async def test_f49_slow_langfuse_never_stalls_chat_hot_path() -> None:
    """F-49 — A slow 0.4s Langfuse HTTP transport does not stall /chat wall-clock latency."""
    import asyncio
    import time

    release_export = asyncio.Event()
    exported_batches: list[dict[str, Any]] = []

    class _GatedSlowTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            await release_export.wait()
            exported_batches.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"ok": True})

    lf_http = httpx.AsyncClient(transport=_GatedSlowTransport())
    settings = _make_settings(
        explain_mode="template",
        langfuse_public_key=SecretStr("pk-lf-f49-hot"),
        langfuse_secret_key=SecretStr("sk-lf-f49-hot"),
    )
    tracer = LangfuseTracer(
        public_key=SecretStr("pk-lf-f49-hot"),
        secret_key=SecretStr("sk-lf-f49-hot"),
        host="https://langfuse.test",
        http_client=lf_http,
        settings=settings,
    )
    app = create_app(settings, llm_client=FakeLLMClient(), telemetry_tracer=tracer)
    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            t0 = time.perf_counter()
            res = await client.post(
                "/api/v1/chat",
                json={"message": "Anker earbuds", "country": "EG"},
                headers={"X-Request-ID": "req-f49-hot-1"},
            )
            wall_ms = (time.perf_counter() - t0) * 1000.0
            assert res.status_code == 200
            # Request finished cleanly while Langfuse HTTP export is still blocked on release_export
            assert exported_batches == []
            assert wall_ms < 250.0

        release_export.set()
        assert await tracer.flush(timeout_seconds=2.0) is True
        assert len(exported_batches) == 1
        assert exported_batches[0]["batch"][0]["body"]["id"] == "req-f49-hot-1"
    finally:
        await tracer.aclose()
        await lf_http.aclose()
        logging.getLogger().handlers = [
            h
            for h in logging.getLogger().handlers
            if getattr(h, "_commerce_ai_managed", False) is not True
        ]

    # Defense-in-depth in graph.py: even a blocking custom TelemetryTracer never stalls run_turn().
    from commerce_ai.adapters.catalog.seed_provider import SeedCatalogProvider
    from commerce_ai.adapters.session.memory import InMemorySessionStore
    from commerce_ai.agent.graph import ShoppingAssistantWorkflow

    custom_release = asyncio.Event()
    custom_finished = asyncio.Event()

    class _BlockingCustomTracer:
        async def record_chat_turn(self, trace: Any) -> None:
            _ = trace
            await custom_release.wait()
            custom_finished.set()

        async def record_direct_search(self, trace: Any) -> None:
            _ = trace

        async def record_feedback(self, record: Any) -> None:
            _ = record

        async def aclose(self) -> None:
            return None

    wf = ShoppingAssistantWorkflow(
        settings=_make_settings(explain_mode="template"),
        catalog_provider=SeedCatalogProvider(),
        session_repository=InMemorySessionStore(),
        llm_client=FakeLLMClient(),
        telemetry_tracer=_BlockingCustomTracer(),
    )
    t_wf = time.perf_counter()
    res_wf = await wf.run_turn(message="Anker earbuds", session_id="sess-custom-slow-1")
    wf_ms = (time.perf_counter() - t_wf) * 1000.0
    assert res_wf.status == TurnStatus.OK
    assert not custom_finished.is_set()
    assert wf_ms < 200.0
    custom_release.set()
    await asyncio.wait_for(custom_finished.wait(), timeout=1.0)


async def test_stage2_routes_wire_full_turn_and_direct_search_structured_logs() -> None:
    """F-46/F-80 — REST /chat, SSE /chat/stream, and /search forward full structured telemetry."""
    from commerce_ai.adapters.quota.memory import InMemorySpendLedger

    settings = _make_settings(
        app_env="staging",
        app_release="0.1.0-rc3",
        catalog_version="v2026.12",
        explain_mode="template",
        observability_mode="noop",
        session_signing_secret=SecretStr("staging-stage2-integration-secret-32-bytes!"),
    )
    llm = FakeLLMClient(
        responses=[
            LLMResponse(
                content=(
                    '{"action": "search", "query": "Anker earbuds", '
                    '"country": "EG", "store": "both", "language": "en"}'
                ),
                provider="groq",
                model="openai/gpt-oss-20b",
                input_tokens=320,
                cached_input_tokens=80,
                output_tokens=64,
                reasoning_tokens=16,
                latency_ms=19.5,
            ),
            LLMResponse(
                content=(
                    '{"action": "search", "query": "Anker earbuds", '
                    '"country": "EG", "store": "both", "language": "en"}'
                ),
                provider="groq",
                model="openai/gpt-oss-20b",
                input_tokens=300,
                cached_input_tokens=120,
                output_tokens=50,
                reasoning_tokens=10,
                latency_ms=15.0,
            ),
        ]
    )

    app = create_app(settings, llm_client=llm, spend_ledger=InMemorySpendLedger())
    log_stream = io.StringIO()
    configure_logging(settings, stream=log_stream)
    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            chat_res = await client.post(
                "/api/v1/chat",
                json={"message": "Anker earbuds in Egypt", "country": "EG", "language": "en"},
                headers={"X-Request-ID": "req-s2-chat-1"},
            )
            assert chat_res.status_code == 200
            token = chat_res.headers["X-Session-Token"]

            # Second identical turn hits L2 cache over SSE stream.
            async with client.stream(
                "POST",
                "/api/v1/chat/stream",
                json={"message": "Anker earbuds in Egypt", "country": "EG", "language": "en"},
                headers={"X-Request-ID": "req-s2-stream-1", "X-Session-Token": token},
            ) as stream_res:
                assert stream_res.status_code == 200
                await stream_res.aread()

            search_res = await client.post(
                "/api/v1/search",
                json={"query": "Anker earbuds", "country": "AE", "language": "en"},
                headers={"X-Request-ID": "req-s2-search-1"},
            )
            assert search_res.status_code == 200

        events = [
            json.loads(line) for line in log_stream.getvalue().strip().splitlines() if line.strip()
        ]
        chat_evt = next(
            e
            for e in events
            if e.get("event") == "chat_turn_completed" and e.get("request_id") == "req-s2-chat-1"
        )
        assert chat_evt["endpoint"] == "chat"
        assert chat_evt["action"] == "search"
        assert chat_evt["top_offers_count"] == 3
        assert chat_evt["llm_model"] == "openai/gpt-oss-20b"
        assert chat_evt["cached_input_tokens"] == 80
        assert chat_evt["reasoning_tokens"] == 16
        assert chat_evt["cache_hit_type"] == "none"
        assert chat_evt["cache_hit"] is False
        assert chat_evt["scoring_version"] == "1"
        assert chat_evt["catalog_version"] == "v2026.12"
        assert chat_evt["app_env"] == "staging"
        assert chat_evt["release"] == "0.1.0-rc3"
        assert set(chat_evt["stage_latencies_ms"].keys()) >= {
            "session_load",
            "intent_llm",
            "l2_lookup",
            "catalog",
            "ranking",
            "explain",
            "session_save",
        }

        stream_evt = next(
            e
            for e in events
            if e.get("event") == "chat_turn_completed" and e.get("request_id") == "req-s2-stream-1"
        )
        assert stream_evt["endpoint"] == "chat_stream"
        assert stream_evt["action"] == "search"
        assert stream_evt["top_offers_count"] == 3
        assert stream_evt["cache_layer"] == "l2"
        assert stream_evt["cache_hit"] is True
        assert stream_evt["cache_hit_type"] == "l2"
        assert stream_evt["cached_input_tokens"] == 120
        assert stream_evt["reasoning_tokens"] == 10
        assert "l2_lookup" in stream_evt["stage_latencies_ms"]
        assert stream_evt["app_env"] == "staging"
        assert stream_evt["release"] == "0.1.0-rc3"

        search_evt = next(
            e
            for e in events
            if e.get("event") == "direct_search_completed"
            and e.get("request_id") == "req-s2-search-1"
        )
        assert search_evt["endpoint"] == "search"
        assert search_evt["country"] == "AE"
        assert search_evt["store"] == "both"
        assert search_evt["language"] == "en"
        assert search_evt["source_mode"] == "seed"
        assert search_evt["cache_hit"] is False
        assert search_evt["cache_hit_type"] == "none"
        assert search_evt["returned_offers_count"] == 3
        assert search_evt["top_offers_count"] == 3
        assert set(search_evt["stage_latencies_ms"].keys()) == {"catalog", "ranking"}
        assert search_evt["scoring_version"] == "1"
        assert search_evt["catalog_version"] == "v2026.12"
        assert search_evt["breaker_open"] is False
        assert search_evt["app_env"] == "staging"
        assert search_evt["release"] == "0.1.0-rc3"
        assert "Anker earbuds" not in json.dumps(search_evt)
    finally:
        logging.getLogger().handlers = [
            h
            for h in logging.getLogger().handlers
            if getattr(h, "_commerce_ai_managed", False) is not True
        ]
