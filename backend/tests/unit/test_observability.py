"""Offline unit tests for Feature 4.1 observability adapters, pricing, logging, and secrets."""

from __future__ import annotations

import base64
import io
import json
import logging
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
import structlog
from pydantic import SecretStr, ValidationError

from commerce_ai.adapters.observability import (
    DEFAULT_SERPER_COST_PER_CALL_USD,
    FALLBACK_MODEL_RATE,
    LangfuseTracer,
    NoOpTracer,
    bind_request_id,
    calculate_llm_call_cost,
    calculate_search_cost,
    calculate_turn_cost,
    clear_request_context,
    configure_logging,
    create_telemetry_tracer,
)
from commerce_ai.api.errors import scrub_error_text
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.models import (
    CatalogSourceMode,
    CountryCode,
    FeedbackRating,
    FeedbackRecord,
    LLMCallUsage,
    SearchIntent,
    SearchTraceRecord,
    StoreFilter,
    TurnAction,
    TurnStatus,
    TurnTraceRecord,
)
from commerce_ai.domain.ports import TelemetryTracer
from tests.conftest import get_src_imported_modules

BACKEND_DIR = Path(__file__).resolve().parents[2]


def _make_settings(**overrides: Any) -> AppSettings:
    defaults: dict[str, Any] = {
        "_env_file": None,
        "observability_mode": "auto",
        "langfuse_public_key": None,
        "langfuse_secret_key": None,
        "langfuse_host": "https://cloud.langfuse.com",
        "langfuse_timeout_seconds": 1.5,
        "log_json": True,
        "log_level": "INFO",
    }
    defaults.update(overrides)
    return AppSettings(**defaults)


def _sample_turn_trace(**overrides: Any) -> TurnTraceRecord:
    payload: dict[str, Any] = {
        "request_id": "req-obs-001",
        "session_id": "sess-obs-001",
        "user_input": "عايز سماعة أنكر في مصر",
        "action": TurnAction.SEARCH,
        "status": TurnStatus.OK,
        "language": "ar",
        "country": CountryCode.EG,
        "intent": SearchIntent(
            query="سماعة أنكر",
            country=CountryCode.EG,
            store=StoreFilter.BOTH,
            language="ar",
        ),
        "llm_calls": (
            LLMCallUsage(
                task_name="intent_extraction",
                provider="gemini",
                model="gemini-2.5-flash",
                input_tokens=450,
                output_tokens=60,
                latency_ms=120.5,
            ),
            LLMCallUsage(
                task_name="offer_explanation",
                provider="gemini",
                model="gemini-2.5-flash",
                input_tokens=650,
                output_tokens=180,
                latency_ms=210.0,
            ),
        ),
        "catalog_called": True,
        "catalog_cache_hit": False,
        "catalog_source_mode": CatalogSourceMode.LIVE,
        "catalog_candidates_count": 8,
        "top_offers_count": 3,
        "filtered_accessories_count": 2,
        "filtered_outliers_count": 1,
        "used_rule_intent_fallback": False,
        "used_template_summary": False,
        "degraded_reason": None,
        "guardrail_reason_code": None,
        "latency_ms": 480.0,
    }
    payload.update(overrides)
    return TurnTraceRecord(**payload)


def test_tracer_protocol_factory_and_hexagonal_boundary() -> None:
    """T1.1 — TelemetryTracer protocol, factory selection, and strict INV-02 boundaries."""
    noop = NoOpTracer()
    assert isinstance(noop, TelemetryTracer)

    lf = LangfuseTracer(
        public_key=SecretStr("pk-lf-test-123"),
        secret_key=SecretStr("sk-lf-test-456"),
    )
    assert isinstance(lf, TelemetryTracer)

    # Unset keys or observability_mode="noop" always produce NoOpTracer.
    assert isinstance(create_telemetry_tracer(_make_settings()), NoOpTracer)
    assert isinstance(
        create_telemetry_tracer(_make_settings(langfuse_public_key=SecretStr("pk-lf-only"))),
        NoOpTracer,
    )
    assert isinstance(
        create_telemetry_tracer(
            _make_settings(
                observability_mode="noop",
                langfuse_public_key=SecretStr("pk-lf-123"),
                langfuse_secret_key=SecretStr("sk-lf-456"),
            )
        ),
        NoOpTracer,
    )
    assert isinstance(
        create_telemetry_tracer(_make_settings(observability_mode="langfuse")),
        NoOpTracer,
    )

    # Both keys present with auto or langfuse -> LangfuseTracer.
    for mode in ("auto", "langfuse"):
        created = create_telemetry_tracer(
            _make_settings(
                observability_mode=mode,
                langfuse_public_key=SecretStr("pk-lf-123"),
                langfuse_secret_key=SecretStr("sk-lf-456"),
            )
        )
        assert isinstance(created, LangfuseTracer)

    # Hexagonal AST boundary: domain/ and agent/ never import structlog, httpx, or adapters.
    forbidden = {
        "structlog",
        "httpx",
        "langfuse",
        "redis",
        "sqlalchemy",
        "fastapi",
        "boto3",
        "serper",
        "openai",
        "groq",
        "google",
        "litellm",
    }
    for subpkg in ("config", "domain", "agent"):
        pkg_dir = BACKEND_DIR / "src" / "commerce_ai" / subpkg
        for py_file in pkg_dir.rglob("*.py"):
            for mod in get_src_imported_modules(py_file):
                top = mod.split(".")[0]
                assert top not in forbidden, f"{py_file} imports {mod}"
                assert not mod.startswith("commerce_ai.adapters")


