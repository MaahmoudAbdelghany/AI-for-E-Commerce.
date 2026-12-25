"""Offline unit tests for GA pricing, fallback alerts, reasoning tokens, and credit metering."""

from __future__ import annotations

import ast
import io
import json
import logging
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from commerce_ai.adapters.observability.logging import configure_logging
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.errors import CatalogProviderError, LLMProviderError
from commerce_ai.domain.models import (
    CatalogSearchResult,
    CatalogSourceMode,
    CountryCode,
    CurrencyCode,
    LLMCallUsage,
    LLMResponse,
    ProductOffer,
    StoreId,
)
from commerce_ai.domain.pricing import (
    DEFAULT_MODEL_RATES,
    DEFAULT_SERPER_COST_PER_CALL_USD,
    FALLBACK_MODEL_RATE,
    calculate_llm_call_cost,
    calculate_search_cost,
    calculate_turn_cost,
    resolve_model_rate,
)

BACKEND_DIR = Path(__file__).resolve().parents[2]


def _sample_offer() -> ProductOffer:
    return ProductOffer(
        offer_id="eg-anker-1",
        title="Anker Soundcore Liberty 4 NC",
        price=Decimal("2499.00"),
        currency=CurrencyCode.EGP,
        store=StoreId.AMAZON,
        country=CountryCode.EG,
        url="https://www.amazon.eg/dp/B0PRICING1",
        rating=4.7,
        review_count=320,
    )


def test_ga_rate_card_entries_and_serper_default() -> None:
    """F-08, F-57, F-96 — GA Gemini 2.5 Flash/Lite, Groq gpt-oss-20b, and $0.0010 Serper default."""
    assert Decimal("0.0010") == DEFAULT_SERPER_COST_PER_CALL_USD

    flash_rate, flash_fb = resolve_model_rate("gemini", "gemini-2.5-flash")
    assert flash_fb is False
    assert flash_rate.input_usd_per_1m == Decimal("0.30")
    assert flash_rate.output_usd_per_1m == Decimal("2.50")
    assert flash_rate.cached_input_usd_per_1m == Decimal("0.075")

    lite_rate, lite_fb = resolve_model_rate("gemini", "gemini-2.5-flash-lite")
    assert lite_fb is False
    assert lite_rate.input_usd_per_1m == Decimal("0.10")
    assert lite_rate.output_usd_per_1m == Decimal("0.40")
    assert lite_rate.cached_input_usd_per_1m == Decimal("0.010")

    oss_rate, oss_fb = resolve_model_rate("groq", "openai/gpt-oss-20b")
    assert oss_fb is False
    assert oss_rate.input_usd_per_1m == Decimal("0.075")
    assert oss_rate.output_usd_per_1m == Decimal("0.30")
    assert oss_rate.cached_input_usd_per_1m is None

    # Prefixed form also resolves without fallback.
    oss_rate_prefixed, oss_prefixed_fb = resolve_model_rate("groq", "groq/openai/gpt-oss-20b")
    assert oss_prefixed_fb is False
    assert oss_rate_prefixed == oss_rate
    assert "groq/openai/gpt-oss-20b" in DEFAULT_MODEL_RATES


def test_pricing_fallback_emits_structured_json_warning_event(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """F-09/F-08 — Unknown model emits JSON event 'pricing_fallback_used' with context fields."""
    stream = io.StringIO()
    settings = AppSettings(_env_file=None, log_json=True, log_level="WARNING")
    configure_logging(settings, stream=stream)
    try:
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="commerce_ai.domain.pricing"):
            # Known models must NOT emit pricing_fallback_used.
            _, known_fb = resolve_model_rate("gemini", "gemini-2.5-flash")
            _, oss_fb = resolve_model_rate("groq", "openai/gpt-oss-20b")
            _, fake_fb = resolve_model_rate("fake", "fake/deterministic")
            assert known_fb is False
            assert oss_fb is False
            assert fake_fb is False
            assert stream.getvalue().strip() == ""

            # Unknown model emits structured warning matching CloudWatch MetricFilter.
            rate, is_fb = resolve_model_rate("custom-vendor", "mystery-reasoner-v1")
            assert rate == FALLBACK_MODEL_RATE
            assert is_fb is True
    finally:
        logging.getLogger().handlers = [
            h
            for h in logging.getLogger().handlers
            if getattr(h, "_commerce_ai_managed", False) is not True
        ]

    lines = [line for line in stream.getvalue().splitlines() if line.strip()]
    assert len(lines) == 1
    parsed = json.loads(lines[0])
    assert parsed["event"] == "pricing_fallback_used"
    assert parsed["level"] == "warning"
    assert parsed["logger"] == "commerce_ai.domain.pricing"

    fallback_records = [
        rec for rec in caplog.records if rec.getMessage() == "pricing_fallback_used"
    ]
    assert len(fallback_records) == 1
    rec = fallback_records[0]
    assert getattr(rec, "provider", None) == "custom-vendor"
    assert getattr(rec, "model", None) == "mystery-reasoner-v1"
    assert getattr(rec, "fallback_input_usd", None) == str(FALLBACK_MODEL_RATE.input_usd_per_1m)
    assert getattr(rec, "fallback_output_usd", None) == str(FALLBACK_MODEL_RATE.output_usd_per_1m)