def test_deterministic_decimal_cost_accounting() -> None:
    """T1.2 — Exact Decimal USD math for primary, fallback, fake, unknown, and Serper calls."""
    gemini_calls = (
        LLMCallUsage(
            task_name="intent_extraction",
            provider="gemini",
            model="gemini-2.5-flash",
            input_tokens=450,
            output_tokens=60,
        ),
        LLMCallUsage(
            task_name="offer_explanation",
            provider="gemini",
            model="gemini/gemini-2.5-flash",
            input_tokens=650,
            output_tokens=180,
        ),
    )
    live_cost = calculate_turn_cost(
        gemini_calls,
        catalog_called=True,
        catalog_source_mode=CatalogSourceMode.LIVE,
        catalog_cache_hit=False,
    )
    # 1100 * 0.30/1M = 0.00033 ; 240 * 2.50/1M = 0.00060 ; Serper = 0.0010 -> 0.00193
    assert live_cost.llm_input_cost_usd == Decimal("0.00033")
    assert live_cost.llm_output_cost_usd == Decimal("0.0006")
    assert live_cost.llm_total_cost_usd == Decimal("0.00093")
    assert live_cost.catalog_search_cost_usd == DEFAULT_SERPER_COST_PER_CALL_USD
    assert live_cost.total_cost_usd == Decimal("0.00193")
    assert live_cost.total_cost_usd <= Decimal("0.002")
    assert live_cost.pricing_fallback is False
    assert len(live_cost.per_call_costs_usd) == 2

    # Cache hit or SEED catalog incurs $0 search cost.
    cached_cost = calculate_turn_cost(
        gemini_calls[:1],
        catalog_called=True,
        catalog_source_mode=CatalogSourceMode.LIVE,
        catalog_cache_hit=True,
    )
    assert cached_cost.catalog_search_cost_usd == Decimal("0")

    seed_cost = calculate_turn_cost(
        gemini_calls,
        catalog_called=True,
        catalog_source_mode=CatalogSourceMode.SEED,
        catalog_cache_hit=False,
    )
    assert seed_cost.catalog_search_cost_usd == Decimal("0")

    # Groq & OpenAI mini exact rates.
    groq_cost = calculate_turn_cost(
        (
            LLMCallUsage(
                task_name="intent_extraction",
                provider="groq",
                model="llama-3.3-70b-versatile",
                input_tokens=1000,
                output_tokens=200,
            ),
        ),
        catalog_called=False,
        catalog_source_mode=None,
        catalog_cache_hit=False,
    )
    assert groq_cost.llm_input_cost_usd == Decimal("0.00059")
    assert groq_cost.llm_output_cost_usd == Decimal("0.000158")
    assert groq_cost.total_cost_usd == Decimal("0.000748")
    assert groq_cost.pricing_fallback is False

    openai_cost = calculate_turn_cost(
        (
            LLMCallUsage(
                task_name="offer_explanation",
                provider="openai",
                model="gpt-4o-mini",
                input_tokens=1000,
                output_tokens=500,
            ),
        ),
        catalog_called=False,
        catalog_source_mode=None,
        catalog_cache_hit=False,
    )
    assert openai_cost.llm_input_cost_usd == Decimal("0.00015")
    assert openai_cost.llm_output_cost_usd == Decimal("0.0003")
    assert openai_cost.total_cost_usd == Decimal("0.00045")
    assert openai_cost.pricing_fallback is False

    # Fake LLM -> $0.00
    fake_cost = calculate_turn_cost(
        (
            LLMCallUsage(
                task_name="intent_extraction",
                provider="fake",
                model="fake/deterministic",
                input_tokens=50,
                output_tokens=20,
            ),
        ),
        catalog_called=True,
        catalog_source_mode=CatalogSourceMode.SEED,
        catalog_cache_hit=False,
    )
    assert fake_cost.total_cost_usd == Decimal("0")
    assert fake_cost.pricing_fallback is False

    # Unknown model -> Tier-1 fallback rate + pricing_fallback=True
    unknown_cost = calculate_turn_cost(
        (
            LLMCallUsage(
                task_name="intent_extraction",
                provider="custom",
                model="unknown-model-v9",
                input_tokens=1000,
                output_tokens=1000,
            ),
        ),
        catalog_called=False,
        catalog_source_mode=None,
        catalog_cache_hit=False,
    )
    expected_unknown = (
        Decimal("1000") * FALLBACK_MODEL_RATE.input_usd_per_1m
        + Decimal("1000") * FALLBACK_MODEL_RATE.output_usd_per_1m
    ) / Decimal("1000000")
    assert unknown_cost.total_cost_usd == expected_unknown
    assert unknown_cost.pricing_fallback is True

    # Direct search cost
    assert (
        calculate_search_cost(
            source_mode=CatalogSourceMode.LIVE,
            cache_hit=False,
        ).total_cost_usd
        == DEFAULT_SERPER_COST_PER_CALL_USD
    )
    assert calculate_search_cost(
        source_mode=CatalogSourceMode.LIVE,
        cache_hit=True,
    ).total_cost_usd == Decimal("0")
    assert calculate_search_cost(
        source_mode=CatalogSourceMode.SEED,
        cache_hit=False,
    ).total_cost_usd == Decimal("0")