def test_reasoning_tokens_are_informational_and_never_double_counted() -> None:
    """F-08 — output_tokens already includes reasoning/thinking tokens; never add twice."""
    # Gemini 2.5 Flash: 1000 input (400 cached @ $0.075 + 600 uncached @ $0.30) + 200 output
    # where 150 of those 200 output tokens are thoughtsTokenCount (informational reasoning_tokens).
    gem_usage = LLMCallUsage(
        task_name="intent_extraction",
        provider="gemini",
        model="gemini-2.5-flash",
        input_tokens=1000,
        cached_input_tokens=400,
        output_tokens=200,
        reasoning_tokens=150,
    )
    in_cost, out_cost, total_cost, is_fb = calculate_llm_call_cost(gem_usage)
    # Input: (600*0.30 + 400*0.075)/1M = (180 + 30)/1M = 0.000210
    # Output: 200*2.50/1M = 0.000500 (NOT 350*2.50/1M = 0.000875)
    assert in_cost == Decimal("0.00021")
    assert out_cost == Decimal("0.0005")
    assert total_cost == Decimal("0.00071")
    assert is_fb is False

    # Groq openai/gpt-oss-20b: 1000 input ($0.075/1M) + 250 completion_tokens ($0.30/1M)
    # with 180 reasoning_tokens already included inside completion_tokens.
    groq_usage = LLMCallUsage(
        task_name="intent_extraction",
        provider="groq",
        model="openai/gpt-oss-20b",
        input_tokens=1000,
        output_tokens=250,
        reasoning_tokens=180,
    )
    g_in, g_out, g_total, g_fb = calculate_llm_call_cost(groq_usage)
    assert g_in == Decimal("0.000075")
    assert g_out == Decimal("0.000075")
    assert g_total == Decimal("0.00015")
    assert g_fb is False

    # Gemini 2.5 Flash-Lite: 1000 cached input @ $0.010/1M = $0.000010.
    lite_usage = LLMCallUsage(
        task_name="intent_extraction",
        provider="gemini",
        model="gemini-2.5-flash-lite",
        input_tokens=1000,
        cached_input_tokens=1000,
        output_tokens=100,
    )
    l_in, l_out, l_total, l_fb = calculate_llm_call_cost(lite_usage)
    assert l_in == Decimal("0.00001")
    assert l_out == Decimal("0.00004")
    assert l_total == Decimal("0.00005")
    assert l_fb is False


def test_calculate_turn_and_search_cost_catalog_credits_contract() -> None:
    """F-08, F-57 — catalog_credits bills N * rate, 0 -> $0, and None preserves legacy behavior."""
    # Backward-compatible None path uses $0.0010 default on LIVE miss.
    legacy_live = calculate_search_cost(source_mode=CatalogSourceMode.LIVE, cache_hit=False)
    assert legacy_live.catalog_search_cost_usd == Decimal("0.0010")
    assert legacy_live.total_cost_usd == Decimal("0.0010")

    legacy_hit = calculate_search_cost(source_mode=CatalogSourceMode.LIVE, cache_hit=True)
    assert legacy_hit.total_cost_usd == Decimal("0")

    # Explicit multi-credit search (e.g. Serper credits=2 or retry accumulation).
    two_credits = calculate_search_cost(
        source_mode=CatalogSourceMode.LIVE,
        cache_hit=False,
        catalog_credits=2,
    )
    assert two_credits.catalog_search_cost_usd == Decimal("0.0020")
    assert two_credits.total_cost_usd == Decimal("0.0020")

    # Explicit 0 credits -> $0 even when cache_hit=False.
    zero_credits = calculate_search_cost(
        source_mode=CatalogSourceMode.LIVE,
        cache_hit=False,
        catalog_credits=0,
    )
    assert zero_credits.catalog_search_cost_usd == Decimal("0")
    assert zero_credits.total_cost_usd == Decimal("0")

    # Turn cost with explicit catalog_credits=3 on LIVE miss and failed Serper (source_mode=None).
    failed_serper_turn = calculate_turn_cost(
        (),
        catalog_called=True,
        catalog_source_mode=None,
        catalog_cache_hit=False,
        catalog_credits=2,
    )
    assert failed_serper_turn.catalog_search_cost_usd == Decimal("0.0020")
    assert failed_serper_turn.total_cost_usd == Decimal("0.0020")

    zero_credit_turn = calculate_turn_cost(
        (),
        catalog_called=True,
        catalog_source_mode=CatalogSourceMode.LIVE,
        catalog_cache_hit=False,
        catalog_credits=0,
    )
    assert zero_credit_turn.catalog_search_cost_usd == Decimal("0")

    seed_turn = calculate_turn_cost(
        (),
        catalog_called=True,
        catalog_source_mode=CatalogSourceMode.SEED,
        catalog_cache_hit=False,
        catalog_credits=0,
    )
    assert seed_turn.catalog_search_cost_usd == Decimal("0")