async def test_langfuse_tracer_ingestion_payload_and_refused_redaction() -> None:
    """T1.3 — LangfuseTracer posts Basic Auth batch ingestion events and redacts REFUSED input."""
    captured_requests: list[tuple[httpx.Request, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured_requests.append((request, body))
        return httpx.Response(207, json={"successes": [{"id": "1"}], "errors": []})

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    tracer = LangfuseTracer(
        public_key=SecretStr("pk-lf-pub-999"),
        secret_key=SecretStr("sk-lf-sec-888"),
        host="https://langfuse.internal:8443/",
        timeout_seconds=1.5,
        http_client=http_client,
    )

    try:
        turn_trace = _sample_turn_trace()
        await tracer.record_chat_turn(turn_trace)
        await tracer.flush()

        assert len(captured_requests) == 1
        req, payload = captured_requests[0]
        assert str(req.url) == "https://langfuse.internal:8443/api/public/ingestion"
        expected_auth = base64.b64encode(b"pk-lf-pub-999:sk-lf-sec-888").decode("ascii")
        assert req.headers["authorization"] == f"Basic {expected_auth}"

        events = payload["batch"]
        event_types = [evt["type"] for evt in events]
        assert event_types == [
            "trace-create",
            "generation-create",
            "generation-create",
            "span-create",
        ]
        trace_evt = events[0]["body"]
        assert trace_evt["id"] == "req-obs-001"
        assert trace_evt["sessionId"] != "sess-obs-001"
        assert len(trace_evt["sessionId"]) == 32
        assert all(ch in "0123456789abcdef" for ch in trace_evt["sessionId"])
        assert trace_evt["metadata"]["cost_usd"] == pytest.approx(0.00193)

        gen0 = events[1]["body"]
        assert gen0["traceId"] == "req-obs-001"
        assert gen0["name"] == "intent_extraction"
        assert gen0["usage"]["input"] == 450
        assert gen0["usage"]["cached_input_tokens"] == 0
        assert gen0["usage"]["reasoning_tokens"] == 0
        assert gen0["usage"]["output"] == 60
        assert gen0["usageDetails"]["cached_input_tokens"] == 0
        assert gen0["usageDetails"]["reasoning_tokens"] == 0
        assert gen0["costDetails"]["total"] > 0

        # REFUSED turn redacts raw PII input even if passed directly to LangfuseTracer.
        refused_trace = _sample_turn_trace(
            request_id="req-obs-refused",
            user_input="my visa card is 4111111111111111 and sk-lf-sec-888",
            action=TurnAction.REFUSE,
            status=TurnStatus.REFUSED,
            intent=None,
            llm_calls=(),
            catalog_called=False,
            catalog_source_mode=None,
            top_offers_count=0,
            guardrail_reason_code="sensitive_pii_payment",
        )
        await tracer.record_chat_turn(refused_trace)
        await tracer.flush()
        _, refused_payload = captured_requests[1]
        refused_body = refused_payload["batch"][0]["body"]
        assert refused_body["input"]["message"] == "[REDACTED_REFUSED_INPUT]"
        assert "4111111111111111" not in json.dumps(refused_payload)
        assert "sk-lf-sec-888" not in json.dumps(refused_payload)

        # Direct search trace
        search_trace = SearchTraceRecord(
            request_id="req-search-01",
            intent=SearchIntent(query="Anker earbuds", country=CountryCode.SA, language="en"),
            source_mode=CatalogSourceMode.LIVE,
            cache_hit=False,
            total_candidates=10,
            returned_offers_count=3,
            filtered_accessories_count=2,
            filtered_outliers_count=0,
            degraded_fewer_than_k=False,
            latency_ms=85.2,
        )
        await tracer.record_direct_search(search_trace)
        await tracer.flush()
        _, search_payload = captured_requests[2]
        assert [e["type"] for e in search_payload["batch"]] == ["trace-create", "span-create"]
        assert search_payload["batch"][0]["body"]["metadata"]["cost_usd"] == pytest.approx(0.0010)
    finally:
        await tracer.aclose()
        # Caller-injected http_client stays open until caller closes it.
        assert not http_client.is_closed
        await http_client.aclose()


def test_structlog_json_and_secret_scrubbing_and_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T1.4 — structlog JSON lines, request_id contextvars, secret scrubbing, AppSettings."""
    settings = _make_settings(
        serper_api_key=SecretStr("serper-raw-secret-123"),
        gemini_api_key=SecretStr("AIzaTestGeminiSecretKey999"),
        groq_api_key=SecretStr("gsk_TestGroqSecretKey888"),
        openai_api_key=SecretStr("sk-TestOpenAISecretKey777"),
        langfuse_public_key=SecretStr("pk-lf-secret-pub-111"),
        langfuse_secret_key=SecretStr("sk-lf-secret-priv-222"),
        redis_url="redis://:redispass123@redis:6379/0",
        database_url="postgresql+asyncpg://user:dbpass456@db:5432/commerce_ai",
        log_json=True,
    )

    # AppSettings validation & masking
    summary = settings.safe_summary()
    assert summary["observability_mode"] == "auto"
    assert summary["langfuse_public_key"] == "***"
    assert summary["langfuse_secret_key"] == "***"
    assert summary["langfuse_host"] == "https://cloud.langfuse.com"
    assert summary["langfuse_timeout_seconds"] == 1.5
    assert summary["log_json"] is True
    for raw_secret in (
        "pk-lf-secret-pub-111",
        "sk-lf-secret-priv-222",
        "AIzaTestGeminiSecretKey999",
        "gsk_TestGroqSecretKey888",
        "sk-TestOpenAISecretKey777",
        "serper-raw-secret-123",
    ):
        assert raw_secret not in repr(settings)
        assert raw_secret not in str(settings)
        assert raw_secret not in settings.model_dump_json()
        assert raw_secret not in scrub_error_text(f"err {raw_secret}", settings=settings)

    # Invalid settings rejected
    with pytest.raises(ValidationError):
        AppSettings(_env_file=None, observability_mode="invalid")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        AppSettings(_env_file=None, langfuse_timeout_seconds=0.0)
    with pytest.raises(ValidationError):
        AppSettings(_env_file=None, langfuse_host="ftp://bad.host")
    with pytest.raises(ValidationError):
        AppSettings(_env_file=None, langfuse_host="https://user:pass@cloud.langfuse.com")
    with pytest.raises(ValidationError):
        AppSettings(_env_file=None, langfuse_host="   ")

    # Inline comment & trailing slash trimming
    monkeypatch.setenv("LANGFUSE_HOST", "https://eu.cloud.langfuse.com/  # eu region")
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "  # empty comment")
    monkeypatch.setenv("LOG_JSON", "false  # console mode")
    env_loaded = AppSettings(_env_file=None)
    assert env_loaded.langfuse_host == "https://eu.cloud.langfuse.com"
    assert env_loaded.langfuse_public_key is None
    assert env_loaded.log_json is False

    # structlog JSON output with request_id and secret scrubbing
    stream = io.StringIO()
    configure_logging(settings, stream=stream)
    try:
        clear_request_context()
        bind_request_id("req-json-777")
        slogger = structlog.get_logger("commerce_ai.test")
        slogger.info(
            "turn_completed",
            api_key="raw-kw-secret",
            detail=(
                "failed AIzaAnotherKey1234567 sk-AnotherOpenAI123 "
                "gsk_AnotherGroq123456 pk-lf-abc123 sk-lf-xyz789 "
                "redis://:redispass123@redis:6379/0"
            ),
        )
        clear_request_context()
    finally:
        # Reset root handler cleanly to avoid holding closed StringIO across later tests.
        logging.getLogger().handlers = [
            h
            for h in logging.getLogger().handlers
            if getattr(h, "_commerce_ai_managed", False) is not True
        ]

    lines = [line for line in stream.getvalue().strip().splitlines() if line.strip()]
    assert len(lines) == 1
    parsed = json.loads(lines[0])
    assert parsed["event"] == "turn_completed"
    assert parsed["level"] == "info"
    assert parsed["request_id"] == "req-json-777"
    assert "timestamp" in parsed
    assert parsed["api_key"] == "***"
    for leaked in (
        "raw-kw-secret",
        "AIzaAnotherKey1234567",
        "sk-AnotherOpenAI123",
        "gsk_AnotherGroq123456",
        "pk-lf-abc123",
        "sk-lf-xyz789",
        "redispass123",
    ):
        assert leaked not in lines[0]


async def test_langfuse_outage_timeout_and_401_secret_scrubbing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """T3.1 & T3.2 — Langfuse network/500/401/malformed host degrade silently with scrubbed logs."""
    caplog.set_level(logging.WARNING)
    pub_key = "pk-lf-secretkey-111"
    sec_key = "sk-lf-secretkey-222"

    scenarios: list[httpx.MockTransport] = [
        httpx.MockTransport(
            lambda req: (_ for _ in ()).throw(
                httpx.ConnectTimeout(f"timeout reaching {req.url} with {sec_key}")
            )
        ),
        httpx.MockTransport(
            lambda req: (_ for _ in ()).throw(httpx.ConnectError(f"refused with {pub_key}"))
        ),
        httpx.MockTransport(
            lambda _req: httpx.Response(500, text=f"server error secret={sec_key}")
        ),
        httpx.MockTransport(
            lambda _req: httpx.Response(
                401,
                text=f"Unauthorized for {pub_key} and {sec_key}",
            )
        ),
    ]

    trace = _sample_turn_trace()
    for transport in scenarios:
        async with httpx.AsyncClient(transport=transport) as client:
            tracer = LangfuseTracer(
                public_key=SecretStr(pub_key),
                secret_key=SecretStr(sec_key),
                host="https://cloud.langfuse.com",
                http_client=client,
            )
            await tracer.record_chat_turn(trace)
            await tracer.flush()

    # Malformed host also degrades silently without raising.
    bad_host_tracer = LangfuseTracer(
        public_key=SecretStr(pub_key),
        secret_key=SecretStr(sec_key),
        host="not-a-valid-url",
    )
    await bad_host_tracer.record_chat_turn(trace)
    await bad_host_tracer.aclose()

    assert pub_key not in caplog.text
    assert sec_key not in caplog.text
    assert "Langfuse" in caplog.text


async def test_cached_input_token_pricing_discount_and_langfuse_usage() -> None:
    """T1.9 — Discounted cached_input_tokens pricing and Langfuse generation usage field."""
    # Gemini 2.5 Flash GA: 1000 input (800 cached @ $0.075/1M + 200 uncached @ $0.30/1M) + 100 out
    gem_usage = LLMCallUsage(
        task_name="intent_extraction",
        provider="gemini",
        model="gemini/gemini-2.5-flash",
        input_tokens=1000,
        cached_input_tokens=800,
        output_tokens=100,
    )
    in_cost, out_cost, total_cost, is_fallback = calculate_llm_call_cost(gem_usage)
    # 200*0.30 + 800*0.075 = 60 + 60 = 120 -> 0.000120; output = 100*2.50/1M = 0.000250
    assert in_cost == Decimal("0.00012")
    assert out_cost == Decimal("0.00025")
    assert total_cost == Decimal("0.00037")
    assert is_fallback is False

    # OpenAI gpt-4o-mini: 1000 input (600 cached @ $0.075/1M + 400 @ $0.15/1M) = 0.000105
    oai_usage = LLMCallUsage(
        task_name="offer_explanation",
        provider="openai",
        model="gpt-4o-mini",
        input_tokens=1000,
        cached_input_tokens=600,
        output_tokens=0,
    )
    oai_in, _, _, oai_fb = calculate_llm_call_cost(oai_usage)
    assert oai_in == Decimal("0.000105")
    assert oai_fb is False

    # Groq (cached_input_usd_per_1m=None) falls back conservatively to full input_usd_per_1m.
    groq_usage = LLMCallUsage(
        task_name="intent_extraction",
        provider="groq",
        model="llama-3.3-70b-versatile",
        input_tokens=1000,
        cached_input_tokens=900,
        output_tokens=0,
    )
    groq_in, _, _, groq_fb = calculate_llm_call_cost(groq_usage)
    assert groq_in == Decimal("0.00059")
    assert groq_fb is False

    # Clamping: cached_input_tokens > input_tokens cannot go negative or exceed standard rate.
    clamped_usage = LLMCallUsage(
        task_name="intent_extraction",
        provider="gemini",
        model="gemini/gemini-2.5-flash",
        input_tokens=200,
        cached_input_tokens=999,
        output_tokens=0,
    )
    clamped_in, _, _, _ = calculate_llm_call_cost(clamped_usage)
    assert clamped_in == Decimal("0.000015")
    assert clamped_in >= Decimal("0")

    # Unknown model with cached tokens uses conservative fallback rate and flags pricing_fallback.
    unknown_usage = LLMCallUsage(
        task_name="intent_extraction",
        provider="custom",
        model="unknown-v1",
        input_tokens=1000,
        cached_input_tokens=500,
        output_tokens=0,
    )
    unk_in, _, _, unk_fb = calculate_llm_call_cost(unknown_usage)
    assert unk_in == Decimal("0.0006")
    assert unk_fb is True

    # Langfuse records nonzero cached_input_tokens cleanly on generation-create.
    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"status": "ok"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as hc:
        tracer = LangfuseTracer(
            public_key=SecretStr("pk-lf-pub-1"),
            secret_key=SecretStr("sk-lf-sec-2"),
            host="https://cloud.langfuse.com",
            http_client=hc,
        )
        await tracer.record_chat_turn(
            _sample_turn_trace(
                llm_calls=(gem_usage,),
                cache_layer="miss",
                prompt_version="1",
                scoring_version="1",
                catalog_version="2026-06",
            )
        )
        await tracer.flush()
    assert len(captured) == 1
    trace_meta = next(
        e["body"]["metadata"] for e in captured[0]["batch"] if e["type"] == "trace-create"
    )
    assert trace_meta["cache_layer"] == "miss"
    assert trace_meta["prompt_version"] == "1"
    assert trace_meta["scoring_version"] == "1"
    assert trace_meta["catalog_version"] == "2026-06"
    gen = next(e["body"] for e in captured[0]["batch"] if e["type"] == "generation-create")
    assert gen["usage"]["cached_input_tokens"] == 800
    assert gen["usage"]["input"] == 1000
    assert gen["costDetails"]["input"] == pytest.approx(0.00012)


async def test_langfuse_and_noop_record_feedback_score_create_and_outage(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """T1.5 & T3.4 — LangfuseTracer.record_feedback sends deterministic score-create & degrades."""
    noop = NoOpTracer()
    up_record = FeedbackRecord(
        request_id="req-fb-obs-1",
        session_hash="a" * 64,
        rating=FeedbackRating.UP,
    )
    down_record = FeedbackRecord(
        request_id="req-fb-obs-1",
        session_hash="a" * 64,
        rating=FeedbackRating.DOWN,
    )
    await noop.record_feedback(up_record)

    captured: list[dict[str, Any]] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(207, json={"successes": [{"id": "s1"}], "errors": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)) as hc:
        tracer = LangfuseTracer(
            public_key=SecretStr("pk-lf-fb-pub-111"),
            secret_key=SecretStr("sk-lf-fb-sec-222"),
            host="https://langfuse.test",
            http_client=hc,
        )
        await tracer.record_feedback(up_record)
        await tracer.record_feedback(down_record)
        await tracer.flush()

    assert len(captured) == 2
    batch_up = captured[0]["batch"]
    batch_down = captured[1]["batch"]
    assert len(batch_up) == 1
    assert len(batch_down) == 1
    assert batch_up[0]["type"] == "score-create"
    assert batch_down[0]["type"] == "score-create"

    body_up = batch_up[0]["body"]
    body_down = batch_down[0]["body"]
    assert body_up["traceId"] == "req-fb-obs-1"
    assert body_up["name"] == "user_feedback"
    assert body_up["value"] == 1
    assert body_down["value"] == 0
    # Latest rating overwrites via deterministic score id per request_id.
    assert body_up["id"] == body_down["id"]
    assert body_up["id"]

    serialized = json.dumps(captured)
    assert "pk-lf-fb-pub-111" not in serialized
    assert "sk-lf-fb-sec-222" not in serialized
    assert "a" * 64 not in serialized
    assert "comment" not in body_up

    # Outage (HTTP 500 or ConnectTimeout) must never raise and must scrub secrets in logs.
    caplog.set_level(logging.WARNING)
    caplog.clear()
    for transport in (
        httpx.MockTransport(lambda _r: httpx.Response(500, text="fail sk-lf-fb-sec-222")),
        httpx.MockTransport(
            lambda _r: (_ for _ in ()).throw(httpx.ConnectTimeout("timeout pk-lf-fb-pub-111"))
        ),
    ):
        async with httpx.AsyncClient(transport=transport) as fail_hc:
            fail_tracer = LangfuseTracer(
                public_key=SecretStr("pk-lf-fb-pub-111"),
                secret_key=SecretStr("sk-lf-fb-sec-222"),
                host="https://langfuse.test",
                http_client=fail_hc,
            )
            await fail_tracer.record_feedback(up_record)
            await fail_tracer.flush()

    assert "pk-lf-fb-pub-111" not in caplog.text
    assert "sk-lf-fb-sec-222" not in caplog.text


@pytest.mark.parametrize("log_json", [True, False])
def test_f05_post_traceback_redaction_structlog_and_uvicorn_and_json_escaped(
    log_json: bool,
) -> None:
    """INV-01 / F-05 — Scrub structlog & uvicorn.error tracebacks (JSON & console) & escaped."""
    synth_gemini = "AIzaSySYNTHETIC_DUMMY_KEY_00002"
    synth_serper = "SYNTH_OPAQUE_SERPER_KEY_444"
    synth_redis_pw = "SYNTH_REDIS_PASS_77"
    synth_json_secret = 'SYNTH_JSON_"QUOTE"_\\SLASH_SECRET_0123456789'
    json_escaped_secret = json.dumps(synth_json_secret)[1:-1]
    repr_escaped_secret = repr(synth_json_secret)[1:-1]

    settings = _make_settings(
        gemini_api_key=SecretStr(synth_gemini),
        serper_api_key=SecretStr(synth_serper),
        redis_url=f"redis://default:{synth_redis_pw}@redis.internal:6379/0",
        session_signing_secret=SecretStr(synth_json_secret),
        log_json=log_json,
    )

    stream = io.StringIO()
    configure_logging(settings, stream=stream)
    try:
        clear_request_context()
        slogger = structlog.get_logger("probe.structlog")
        uv_logger = logging.getLogger("uvicorn.error")

        # (b) structlog exc_info=True
        try:
            raise RuntimeError(
                f"upstream fail key={synth_gemini} opaque={synth_serper} "
                f"url=redis://default:{synth_redis_pw}@redis.internal:6379/0 "
                f"raw={synth_json_secret}"
            )
        except RuntimeError:
            slogger.error("structlog_exc_boom", exc_info=True)

        # (c) stdlib uvicorn.error logger.exception
        try:
            raise RuntimeError(
                f"asgi boom key={synth_gemini} opaque={synth_serper} "
                f"url=redis://default:{synth_redis_pw}@redis.internal:6379/0 "
                f"raw={synth_json_secret}"
            )
        except RuntimeError:
            uv_logger.exception("uvicorn_exc_boom")

        # (d) JSON-escaped and repr-escaped secret inside tracebacks
        try:
            raise RuntimeError(f"echoed json={json.dumps({'v': synth_json_secret})}")
        except RuntimeError:
            slogger.error("structlog_json_escaped_boom", exc_info=True)

        try:
            raise KeyError(synth_json_secret)
        except KeyError:
            uv_logger.exception("uvicorn_keyerror_boom")

        # Safety-net check: ProcessorFormatter.format scrubs even when scrub_processor is bypassed
        from commerce_ai.adapters.observability.logging import _ScrubbingProcessorFormatter

        managed_handlers = [
            h
            for h in logging.getLogger().handlers
            if getattr(h, "_commerce_ai_managed", False) is True
        ]
        assert len(managed_handlers) == 1
        assert isinstance(managed_handlers[0].formatter, _ScrubbingProcessorFormatter)
        safety_net_only = _ScrubbingProcessorFormatter(
            processors=[
                structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                structlog.processors.JSONRenderer(ensure_ascii=False)
                if log_json
                else structlog.dev.ConsoleRenderer(colors=False),
            ],
            settings=settings,
        )
        direct_record = logging.LogRecord(
            name="uvicorn.error",
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg=f"post-render raw={synth_json_secret} escaped={json_escaped_secret}",
            args=(),
            exc_info=None,
        )
        direct_rendered = safety_net_only.format(direct_record)
        assert synth_json_secret not in direct_rendered
        assert json_escaped_secret not in direct_rendered
        if log_json:
            parsed_direct = json.loads(direct_rendered)
            assert parsed_direct["event"] == "post-render raw=*** escaped=***"
    finally:
        clear_request_context()
        logging.getLogger().handlers = [
            h
            for h in logging.getLogger().handlers
            if getattr(h, "_commerce_ai_managed", False) is not True
        ]

    raw_output = stream.getvalue()
    assert raw_output.strip() != ""
    for forbidden_secret in (
        synth_gemini,
        synth_serper,
        synth_redis_pw,
        synth_json_secret,
        json_escaped_secret,
        repr_escaped_secret,
    ):
        assert forbidden_secret not in raw_output

    if log_json:
        parsed_lines = [
            json.loads(line) for line in raw_output.strip().splitlines() if line.strip()
        ]
        assert len(parsed_lines) == 4
        by_event = {entry["event"]: entry for entry in parsed_lines}
        assert "exception" in by_event["structlog_exc_boom"]
        assert "exc_info" not in by_event["structlog_exc_boom"]
        assert "exception" in by_event["uvicorn_exc_boom"]
        assert "exc_info" not in by_event["uvicorn_exc_boom"]
        assert "exception" in by_event["structlog_json_escaped_boom"]
        assert "exception" in by_event["uvicorn_keyerror_boom"]


async def test_f05_langfuse_error_body_scrubbed_before_300_char_slice(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """INV-01 / F-05 — Langfuse error body is scrubbed before slicing [:300]."""
    caplog.set_level(logging.WARNING)
    caplog.clear()

    opaque_serper = "SYNTH_BOUNDARY_SERPER_SECRET_1234567890"
    lf_secret = "sk-lf-boundary-secret-999999"
    settings = _make_settings(serper_api_key=SecretStr(opaque_serper))

    # Place each secret across the 300-char boundary (starts at index 290).
    body_opaque = ("a" * 290) + opaque_serper + " trailing"
    body_prefixed = ("b" * 292) + lf_secret + " trailing"

    for error_body in (body_opaque, body_prefixed):
        transport = httpx.MockTransport(lambda _req, b=error_body: httpx.Response(500, text=b))
        async with httpx.AsyncClient(transport=transport) as client:
            tracer = LangfuseTracer(
                public_key=SecretStr("pk-lf-pub-boundary"),
                secret_key=SecretStr(lf_secret),
                host="https://cloud.langfuse.com",
                http_client=client,
                settings=settings,
            )
            await tracer.record_chat_turn(_sample_turn_trace())
            await tracer.flush()

    assert opaque_serper not in caplog.text
    assert opaque_serper[:10] not in caplog.text
    assert lf_secret not in caplog.text
    assert lf_secret[:8] not in caplog.text


async def test_f05_graph_warning_logs_scrub_configured_non_prefixed_secrets(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """INV-01 / F-05 — graph.py passes settings=self._settings to _scrub_log_text."""
    from commerce_ai.agent.graph import ShoppingAssistantWorkflow
    from commerce_ai.domain.errors import CatalogProviderError, SessionStoreError
    from commerce_ai.domain.models import CatalogSearchResult, SessionState

    opaque_secret = "SYNTH_GRAPH_OPAQUE_SERPER_999"
    settings = AppSettings(
        _env_file=None,
        serper_api_key=SecretStr(opaque_secret),
        llm_mode="fake",
        catalog_mode="seed",
        response_cache_enabled=False,
    )

    class _FailingSessionRepo:
        async def get_session(self, session_id: str) -> SessionState | None:
            raise SessionStoreError(f"load failed near {opaque_secret}")

        async def save_session(self, state: SessionState, ttl_seconds: int = 86400) -> None:
            raise SessionStoreError(f"save failed near {opaque_secret}")

        async def delete_session(self, session_id: str) -> None:
            return None

    class _FailingCatalogProvider:
        async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
            raise CatalogProviderError(
                provider="serper",
                retriable=True,
                reason=f"upstream rejected {opaque_secret}",
            )

    workflow = ShoppingAssistantWorkflow(
        settings=settings,
        catalog_provider=_FailingCatalogProvider(),
        session_repository=_FailingSessionRepo(),
        llm_client=None,
        response_cache=None,
    )

    caplog.set_level(logging.WARNING)
    caplog.clear()
    result = await workflow.run_turn(
        message="عايز سماعة بلوتوث أنكر في مصر",
        session_id="sess-graph-scrub-1",
    )
    assert result.status == TurnStatus.DEGRADED
    assert opaque_secret not in caplog.text
    assert "Session load failed cleanly:" in caplog.text
    assert "Catalog provider failed" in caplog.text
    assert "Session save failed cleanly:" in caplog.text


@pytest.mark.parametrize("log_json", [True, False])
def test_f05_short_secrets_and_acl_redis_user_preserve_valid_json_and_metric_fields(
    log_json: bool,
) -> None:
    """INV-01 / F-05 — Short secrets ('true', '123', 'api'), 8-char key collisions, and
    plain Redis ACL user 'app' never corrupt JSON structure or CloudWatch metric fields."""
    settings = _make_settings(
        gemini_api_key=SecretStr("true"),
        groq_api_key=SecretStr("123"),
        openai_api_key=SecretStr("api"),
        serper_api_key=SecretStr("degraded"),
        database_url="postgresql+asyncpg://commerce:true@db.internal:5432/commerce_ai",
        redis_url="redis://app@redis.internal:6379/0",
        log_json=log_json,
    )

    stream = io.StringIO()
    configure_logging(settings, stream=stream)
    try:
        clear_request_context()
        slogger = structlog.get_logger("commerce_ai.turn")
        slogger.info(
            "chat_turn_completed",
            degraded=True,
            tokens_in=123,
            note="app api ok",
        )
        slogger.error(
            "spend_ledger_unavailable",
            degraded=True,
            tokens_in=123,
            detail="url=postgresql+asyncpg://commerce:true@db.internal:5432/commerce_ai "
            "password=true token=123",
        )
    finally:
        clear_request_context()
        logging.getLogger().handlers = [
            h
            for h in logging.getLogger().handlers
            if getattr(h, "_commerce_ai_managed", False) is not True
        ]

    raw_output = stream.getvalue()
    assert raw_output.strip() != ""
    if log_json:
        lines = [line for line in raw_output.strip().splitlines() if line.strip()]
        assert len(lines) == 2
        parsed = [json.loads(line) for line in lines]

        turn_evt = parsed[0]
        assert turn_evt["event"] == "chat_turn_completed"
        assert turn_evt["degraded"] is True
        assert turn_evt["tokens_in"] == 123
        assert turn_evt["note"] == "app api ok"

        ledger_evt = parsed[1]
        assert ledger_evt["event"] == "spend_ledger_unavailable"
        assert ledger_evt["degraded"] is True
        assert ledger_evt["tokens_in"] == 123
        assert "commerce:***@db.internal:5432/commerce_ai" in ledger_evt["detail"]
        assert "password=***" in ledger_evt["detail"]
        assert "token=***" in ledger_evt["detail"]
    else:
        assert "chat_turn_completed" in raw_output
        assert "spend_ledger_unavailable" in raw_output
        assert "app api ok" in raw_output
        assert "commerce:***@db.internal:5432/commerce_ai" in raw_output
        assert "password=***" in raw_output
        assert "token=***" in raw_output


async def test_f11_telemetry_hmac_key_derivation_anti_forgery_and_pii_masking() -> None:
    """INV-02 / INV-09 / F-11 — Pure stdlib telemetry HMAC, anti-forgery, & Langfuse PII mask."""
    import hashlib
    import hmac as hmac_mod
    from types import SimpleNamespace

    from commerce_ai.api.feedback import hash_session_id
    from commerce_ai.api.session_tokens import SessionTokenSigner
    from commerce_ai.domain.telemetry import (
        derive_telemetry_hmac_key,
        mask_telemetry_pii,
        pseudonymize_session_id,
        pseudonymize_session_id_for_settings,
    )

    # 1. Pure stdlib AST boundary: domain/telemetry.py imports zero third-party or commerce_ai mods.
    telemetry_file = BACKEND_DIR / "src" / "commerce_ai" / "domain" / "telemetry.py"
    allowed_stdlib = {"__future__", "hashlib", "hmac", "re", "secrets", "typing"}
    for mod in get_src_imported_modules(telemetry_file):
        assert mod.split(".")[0] in allowed_stdlib, mod

    # 2. Key derivation priority & domain separation (anti-forgery trap #7 P2).
    signing_secret = "unit-signing-secret-at-least-32-bytes!!"
    explicit_tel_key = "dedicated-telemetry-hmac-key-32-bytes!!"
    raw_sid = "0123456789abcdef0123456789abcdef"

    key_explicit = derive_telemetry_hmac_key(explicit_tel_key, signing_secret)
    assert key_explicit == explicit_tel_key.encode("utf-8")

    key_derived = derive_telemetry_hmac_key(None, signing_secret)
    expected_derived = hmac_mod.new(
        signing_secret.encode("utf-8"),
        b"commerce-ai:telemetry-key:v1",
        hashlib.sha256,
    ).digest()
    assert key_derived == expected_derived
    assert key_derived != signing_secret.encode("utf-8")

    # Ephemeral fallback is a 32-byte process-local random key (stable, never unsalted).
    key_ephemeral_1 = derive_telemetry_hmac_key(None, None)
    key_ephemeral_2 = derive_telemetry_hmac_key("   ", "   ")
    assert len(key_ephemeral_1) == 32
    assert key_ephemeral_1 == key_ephemeral_2

    # Pseudonym properties: 32 lowercase hex, != raw sid, != unsalted sha256, != bearer token sig.
    signer = SessionTokenSigner(signing_secret)
    token_sig = signer.sign(raw_sid).split(".")[2]
    token_raw_hmac_hex = hmac_mod.new(
        signing_secret.encode("utf-8"),
        f"v1.{raw_sid}".encode("ascii"),
        hashlib.sha256,
    ).hexdigest()
    unsalted_sha256 = hashlib.sha256(raw_sid.encode("utf-8")).hexdigest()

    for key in (key_explicit, key_derived, key_ephemeral_1):
        sid_hash = pseudonymize_session_id(raw_sid, key=key)
        assert len(sid_hash) == 32
        assert all(ch in "0123456789abcdef" for ch in sid_hash)
        assert sid_hash != raw_sid
        assert sid_hash != unsalted_sha256
        assert sid_hash != unsalted_sha256[:32]
        assert sid_hash != token_sig
        assert sid_hash != token_raw_hmac_hex[:32]

    # Settings with optional telemetry_hmac_key vs signing-secret fallback match hash_session_id.
    settings_with_tel_key = SimpleNamespace(
        telemetry_hmac_key=SecretStr(explicit_tel_key),
        session_signing_secret=SecretStr(signing_secret),
    )
    settings_signing_only = _make_settings(session_signing_secret=SecretStr(signing_secret))
    assert pseudonymize_session_id_for_settings(
        raw_sid, settings_with_tel_key
    ) == pseudonymize_session_id(raw_sid, key=key_explicit)
    assert hash_session_id(
        raw_sid, settings=settings_signing_only
    ) == pseudonymize_session_id_for_settings(raw_sid, settings_signing_only)

    # 3. PII masking: emails + EG/SA/AE/intl phones masked, product prices/specs/models preserved.
    masked_contacts = mask_telemetry_pii(
        "Email ahmed.ali+shop@gmail.com or user@sub.domain.eg; "
        "EG +20 10 1234 5678 / 01012345678 / 015-9876-5432 / ٠١٠١٢٣٤٥٦٧٨; "
        "SA +966 50 123 4567 / 0501234567; "
        "AE +971 52 987 6543 / 055-222-3333; "
        "US (415) 555-2671 and 00966 55 111 2222"
    )
    for leaked in (
        "ahmed.ali+shop@gmail.com",
        "user@sub.domain.eg",
        "1234 5678",
        "01012345678",
        "9876-5432",
        "٠١٠١٢٣٤٥٦٧٨",
        "123 4567",
        "0501234567",
        "987 6543",
        "222-3333",
        "555-2671",
        "111 2222",
    ):
        assert leaked not in masked_contacts
    assert masked_contacts.count("[REDACTED_EMAIL]") == 2
    assert masked_contacts.count("[REDACTED_PHONE]") >= 10
    # Idempotency check
    assert mask_telemetry_pii(masked_contacts) == masked_contacts

    safe_shopping_texts = (
        "iPhone 16 Pro Max 256GB under 5000 EGP",
        "Samsung Galaxy S24 Ultra 512GB 2500 SAR 1500 AED",
        "عايز باور بانك انكر 20000mAh بسعر أقل من 2500 جنيه",
        "Sony WH-1000XM5 Bluetooth 5.3 headphones 12999.00 EGP",
        "iPhone 16 256 5000 EGP",
    )
    for shopping_text in safe_shopping_texts:
        assert mask_telemetry_pii(shopping_text) == shopping_text

    # 4. LangfuseTracer exports keyed sessionId & masks chat + direct search PII.
    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(207, json={"successes": [{"id": "1"}], "errors": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as hc:
        tracer = LangfuseTracer(
            public_key=SecretStr("pk-lf-f11-pub"),
            secret_key=SecretStr("sk-lf-f11-sec"),
            host="https://cloud.langfuse.com",
            http_client=hc,
            settings=settings_signing_only,
        )
        await tracer.record_chat_turn(
            _sample_turn_trace(
                session_id=raw_sid,
                user_input=(
                    "عايز iPhone 16 Pro Max 256GB تحت 5000 EGP "
                    "وابعتلي على shopper@example.com أو 01012345678"
                ),
                intent=SearchIntent(
                    query="iPhone 16 Pro Max 256GB shopper@example.com +966 50 123 4567",
                    country=CountryCode.SA,
                    language="en",
                ),
            )
        )
        await tracer.record_direct_search(
            SearchTraceRecord(
                request_id="req-search-pii-1",
                intent=SearchIntent(
                    query="Anker earbuds 2500 SAR contact test@mail.ae +971 50 123 4567",
                    country=CountryCode.AE,
                    language="en",
                    exclude_keywords=("spam@bad.com", "case"),
                ),
                source_mode=CatalogSourceMode.SEED,
                cache_hit=False,
                total_candidates=3,
                returned_offers_count=3,
                latency_ms=10.0,
            )
        )
        await tracer.flush()

    assert len(captured) == 2
    chat_body = captured[0]["batch"][0]["body"]
    assert chat_body["sessionId"] == hash_session_id(raw_sid, settings=settings_signing_only)
    assert chat_body["sessionId"] != raw_sid
    assert "[REDACTED_EMAIL]" in chat_body["input"]["message"]
    assert "[REDACTED_PHONE]" in chat_body["input"]["message"]
    assert "iPhone 16 Pro Max 256GB" in chat_body["input"]["message"]
    assert "5000 EGP" in chat_body["input"]["message"]
    assert "shopper@example.com" not in json.dumps(captured[0])
    assert "01012345678" not in json.dumps(captured[0])
    assert "+966 50 123 4567" not in json.dumps(captured[0])
    assert "[REDACTED_EMAIL]" in chat_body["metadata"]["intent_query"]
    assert "[REDACTED_PHONE]" in chat_body["metadata"]["intent_query"]

    search_body = captured[1]["batch"][0]["body"]
    assert "test@mail.ae" not in json.dumps(captured[1])
    assert "+971 50 123 4567" not in json.dumps(captured[1])
    assert "spam@bad.com" not in json.dumps(captured[1])
    assert "[REDACTED_EMAIL]" in search_body["input"]["query"]
    assert "[REDACTED_PHONE]" in search_body["input"]["query"]
    assert "Anker earbuds 2500 SAR" in search_body["input"]["query"]
    assert "case" in search_body["input"]["exclude_keywords"]

    # 5. graph.py warning logs scrub raw session_id if a custom repo embeds it in an error.
    from commerce_ai.agent.graph import _scrub_log_text

    scrubbed_err = _scrub_log_text(
        f"session load failed for {raw_sid}",
        settings=settings_signing_only,
        session_id=raw_sid,
    )
    assert raw_sid not in scrubbed_err
    assert (
        f"session_hash={hash_session_id(raw_sid, settings=settings_signing_only)}" in scrubbed_err
    )


def test_pricing_fallback_used_emits_top_level_json_extra_and_scrubs_secrets() -> None:
    """F-09 & F-05 — ExtraAdder surfaces pricing_fallback_used extra fields AND scrubs secrets."""
    from commerce_ai.domain.pricing import resolve_model_rate

    hmac_secret = "super-secret-telemetry-hmac-key-9999!!"
    api_secret = "AIzaSecretFallbackLogTest12345"
    settings = _make_settings(
        log_json=True,
        telemetry_hmac_key=SecretStr(hmac_secret),
        gemini_api_key=SecretStr(api_secret),
    )
    log_stream = io.StringIO()
    configure_logging(settings, stream=log_stream)
    try:
        rate, is_fallback = resolve_model_rate("custom-vendor", "mystery-model-v9")
        assert is_fallback is True
        assert rate.input_usd_per_1m == Decimal("0.60")
        assert rate.output_usd_per_1m == Decimal("2.50")

        # Also prove stdlib extra fields still pass through secret scrubbing (F-05 invariant).
        logging.getLogger("commerce_ai.test.extra").warning(
            "extra_secret_check",
            extra={
                "api_key": "raw-api-key-should-be-masked",
                "telemetry_hmac_key": hmac_secret,
                "detail": f"leaked {api_secret} and Bearer gsk_SecretToken1234567890",
                "provider": "custom-vendor",
            },
        )
    finally:
        root_logger = logging.getLogger()
        root_logger.handlers = [
            h for h in root_logger.handlers if getattr(h, "_commerce_ai_managed", False) is not True
        ]

    raw_output = log_stream.getvalue()
    assert hmac_secret not in raw_output
    assert api_secret not in raw_output
    assert "raw-api-key-should-be-masked" not in raw_output
    assert "gsk_SecretToken1234567890" not in raw_output

    records = [json.loads(line) for line in raw_output.splitlines() if line.strip()]
    fallback_rec = next(r for r in records if r.get("event") == "pricing_fallback_used")
    assert fallback_rec["provider"] == "custom-vendor"
    assert fallback_rec["model"] == "mystery-model-v9"
    assert fallback_rec["fallback_input_usd"] == "0.60"
    assert fallback_rec["fallback_output_usd"] == "2.50"

    scrub_rec = next(r for r in records if r.get("event") == "extra_secret_check")
    assert scrub_rec["api_key"] == "***"
    assert scrub_rec["telemetry_hmac_key"] == "***"
    assert scrub_rec["provider"] == "custom-vendor"
    assert api_secret not in scrub_rec["detail"]
    assert "gsk_SecretToken1234567890" not in scrub_rec["detail"]


async def test_f49_f63_f83_langfuse_async_queue_breaker_sampling_and_factory_forwarding(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """F-49/F-63/F-83 — Non-blocking queue, overflow drop, breaker, sampling & factory wiring."""
    import asyncio
    import time

    from commerce_ai.domain.resilience import CircuitBreaker

    # 1. Factory forwards serper_cost_per_call_usd and langfuse_sample_rate (F-83, F-63).
    factory_settings = _make_settings(
        observability_mode="langfuse",
        langfuse_public_key=SecretStr("pk-lf-fac-1"),
        langfuse_secret_key=SecretStr("sk-lf-fac-2"),
        serper_cost_per_call_usd=Decimal("0.0015"),
        langfuse_sample_rate=0.25,
        app_env="staging",
        app_release="0.1.0-rc3-test",
        session_signing_secret=SecretStr("factory-staging-secret-32-bytes-long!!"),
    )
    created = create_telemetry_tracer(factory_settings)
    assert isinstance(created, LangfuseTracer)
    assert created.serper_cost_per_call_usd == Decimal("0.0015")
    assert created.sample_rate == pytest.approx(0.25)
    await created.aclose()

    # 2. Hot-path record_chat_turn returns immediately (< 50ms) even with slow transport (F-49).
    release_http = asyncio.Event()
    delivered: list[dict[str, Any]] = []

    class _SlowTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            await release_http.wait()
            delivered.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"ok": True})

    async with httpx.AsyncClient(transport=_SlowTransport()) as slow_http:
        tracer = LangfuseTracer(
            public_key=SecretStr("pk-lf-slow"),
            secret_key=SecretStr("sk-lf-slow"),
            host="https://langfuse.test",
            timeout_seconds=1.5,
            sample_rate=1.0,
            queue_maxsize=2,
            http_client=slow_http,
            settings=factory_settings,
        )
        t0 = time.perf_counter()
        await tracer.record_chat_turn(_sample_turn_trace(request_id="req-slow-1"))
        hot_path_ms = (time.perf_counter() - t0) * 1000.0
        assert hot_path_ms < 50.0

        # Let worker pick up req-slow-1 and block on release_http, then fill queue (maxsize=2)
        # and verify newest batch drops cleanly with warning counter on overflow.
        await asyncio.sleep(0)
        caplog.set_level(logging.WARNING)
        caplog.clear()
        await tracer.record_chat_turn(_sample_turn_trace(request_id="req-slow-2"))
        await tracer.record_chat_turn(_sample_turn_trace(request_id="req-slow-3"))
        await tracer.record_chat_turn(_sample_turn_trace(request_id="req-slow-4-drop"))
        assert tracer.dropped_count == 1
        assert "queue full" in caplog.text.lower()

        release_http.set()
        assert await tracer.flush(timeout_seconds=2.0) is True
        assert len(delivered) == 3
        await tracer.aclose()

    # 3. CircuitBreaker protects Langfuse worker from repeatedly hammering a broken endpoint.
    attempts = 0

    def _always_500(_req: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(500, text="langfuse down")

    breaker = CircuitBreaker("langfuse", consecutive_failures=2, open_seconds=60.0)
    async with httpx.AsyncClient(transport=httpx.MockTransport(_always_500)) as fail_http:
        cb_tracer = LangfuseTracer(
            public_key=SecretStr("pk-lf-cb"),
            secret_key=SecretStr("sk-lf-cb"),
            host="https://langfuse.test",
            circuit_breaker=breaker,
            http_client=fail_http,
        )
        for idx in range(5):
            await cb_tracer.record_chat_turn(_sample_turn_trace(request_id=f"req-cb-{idx}"))
        await cb_tracer.flush(timeout_seconds=2.0)
        assert breaker.snapshot() == "open"
        assert attempts == 2
        assert cb_tracer.breaker_skipped_count == 3
        await cb_tracer.aclose()

    # 4. Deterministic sampling (F-63): 0.0 skips normal turns, ALWAYS traces errors/degraded/fb.
    sampled_batches: list[dict[str, Any]] = []

    def _capture_handler(req: httpx.Request) -> httpx.Response:
        sampled_batches.append(json.loads(req.content.decode("utf-8")))
        return httpx.Response(200, json={"ok": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_capture_handler)) as samp_http:
        zero_rate_tracer = LangfuseTracer(
            public_key=SecretStr("pk-lf-s0"),
            secret_key=SecretStr("sk-lf-s0"),
            host="https://langfuse.test",
            sample_rate=0.0,
            http_client=samp_http,
        )
        await zero_rate_tracer.record_chat_turn(_sample_turn_trace(request_id="req-normal-skip"))
        assert zero_rate_tracer.sampled_out_count == 1
        # Degraded turn, refused turn, and feedback MUST always be traced at 1.0!
        await zero_rate_tracer.record_chat_turn(
            _sample_turn_trace(
                request_id="req-degraded-keep",
                degraded_reason="llm_provider_error:groq",
            )
        )
        await zero_rate_tracer.record_feedback(
            FeedbackRecord(
                request_id="req-degraded-keep",
                session_hash="a" * 32,
                rating=FeedbackRating.UP,
            )
        )
        await zero_rate_tracer.flush(timeout_seconds=2.0)
        assert len(sampled_batches) == 2
        await zero_rate_tracer.aclose()


async def test_f46_f73_f78_f79_f80_f81_langfuse_full_telemetry_207_and_httpx_silencing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """F-46/73/78/79/80/81 — Spans, usageDetails/reasoning, env/release, 207 errors, httpx log."""
    from commerce_ai.domain.models import IntentScope

    captured: list[dict[str, Any]] = []
    sec_key = "sk-lf-207-secret-999"

    def _multistatus_handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            207,
            json={
                "successes": [{"id": "ok-1"}],
                "errors": [{"id": "bad-1", "status": 400, "message": f"bad field {sec_key}"}],
            },
        )

    settings = _make_settings(
        app_env="staging",
        app_release="0.1.0-rc3",
        catalog_version="v2026.12",
        session_signing_secret=SecretStr("staging-telemetry-secret-32-bytes!!"),
    )
    caplog.set_level(logging.WARNING)
    caplog.clear()

    async with httpx.AsyncClient(transport=httpx.MockTransport(_multistatus_handler)) as hc:
        tracer = LangfuseTracer(
            public_key=SecretStr("pk-lf-full"),
            secret_key=SecretStr(sec_key),
            host="https://langfuse.test",
            http_client=hc,
            settings=settings,
        )
        trace = _sample_turn_trace(
            request_id="req-full-tel-1",
            scope=IntentScope.SHOPPING,
            tier_used="tier1",
            llm_calls=(
                LLMCallUsage(
                    task_name="intent_extraction",
                    provider="groq",
                    model="openai/gpt-oss-20b",
                    input_tokens=500,
                    cached_input_tokens=100,
                    output_tokens=120,
                    reasoning_tokens=35,
                    latency_ms=45.0,
                ),
                LLMCallUsage(
                    task_name="offer_explanation",
                    provider="gemini",
                    model="gemini-2.5-flash-lite",
                    input_tokens=600,
                    cached_input_tokens=200,
                    output_tokens=150,
                    reasoning_tokens=15,
                    latency_ms=65.0,
                ),
            ),
            cached_input_tokens=300,
            reasoning_tokens=50,
            breaker_states={"gemini": "closed", "groq": "closed", "serper": "closed"},
            stage_latencies_ms={
                "session_load": 2.1,
                "intent_llm": 45.2,
                "l2_lookup": 1.4,
                "catalog": 32.8,
                "ranking": 1.9,
                "explain": 65.1,
                "session_save": 2.3,
            },
            stage_spans={
                "intent_llm": ("2026-12-22T12:00:00.000000Z", "2026-12-22T12:00:00.045000Z"),
                "catalog": ("2026-12-22T12:00:00.047000Z", "2026-12-22T12:00:00.080000Z"),
                "ranking": ("2026-12-22T12:00:00.080000Z", "2026-12-22T12:00:00.082000Z"),
                "explain": ("2026-12-22T12:00:00.082000Z", "2026-12-22T12:00:00.147000Z"),
            },
            top_offers_summary=(
                {
                    "rank": 1,
                    "offer_id": "eg-amazon-anker-r50i",
                    "title": "Anker Soundcore R50i",
                    "price": 1199.0,
                    "currency": "EGP",
                    "store": "amazon",
                    "rating": 4.6,
                    "review_count": 890,
                    "value_score": 91.5,
                },
            ),
            scoring_version="1",
            catalog_version="v2026.12",
            app_env="staging",
            app_release="0.1.0-rc3",
        )
        await tracer.record_chat_turn(trace)
        await tracer.record_direct_search(
            SearchTraceRecord(
                request_id="req-full-search-1",
                intent=SearchIntent(query="Anker earbuds", country=CountryCode.AE, language="en"),
                source_mode=CatalogSourceMode.LIVE,
                cache_hit=False,
                total_candidates=6,
                returned_offers_count=3,
                scoring_version="1",
                catalog_version="v2026.12",
                breaker_states={"serper": "closed"},
                latency_ms=42.5,
                app_env="staging",
                app_release="0.1.0-rc3",
            )
        )
        await tracer.flush(timeout_seconds=2.0)
        await tracer.aclose()

    assert len(captured) == 2
    chat_events = captured[0]["batch"]
    trace_body = chat_events[0]["body"]
    meta = trace_body["metadata"]
    assert trace_body["environment"] == "staging"
    assert trace_body["release"] == "0.1.0-rc3"
    assert "env:staging" in trace_body["tags"]
    assert "tier:tier1" in trace_body["tags"]
    assert "scope:shopping" in trace_body["tags"]
    assert meta["scope"] == "shopping"
    assert meta["tier_used"] == "tier1"
    assert meta["breaker_states"] == {"gemini": "closed", "groq": "closed", "serper": "closed"}
    assert meta["reasoning_tokens"] == 50
    assert meta["cached_input_tokens"] == 300
    assert meta["scoring_version"] == "1"
    assert meta["catalog_version"] == "v2026.12"
    assert meta["app_env"] == "staging"
    assert meta["release"] == "0.1.0-rc3"
    assert meta["intent"]["country"] == "EG"
    assert meta["intent"]["store"] == "both"
    assert len(meta["top_offers"]) == 1
    assert meta["top_offers"][0]["offer_id"] == "eg-amazon-anker-r50i"
    assert meta["stage_latencies_ms"]["catalog"] == pytest.approx(32.8)

    gen0 = chat_events[1]["body"]
    gen1 = chat_events[2]["body"]
    span = chat_events[3]["body"]
    assert gen0["startTime"] < gen0["endTime"]
    assert gen1["startTime"] < gen1["endTime"]
    assert gen0["endTime"] != gen1["endTime"]
    assert span["startTime"] < span["endTime"]
    assert gen0["usageDetails"] == {
        "input": 500,
        "output": 120,
        "total": 620,
        "cached_input_tokens": 100,
        "reasoning_tokens": 35,
    }
    assert gen1["usageDetails"]["reasoning_tokens"] == 15

    # Direct search trace includes versions, environment/release, and non-zero span duration.
    search_events = captured[1]["batch"]
    assert search_events[0]["body"]["environment"] == "staging"
    assert search_events[0]["body"]["release"] == "0.1.0-rc3"
    assert search_events[0]["body"]["metadata"]["scoring_version"] == "1"
    assert search_events[0]["body"]["metadata"]["catalog_version"] == "v2026.12"
    assert search_events[1]["body"]["startTime"] < search_events[1]["body"]["endTime"]

    # HTTP 207 partial errors logged as scrubbed WARNING (never swallowed, zero secret leak).
    assert "HTTP 207 reported 1 error(s)" in caplog.text
    assert sec_key not in caplog.text

    # F-81 & F-73: configure_logging silences httpx/httpcore to WARNING & injects app_env/release.
    log_stream = io.StringIO()
    configure_logging(settings, stream=log_stream)
    try:
        assert logging.getLogger("httpx").level == logging.WARNING
        assert logging.getLogger("httpcore").level == logging.WARNING
        logging.getLogger("httpx").info("noisy httpx info should not emit")
        structlog.get_logger("commerce_ai.probe").info("probe_env_release")
    finally:
        logging.getLogger().handlers = [
            h
            for h in logging.getLogger().handlers
            if getattr(h, "_commerce_ai_managed", False) is not True
        ]
    log_lines = [
        json.loads(line) for line in log_stream.getvalue().strip().splitlines() if line.strip()
    ]
    assert len(log_lines) == 1
    assert log_lines[0]["event"] == "probe_env_release"
    assert log_lines[0]["app_env"] == "staging"
    assert log_lines[0]["release"] == "0.1.0-rc3"