def test_domain_models_and_errors_metering_contracts() -> None:
    """F-08, F-57 — New optional metering fields validate cleanly and remain backward-compatible."""
    resp = LLMResponse(
        content="ok",
        provider="gemini",
        model="gemini-2.5-flash",
        input_tokens=100,
        output_tokens=60,
        reasoning_tokens=40,
    )
    assert resp.reasoning_tokens == 40

    with pytest.raises(ValidationError):
        LLMResponse(content="ok", provider="gemini", model="m", reasoning_tokens=-1)

    usage = LLMCallUsage(
        task_name="intent_extraction",
        provider="gemini",
        model="gemini-2.5-flash",
        input_tokens=100,
        output_tokens=60,
        reasoning_tokens=40,
    )
    assert usage.reasoning_tokens == 40
    with pytest.raises(ValidationError):
        LLMCallUsage(task_name="t", provider="gemini", model="m", reasoning_tokens=-1)

    offer = _sample_offer()
    live_default = CatalogSearchResult(offers=[offer], source_mode=CatalogSourceMode.LIVE)
    assert live_default.billable_credits == 1

    live_two = CatalogSearchResult(
        offers=[offer], source_mode=CatalogSourceMode.LIVE, billable_credits=2
    )
    assert live_two.billable_credits == 2

    # Cache hit and SEED normalize billable_credits to 0.
    live_hit = CatalogSearchResult(
        offers=[offer], source_mode=CatalogSourceMode.LIVE, cache_hit=True, billable_credits=3
    )
    assert live_hit.billable_credits == 0

    seed_res = CatalogSearchResult(offers=[offer], source_mode=CatalogSourceMode.SEED)
    assert seed_res.billable_credits == 0

    with pytest.raises(ValidationError):
        CatalogSearchResult(offers=[], source_mode=CatalogSourceMode.LIVE, billable_credits=-1)

    # Error classes stay backward-compatible and carry optional usage / billable_credits.
    plain_llm_err = LLMProviderError(provider="gemini", retriable=True, reason="timeout")
    assert plain_llm_err.usage is None

    billed_llm_err = LLMProviderError(
        provider="gemini",
        retriable=False,
        reason="empty text",
        usage=usage,
    )
    assert billed_llm_err.usage == usage

    plain_cat_err = CatalogProviderError(provider="serper", retriable=True, reason="503")
    assert plain_cat_err.billable_credits == 0

    billed_cat_err = CatalogProviderError(
        provider="serper",
        retriable=True,
        reason="503 after retry",
        billable_credits=2,
    )
    assert billed_cat_err.billable_credits == 2


def test_domain_pricing_models_errors_obey_inv02_no_vendor_imports() -> None:
    """INV-02 — domain pricing/models/errors remain free of structlog and vendor SDK imports."""
    forbidden = {"structlog", "httpx", "redis", "serper", "langfuse", "openai", "groq", "google"}
    for filename in ("pricing.py", "models.py", "errors.py"):
        path = BACKEND_DIR / "src" / "commerce_ai" / "domain" / filename
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in forbidden
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in forbidden


def test_openrouter_free_models_resolve_zero_cost_without_fallback() -> None:
    """OpenRouter :free models and openrouter/free bill $0 without pricing_fallback."""
    for free_model in (
        "openrouter/free",
        "nvidia/nemotron-3.5-super-vl:free",
        "google/gemma-4-26b-a4b-it:free",
    ):
        rate, is_fb = resolve_model_rate("openrouter", free_model)
        assert is_fb is False
        assert rate.input_usd_per_1m == Decimal("0")
        assert rate.output_usd_per_1m == Decimal("0")
        assert rate.cached_input_usd_per_1m == Decimal("0")

        usage = LLMCallUsage(
            task_name="intent_extraction",
            provider="openrouter",
            model=free_model,
            input_tokens=800,
            output_tokens=200,
            reasoning_tokens=100,
        )
        in_cost, out_cost, total_cost, call_fb = calculate_llm_call_cost(usage)
        assert (in_cost, out_cost, total_cost, call_fb) == (
            Decimal("0"),
            Decimal("0"),
            Decimal("0"),
            False,
        )

    # Paid OpenRouter models match known rates or safely fall back for spend-cap protection.
    known_paid_rate, known_paid_fb = resolve_model_rate("openrouter", "openai/gpt-4o-mini")
    assert known_paid_fb is False
    assert known_paid_rate == DEFAULT_MODEL_RATES["openai/gpt-4o-mini"]

    unknown_paid_rate, unknown_paid_fb = resolve_model_rate(
        "openrouter", "anthropic/claude-unlisted"
    )
    assert unknown_paid_fb is True
    assert unknown_paid_rate == FALLBACK_MODEL_RATE
