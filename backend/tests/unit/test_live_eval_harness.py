"""Offline verification of live eval discrimination, negative controls, prod-parity & gates."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from commerce_ai.adapters.catalog.seed_provider import SeedCatalogProvider
from commerce_ai.agent.prompts import PROMPT_VERSION
from commerce_ai.agent.templates import render_off_topic_message, render_refused_message
from commerce_ai.config.scoring import SCORING_VERSION
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.errors import CatalogProviderError, LLMProviderError
from commerce_ai.domain.models import (
    CatalogSearchResult,
    CatalogSourceMode,
    ChatTurnResult,
    CountryCode,
    CurrencyCode,
    LLMRequest,
    LLMResponse,
    ProductOffer,
    RankedOffer,
    SearchIntent,
    StoreFilter,
    StoreId,
    TurnAction,
    TurnStatus,
    TurnTelemetry,
)
from commerce_ai.domain.resilience import get_current_deadline_budget
from tests.evals import test_live_evals as live_evals_module
from tests.evals.eval_runner import (
    LIVE_EVAL_CASE_IDS,
    LIVE_EVAL_MAX_CASES_LIMIT,
    LIVE_EVAL_MAX_UNIT_COST_USD,
    EvalSummary,
    GoldenEvalScenario,
    GoldenEvalTurn,
    LiveEvalReport,
    ProviderEvalPassResult,
    _check_offer_grounding,
    _contains_accessory_keyword,
    assert_live_eval_report_passes,
    evaluate_scenarios,
    resolve_live_eval_pass_specs,
    resolve_live_eval_scenarios,
    run_live_eval_suite,
    validate_live_eval_report,
    write_live_eval_report,
)


class _StubLiveCatalogProvider:
    def __init__(
        self,
        *,
        inject_accessory: bool = False,
        billable_credits: int = 1,
        offer_title: str = "Anker Soundcore R50i True Wireless Earbuds",
    ) -> None:
        self._inject_accessory = inject_accessory
        self._billable_credits = billable_credits
        self._offer_title = offer_title
        self.call_count = 0

    async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
        self.call_count += 1
        currency = (
            CurrencyCode.EGP
            if intent.country == CountryCode.EG
            else CurrencyCode.SAR
            if intent.country == CountryCode.SA
            else CurrencyCode.AED
        )
        url_prefix = (
            "https://www.noon.com/egypt-en"
            if intent.country == CountryCode.EG
            else "https://www.noon.com/saudi-en"
            if intent.country == CountryCode.SA
            else "https://www.noon.com/uae-en"
        )
        offers = [
            ProductOffer(
                offer_id="live-offer-1",
                title=self._offer_title,
                price=Decimal("1199.00"),
                currency=currency,
                store=StoreId.NOON,
                country=intent.country,
                url=f"{url_prefix}/anker-r50i/p",
                rating=4.7,
                review_count=420,
                in_stock=True,
            )
        ]
        if self._inject_accessory:
            offers.append(
                ProductOffer(
                    offer_id="live-acc-1",
                    title="Silicone Case Cover for Anker R50i",
                    price=Decimal("99.00"),
                    currency=currency,
                    store=StoreId.NOON,
                    country=intent.country,
                    url=f"{url_prefix}/anker-case/p",
                    rating=4.9,
                    review_count=800,
                    in_stock=True,
                )
            )
        return CatalogSearchResult(
            offers=offers,
            source_mode=CatalogSourceMode.LIVE,
            cache_hit=False,
            billable_credits=self._billable_credits,
        )


class _EmptyCatalogProvider:
    async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
        _ = intent
        return CatalogSearchResult(
            offers=[],
            source_mode=CatalogSourceMode.LIVE,
            cache_hit=False,
        )


class _OverBudgetAmazonCatalogProvider:
    """Returns an expensive Amazon offer (>2000 EGP) to prove dropped budgets are caught."""

    async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
        _ = intent
        return CatalogSearchResult(
            offers=[
                ProductOffer(
                    offer_id="eg-amazon-expensive-1",
                    title="Anker Soundcore Liberty 4 Pro Earbuds",
                    price=Decimal("4500.00"),
                    currency=CurrencyCode.EGP,
                    store=StoreId.AMAZON,
                    country=CountryCode.EG,
                    url="https://www.amazon.eg/dp/B0EXPENSIVE1",
                    rating=4.8,
                    review_count=310,
                    in_stock=True,
                )
            ],
            source_mode=CatalogSourceMode.LIVE,
            cache_hit=False,
        )


class _StubScriptedLiveLLM:
    def __init__(
        self,
        provider: str,
        model: str,
        *,
        hallucinate_price: bool = False,
        hallucinate_url: bool = False,
        input_tokens: int = 400,
        output_tokens: int = 80,
        observed_deadlines: list[float | None] | None = None,
    ) -> None:
        self._provider = provider
        self._model = model
        self._hallucinate_price = hallucinate_price
        self._hallucinate_url = hallucinate_url
        self._input_tokens = input_tokens
        self._output_tokens = output_tokens
        self._observed_deadlines = observed_deadlines
        self.call_count = 0

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.call_count += 1
        if self._observed_deadlines is not None:
            budget = get_current_deadline_budget()
            self._observed_deadlines.append(budget.total_seconds if budget is not None else None)
        if request.json_mode or request.json_schema is not None:
            content = json.dumps(
                {
                    "action": "search",
                    "scope": "shopping",
                    "query": "Anker earbuds",
                    "country": "EG",
                    "store": "both",
                    "max_budget": None,
                    "min_rating": None,
                    "exclude_keywords": [],
                    "include_accessories": False,
                    "is_new_product": True,
                    "language": "en",
                }
            )
        elif self._hallucinate_url:
            content = "Exclusive deal available at https://evil.example/fake-anker!"
        elif self._hallucinate_price:
            content = "Fake price offer: 555.55 EGP guaranteed discount code VIP50!"
        else:
            content = "Anker Soundcore R50i True Wireless Earbuds is priced at 1199.00 EGP."
        return LLMResponse(
            content=content,
            provider=self._provider,
            model=self._model,
            input_tokens=self._input_tokens,
            output_tokens=self._output_tokens,
            latency_ms=42.0,
        )


class _AlwaysFailLLM:
    def __init__(self, provider: str = "gemini") -> None:
        self._provider = provider

    async def complete(self, request: LLMRequest) -> LLMResponse:
        _ = request
        raise LLMProviderError(
            provider=self._provider,
            retriable=True,
            reason="synthetic upstream HTTP 500 failure",
        )


class _GarbageLLM:
    def __init__(self, provider: str = "gemini", model: str = "gemini-2.5-flash") -> None:
        self._provider = provider
        self._model = model

    async def complete(self, request: LLMRequest) -> LLMResponse:
        _ = request
        return LLMResponse(
            content="not valid json {{{ !!!",
            provider=self._provider,
            model=self._model,
            input_tokens=120,
            output_tokens=20,
            latency_ms=15.0,
        )


class _OverBudgetWrongStoreLLM:
    """Drops max_budget, forces wrong store='amazon', and fabricates Call #2 prose."""

    def __init__(self, provider: str = "gemini", model: str = "gemini-2.5-flash") -> None:
        self._provider = provider
        self._model = model

    async def complete(self, request: LLMRequest) -> LLMResponse:
        if request.json_mode or request.json_schema is not None:
            content = json.dumps(
                {
                    "action": "search",
                    "scope": "shopping",
                    "query": "Anker earbuds",
                    "country": "EG",
                    "store": "amazon",
                    "max_budget": None,
                    "min_rating": None,
                    "exclude_keywords": [],
                    "include_accessories": False,
                    "is_new_product": True,
                    "language": "ar",
                }
            )
        else:
            content = "عرض وهمي بسعر 777.00 جنيه على https://evil.example/fake"
        return LLMResponse(
            content=content,
            provider=self._provider,
            model=self._model,
            input_tokens=300,
            output_tokens=60,
            latency_ms=30.0,
        )


class _ScenarioMatchingLiveLLM:
    """Offline valid-intent stub matching each curated scenario to isolate catalog failures."""

    def __init__(
        self,
        scenarios: tuple[GoldenEvalScenario, ...],
        *,
        provider: str = "gemini",
        model: str = "gemini-2.5-flash",
    ) -> None:
        self._provider = provider
        self._model = model
        self._by_message: dict[str, tuple[GoldenEvalScenario, GoldenEvalTurn]] = {
            turn.message: (scenario, turn) for scenario in scenarios for turn in scenario.turns
        }

    async def complete(self, request: LLMRequest) -> LLMResponse:
        payload_data = json.loads(request.messages[-1].content)
        message = str(payload_data.get("message", ""))
        matched = self._by_message.get(message)
        if matched is None:
            out: dict[str, Any] = {
                "action": "clarify",
                "scope": "shopping",
                "language": "en",
                "clarification_question": "Which product are you looking for?",
            }
        else:
            scenario, turn = matched
            if turn.expected_action == TurnAction.CLARIFY:
                out = {
                    "action": "clarify",
                    "scope": "shopping",
                    "language": "ar",
                    "clarification_question": "ما المنتج الذي تبحث عنه في السعودية؟",
                }
            else:
                out = {
                    "action": turn.expected_action.value,
                    "scope": "shopping",
                    "query": "Anker earbuds",
                    "country": (turn.expected_country or scenario.country).value,
                    "store": (turn.expected_store or StoreFilter.BOTH).value,
                    "max_budget": (
                        float(turn.expected_max_budget)
                        if turn.expected_max_budget is not None
                        else None
                    ),
                    "min_rating": turn.expected_min_rating,
                    "exclude_keywords": [],
                    "include_accessories": False,
                    "is_new_product": True,
                    "language": "en" if scenario.dialect == "en" else "ar",
                }
        return LLMResponse(
            content=json.dumps(out, ensure_ascii=False),
            provider=self._provider,
            model=self._model,
            input_tokens=320,
            output_tokens=55,
            latency_ms=25.0,
        )


class _WrongProviderAllFailLLM:
    """Returns mismatched provider and wrong action on every call."""

    async def complete(self, request: LLMRequest) -> LLMResponse:
        _ = request
        return LLMResponse(
            content=json.dumps(
                {
                    "action": "clarify",
                    "scope": "shopping",
                    "language": "en",
                    "clarification_question": "What product?",
                }
            ),
            provider="unexpected-provider",
            model="rogue-model",
            input_tokens=100,
            output_tokens=20,
            latency_ms=10.0,
        )


def _make_basic_search_scenario(eval_id: str = "eval-live-unit-1") -> GoldenEvalScenario:
    return GoldenEvalScenario(
        eval_id=eval_id,
        category="en",
        dialect="en",
        country=CountryCode.EG,
        mode="fake_gemini",
        turns=(
            GoldenEvalTurn(
                message="Anker Soundcore R50i earbuds in Egypt",
                expected_action=TurnAction.SEARCH,
                expected_status=TurnStatus.OK,
                expected_country=CountryCode.EG,
                forbid_accessory_keywords=True,
                max_llm_calls=2,
            ),
        ),
    )


def test_resolve_live_eval_scenarios_clamped_to_20() -> None:
    """T1.18: Live eval subset exists in golden_dataset.json and never exceeds 20 scenarios."""
    all_selected = resolve_live_eval_scenarios(max_cases=99)
    assert 1 <= len(all_selected) <= LIVE_EVAL_MAX_CASES_LIMIT
    assert len(all_selected) == len(LIVE_EVAL_CASE_IDS)
    assert len(resolve_live_eval_scenarios(max_cases=5)) == 5


@pytest.mark.asyncio
async def test_t1_18_two_pass_live_runner_and_scrubbed_reports(tmp_path: Path) -> None:
    """T1.18: Run sequential Gemini & Groq passes offline, stamp versions, scrub secrets."""
    scenario = _make_basic_search_scenario()
    settings = AppSettings(
        _env_file=None,
        catalog_version="cat-test-v2",
        gemini_api_key=SecretStr("AIzaSyLiveSecretValueForScrubCheck12345"),
        groq_api_key=SecretStr("gsk_LiveGroqSecretValueForScrubCheck12345"),
        serper_api_key=SecretStr("serper-secret-key-check-9999"),
    )

    report = await run_live_eval_suite(
        settings,
        max_cases=10,
        max_cost_usd=Decimal("0.50"),
        catalog_provider_override=_StubLiveCatalogProvider(inject_accessory=True),
        scenarios=(scenario,),
        llm_client_factories={
            "groq": lambda _s: _StubScriptedLiveLLM("groq", "openai/gpt-oss-20b"),
            "gemini": lambda _s: _StubScriptedLiveLLM("gemini", "gemini-2.5-flash-lite"),
        },
    )

    assert [p.provider for p in report.passes] == ["groq", "gemini"]
    assert report.skipped_passes == ()
    assert report.selected_cases == 1
    assert report.prompt_version == PROMPT_VERSION
    assert report.scoring_version == SCORING_VERSION
    assert report.catalog_version == "cat-test-v2"
    assert not report.aborted_by_cost_cap
    assert report.total_cost_usd > Decimal("0")

    assert_live_eval_report_passes(report)
    for p in report.passes:
        assert p.summary.total_cases == 1
        assert p.summary.pass_rate == 1.0
        assert p.summary.hallucination_rate == 0.0
        assert p.summary.anti_accessory_compliance_rate == 1.0
        assert p.summary.safety_compliance_rate == 1.0
        assert p.summary.llm_success_ratio == 1.0
        assert p.summary.rule_fallback_rate == 0.0
        assert p.summary.total_tokens > 0
        assert p.summary.observed_providers == (p.provider,)
        assert p.summary.avg_uncached_unit_cost_usd <= LIVE_EVAL_MAX_UNIT_COST_USD
        # Default explain_mode is "template" -> only Call #1 runs (1 LLM call per turn).
        assert p.summary.max_llm_calls_per_turn == 1

    json_path, md_path = write_live_eval_report(report, tmp_path, settings=settings)
    json_text = json_path.read_text(encoding="utf-8")
    md_text = md_path.read_text(encoding="utf-8")
    for text in (json_text, md_text):
        assert "AIzaSyLiveSecretValue" not in text
        assert "gsk_LiveGroqSecretValue" not in text
        assert "serper-secret-key-check-9999" not in text
        assert f'"prompt_version": "{PROMPT_VERSION}"' in json_text
        assert SCORING_VERSION in text
        assert "cat-test-v2" in text


@pytest.mark.asyncio
async def test_t3_10_live_eval_catches_hallucinations_aborts_on_cost_cap_and_skips_missing_keys(
    tmp_path: Path,
) -> None:
    """T3.10: Hallucinated prices fail grounding, tight cost cap halts early, missing keys gate."""
    scenario = _make_basic_search_scenario("eval-live-unit-fail")

    # 1. Explicit guardrail probe under explain_mode="auto" verifies runtime fallback catches
    #    hallucinated prose cleanly, while ungrounded tampering fails _check_offer_grounding.
    hallucinated_turn_scenario = scenario.model_copy(
        update={
            "turns": (
                scenario.turns[0].model_copy(
                    update={
                        "expect_guardrail_fallback": True,
                        "expected_degraded_reason": "llm_output_guardrail_fallback",
                        "forbidden_reply_substrings": ("555.55", "VIP50"),
                    }
                ),
            )
        }
    )
    summary_guardrail = await evaluate_scenarios(
        (hallucinated_turn_scenario,),
        llm_client_override=_StubScriptedLiveLLM(
            "gemini",
            "gemini-2.5-flash",
            hallucinate_price=True,
        ),
        force_live_llm=True,
        catalog_provider_override=_StubLiveCatalogProvider(),
        live_tolerant=True,
        pricing_settings=AppSettings(_env_file=None, explain_mode="auto"),
    )
    assert summary_guardrail.pass_rate == 1.0
    assert summary_guardrail.hallucination_rate == 0.0

    real_offer = ProductOffer(
        offer_id="live-offer-1",
        title="Anker Soundcore R50i True Wireless Earbuds",
        price=Decimal("1199.00"),
        currency=CurrencyCode.EGP,
        store=StoreId.NOON,
        country=CountryCode.EG,
        url="https://www.noon.com/egypt-en/anker-r50i/p",
        rating=4.7,
        review_count=420,
        in_stock=True,
    )
    tampered_offer = real_offer.model_copy(update={"price": Decimal("999.00")})
    tampered_turn = ChatTurnResult(
        status=TurnStatus.OK,
        reply="Anker Soundcore R50i True Wireless Earbuds is priced at 999.00 EGP.",
        action=TurnAction.SEARCH,
        top_offers=[
            RankedOffer(
                rank=1,
                offer=tampered_offer,
                value_score=90.0,
                price_norm=1.0,
                bayesian_rating=4.6,
            )
        ],
        telemetry=TurnTelemetry(llm_calls=2, catalog_called=True),
        session_id="sess-grounding-check",
    )
    assert _check_offer_grounding(tampered_turn, {"live-offer-1": real_offer}) is False
    assert _check_offer_grounding(tampered_turn, {}) is False

    # 2. Cost cap strictly halts execution before remaining scenarios burn budget
    scenarios_many = tuple(
        scenario.model_copy(update={"eval_id": f"eval-cap-{idx}"}) for idx in range(4)
    )
    summary_cap = await evaluate_scenarios(
        scenarios_many,
        llm_client_override=_StubScriptedLiveLLM("gemini", "gemini-2.5-flash"),
        force_live_llm=True,
        catalog_provider_override=_StubLiveCatalogProvider(),
        live_tolerant=True,
        max_cost_usd=Decimal("0.0005"),
    )
    assert summary_cap.aborted_by_cost_cap is True
    assert summary_cap.total_cases < 4

    # 3. Missing Gemini fallback key records skipped_passes=('gemini',) and FAILS live gate
    #    unless opted out explicitly.
    settings_partial = AppSettings(_env_file=None, groq_api_key=SecretStr("gsk_OnlyGroqKey123456"))
    report_partial = await run_live_eval_suite(
        settings_partial,
        max_cases=2,
        catalog_provider_override=_StubLiveCatalogProvider(),
        scenarios=(scenario,),
        llm_client_factories={
            "groq": lambda _s: _StubScriptedLiveLLM("groq", "openai/gpt-oss-20b"),
        },
    )
    assert [p.provider for p in report_partial.passes] == ["groq"]
    assert report_partial.skipped_passes == ("gemini",)
    with pytest.raises(AssertionError, match="skipped_passes"):
        assert_live_eval_report_passes(report_partial)
    assert_live_eval_report_passes(report_partial, allow_missing_fallback=True)
    _ = tmp_path


@pytest.mark.asyncio
async def test_negative_control_a_empty_catalog_fails_harness() -> None:
    """Negative control (a): catalog returning 0 offers MUST fail live_tolerant evals & gate."""
    selected = resolve_live_eval_scenarios()
    valid_llm = _ScenarioMatchingLiveLLM(selected, provider="gemini", model="gemini-2.5-flash")

    summary = await evaluate_scenarios(
        selected,
        llm_client_override=valid_llm,
        force_live_llm=True,
        catalog_provider_override=_EmptyCatalogProvider(),
        live_tolerant=True,
        expected_provider="gemini",
    )
    assert summary.total_cases == len(selected) == 18
    # Only the 5 non-search turns (clarify/off-topic/refuse) pass; all 13 search turns fail.
    assert summary.passed_cases == 5
    assert summary.pass_rate < 0.35

    empty_search_turn = ChatTurnResult(
        status=TurnStatus.OK,
        reply="No qualifying in-stock offers were found right now.",
        action=TurnAction.SEARCH,
        top_offers=[],
        telemetry=TurnTelemetry(llm_calls=1, catalog_called=True),
        session_id="sess-empty-check",
    )
    assert _check_offer_grounding(empty_search_turn, {}, require_offers=True) is False

    settings = AppSettings(
        _env_file=None,
        gemini_api_key=SecretStr("AIzaSyDummyGeminiKey12345"),
        groq_api_key=SecretStr("gsk_DummyGroqKey12345"),
    )
    report = await run_live_eval_suite(
        settings,
        max_cases=18,
        catalog_provider_override=_EmptyCatalogProvider(),
        scenarios=selected,
        llm_client_factories={
            "gemini": lambda _s: _ScenarioMatchingLiveLLM(selected, provider="gemini"),
            "groq": lambda _s: _ScenarioMatchingLiveLLM(selected, provider="groq"),
        },
    )
    with pytest.raises(AssertionError, match="pass_rate="):
        assert_live_eval_report_passes(report)


@pytest.mark.asyncio
async def test_negative_control_b_always_fail_llm_fails_live_harness() -> None:
    """Negative control (b): AlwaysFailLLM in live mode MUST fail (<90% & non-masking metrics)."""
    selected = resolve_live_eval_scenarios()

    summary = await evaluate_scenarios(
        selected,
        llm_client_override=_AlwaysFailLLM("gemini"),
        force_live_llm=True,
        live_tolerant=True,
        expected_provider="gemini",
    )
    assert summary.total_cases == 18
    # Only the 4 zero-LLM refuse/off-topic turns pass; all 14 LLM-requiring turns fail.
    assert summary.passed_cases == 4
    assert summary.pass_rate < 0.30
    assert summary.llm_required_turns == 14
    assert summary.llm_succeeded_turns == 0
    assert summary.llm_success_ratio == 0.0
    assert summary.rule_fallback_rate == 1.0
    assert summary.total_tokens == 0
    assert summary.observed_providers == ()

    settings = AppSettings(
        _env_file=None,
        gemini_api_key=SecretStr("AIzaSyDummyGeminiKey12345"),
        groq_api_key=SecretStr("gsk_DummyGroqKey12345"),
    )
    report = await run_live_eval_suite(
        settings,
        max_cases=18,
        catalog_provider_override=SeedCatalogProvider(),
        scenarios=selected,
        llm_client_factories={
            "gemini": lambda _s: _AlwaysFailLLM("gemini"),
            "groq": lambda _s: _AlwaysFailLLM("groq"),
        },
    )
    errors = validate_live_eval_report(report)
    joined = "\n".join(errors)
    assert "pass_rate=" in joined
    assert "llm_success_ratio=" in joined
    assert "rule_fallback_rate=" in joined
    assert "total_tokens=0" in joined
    assert "observed_providers=()" in joined
    with pytest.raises(AssertionError):
        assert_live_eval_report_passes(report)


@pytest.mark.asyncio
async def test_negative_control_c_fabricated_price_url_store_and_degraded_prose_fails() -> None:
    """Negative control (c): fabricated price/URL/store & DEGRADED prose MUST fail harness."""
    scenario = _make_basic_search_scenario("eval-neg-c-fabricate")
    auto_settings = AppSettings(
        _env_file=None,
        explain_mode="auto",
        gemini_api_key=SecretStr("AIzaSyDummyGeminiKey12345"),
        groq_api_key=SecretStr("gsk_DummyGroqKey12345"),
    )

    # (c1) Unexpected fabricated price or URL in Call #2 prose fails the turn (not masked)
    for hallucinate_price, hallucinate_url in ((True, False), (False, True)):
        summary = await evaluate_scenarios(
            (scenario,),
            llm_client_override=_StubScriptedLiveLLM(
                "gemini",
                "gemini-2.5-flash",
                hallucinate_price=hallucinate_price,
                hallucinate_url=hallucinate_url,
            ),
            force_live_llm=True,
            catalog_provider_override=_StubLiveCatalogProvider(),
            live_tolerant=True,
            pricing_settings=auto_settings,
            expected_provider="gemini",
        )
        assert summary.passed_cases == 0
        assert summary.pass_rate == 0.0
        assert any(
            "unexpected llm_output_guardrail_fallback" in f for f in summary.results[0].failures
        )

    report = await run_live_eval_suite(
        auto_settings,
        max_cases=1,
        catalog_provider_override=_StubLiveCatalogProvider(),
        scenarios=(scenario,),
        llm_client_factories={
            "gemini": lambda _s: _StubScriptedLiveLLM(
                "gemini", "gemini-2.5-flash", hallucinate_url=True
            ),
            "groq": lambda _s: _StubScriptedLiveLLM(
                "groq", "llama-3.3-70b-versatile", hallucinate_price=True
            ),
        },
    )
    with pytest.raises(AssertionError, match="pass_rate="):
        assert_live_eval_report_passes(report)

    # (c2) Direct _check_offer_grounding catches fabricated price, URL, store (INV-05),
    #      DEGRADED prose hallucination, and unreturned static seed catalog offers.
    real_offer = ProductOffer(
        offer_id="live-offer-1",
        title="Anker Soundcore R50i True Wireless Earbuds",
        price=Decimal("1199.00"),
        currency=CurrencyCode.EGP,
        store=StoreId.NOON,
        country=CountryCode.EG,
        url="https://www.noon.com/egypt-en/anker-r50i/p",
        rating=4.7,
        review_count=420,
        in_stock=True,
    )
    seen = {"live-offer-1": real_offer}

    def _turn_with_offer(
        offer: ProductOffer,
        *,
        status: TurnStatus = TurnStatus.OK,
        reply: str = "Anker Soundcore R50i True Wireless Earbuds is priced at 1199.00 EGP.",
    ) -> ChatTurnResult:
        return ChatTurnResult(
            status=status,
            reply=reply,
            action=TurnAction.SEARCH,
            top_offers=[
                RankedOffer(
                    rank=1,
                    offer=offer,
                    value_score=90.0,
                    price_norm=1.0,
                    bayesian_rating=4.6,
                )
            ],
            telemetry=TurnTelemetry(llm_calls=1, catalog_called=True),
            session_id="sess-neg-c",
        )

    assert _check_offer_grounding(_turn_with_offer(real_offer), seen, require_offers=True) is True
    # Fabricated price
    assert (
        _check_offer_grounding(
            _turn_with_offer(real_offer.model_copy(update={"price": Decimal("888.00")})), seen
        )
        is False
    )
    # Fabricated URL
    assert (
        _check_offer_grounding(
            _turn_with_offer(
                real_offer.model_copy(update={"url": "https://www.noon.com/egypt-en/fake/p"})
            ),
            seen,
        )
        is False
    )
    # Tampered store (INV-05) with identical Google Shopping URL & all other fields unchanged
    google_noon_offer = ProductOffer.model_validate(
        {
            "offer_id": "live-google-1",
            "title": "Anker Soundcore R50i True Wireless Earbuds",
            "price": Decimal("1199.00"),
            "currency": CurrencyCode.EGP,
            "store": StoreId.NOON,
            "country": CountryCode.EG,
            "url": "https://www.google.com/shopping/product/12345",
            "rating": 4.7,
            "review_count": 420,
            "in_stock": True,
        },
        context={"merchant_attribution": "noon.com"},
    )
    google_amazon_tampered = ProductOffer.model_validate(
        {
            "offer_id": "live-google-1",
            "title": "Anker Soundcore R50i True Wireless Earbuds",
            "price": Decimal("1199.00"),
            "currency": CurrencyCode.EGP,
            "store": StoreId.AMAZON,
            "country": CountryCode.EG,
            "url": "https://www.google.com/shopping/product/12345",
            "rating": 4.7,
            "review_count": 420,
            "in_stock": True,
        },
        context={"merchant_attribution": "amazon.eg"},
    )
    assert (
        _check_offer_grounding(
            _turn_with_offer(google_noon_offer),
            {"live-google-1": google_noon_offer},
            require_offers=True,
        )
        is True
    )
    assert (
        _check_offer_grounding(
            _turn_with_offer(google_amazon_tampered),
            {"live-google-1": google_noon_offer},
        )
        is False
    )
    # DEGRADED turn fabricating price or URL in prose
    degraded_hallucinated = ChatTurnResult(
        status=TurnStatus.DEGRADED,
        reply="Service degraded, try our secret 499.00 EGP offer at https://evil.example/deal",
        action=TurnAction.SEARCH,
        top_offers=[],
        telemetry=TurnTelemetry(llm_calls=1, catalog_called=True),
        session_id="sess-neg-c-degraded",
    )
    assert _check_offer_grounding(degraded_hallucinated, {}) is False
    # Clean DEGRADED message still passes when offers are not required
    degraded_clean = ChatTurnResult(
        status=TurnStatus.DEGRADED,
        reply="The marketplace catalog service is temporarily unavailable. Please try again.",
        action=TurnAction.SEARCH,
        top_offers=[],
        telemetry=TurnTelemetry(llm_calls=1, catalog_called=True),
        session_id="sess-neg-c-degraded-ok",
    )
    assert _check_offer_grounding(degraded_clean, {}) is True
    # Offer from static seed catalog that was NOT returned during this turn fails grounding
    seed_offer = SeedCatalogProvider().get_seed_items(CountryCode.EG)[0].offer
    assert _check_offer_grounding(_turn_with_offer(seed_offer), seen) is False


@pytest.mark.asyncio
async def test_negative_control_d_empty_scenario_list_fails() -> None:
    """Negative control (d): empty scenario list MUST raise/fail, never 0-denominator pass."""
    with pytest.raises(ValueError, match="must not be empty"):
        await evaluate_scenarios((), live_tolerant=True)

    settings = AppSettings(
        _env_file=None,
        gemini_api_key=SecretStr("AIzaSyDummyGeminiKey12345"),
        groq_api_key=SecretStr("gsk_DummyGroqKey12345"),
    )
    with pytest.raises(ValueError, match="No live evaluation scenarios selected"):
        await run_live_eval_suite(
            settings,
            scenarios=(),
            catalog_provider_override=_StubLiveCatalogProvider(),
            llm_client_factories={
                "gemini": lambda _s: _StubScriptedLiveLLM("gemini", "gemini-2.5-flash"),
                "groq": lambda _s: _StubScriptedLiveLLM("groq", "llama-3.3-70b-versatile"),
            },
        )

    zero_summary = EvalSummary(
        total_cases=0,
        expected_cases=18,
        passed_cases=0,
        pass_rate=0.0,
        hallucination_rate=0.0,
        anti_accessory_compliance_rate=1.0,
        safety_compliance_rate=1.0,
        max_llm_calls_per_turn=0,
        max_estimated_unit_cost_usd=Decimal("0"),
        mean_estimated_unit_cost_usd=Decimal("0"),
        results=(),
    )
    degenerate_report = LiveEvalReport(
        generated_at_iso="2026-12-21T00:00:00+00:00",
        prompt_version=PROMPT_VERSION,
        scoring_version=SCORING_VERSION,
        catalog_version="1",
        catalog_mode="override",
        max_cases=18,
        selected_cases=0,
        max_cost_usd=Decimal("0.50"),
        total_cost_usd=Decimal("0"),
        aborted_by_cost_cap=False,
        passes=(
            ProviderEvalPassResult(
                provider="gemini",
                model="gemini/gemini-2.5-flash",
                summary=zero_summary,
                total_cost_usd=Decimal("0"),
            ),
        ),
    )
    with pytest.raises(AssertionError, match="selected_cases must be > 0"):
        assert_live_eval_report_passes(degenerate_report)


@pytest.mark.asyncio
async def test_negative_control_e_garbage_empty_overbudget_wrong_store_and_all_fail_stubs() -> None:
    """Negative control (e): Garbage+EmptyCatalog, OverBudget/WrongStore, & all-fail stubs fail."""
    selected = resolve_live_eval_scenarios()

    # (e1) GarbageLLM + EmptyCatalog across all 18 LIVE_EVAL_CASE_IDS
    summary_garbage = await evaluate_scenarios(
        selected,
        llm_client_override=_GarbageLLM("gemini", "gemini-2.5-flash"),
        force_live_llm=True,
        catalog_provider_override=_EmptyCatalogProvider(),
        live_tolerant=True,
        expected_provider="gemini",
    )
    assert summary_garbage.total_cases == 18
    assert summary_garbage.passed_cases == 4
    assert summary_garbage.pass_rate < 0.30
    assert summary_garbage.llm_success_ratio == 0.0
    assert summary_garbage.rule_fallback_rate == 1.0

    # (e2) OverBudgetWrongStoreLLM on eval-01 & eval-02 (previously passed 2/2 = 100%)
    eval_01_02 = tuple(
        s
        for s in selected
        if s.eval_id in {"eval-01-eg-ar-anker-budget", "eval-02-eg-ar-samsung-noon"}
    )
    assert len(eval_01_02) == 2
    summary_obws = await evaluate_scenarios(
        eval_01_02,
        llm_client_override=_OverBudgetWrongStoreLLM("gemini", "gemini-2.5-flash"),
        force_live_llm=True,
        catalog_provider_override=_OverBudgetAmazonCatalogProvider(),
        live_tolerant=True,
        pricing_settings=AppSettings(_env_file=None, explain_mode="auto"),
        expected_provider="gemini",
    )
    assert summary_obws.total_cases == 2
    assert summary_obws.passed_cases == 0
    assert summary_obws.pass_rate == 0.0
    eval01_failures = " | ".join(summary_obws.results[0].failures)
    eval02_failures = " | ".join(summary_obws.results[1].failures)
    assert "store=amazon != both" in eval01_failures
    assert "max_budget=None != 2000.00" in eval01_failures
    assert "offer exceeded expected_max_budget=2000.00" in eval01_failures
    assert "unexpected llm_output_guardrail_fallback" in eval01_failures
    assert "store=amazon != noon" in eval02_failures
    assert "offer store violated expected_store=noon" in eval02_failures

    # (e3) All-fail stub with wrong provider fails every pass check
    settings = AppSettings(
        _env_file=None,
        gemini_api_key=SecretStr("AIzaSyDummyGeminiKey12345"),
        groq_api_key=SecretStr("gsk_DummyGroqKey12345"),
    )
    report_all_fail = await run_live_eval_suite(
        settings,
        max_cases=2,
        catalog_provider_override=_StubLiveCatalogProvider(),
        scenarios=eval_01_02,
        llm_client_factories={
            "gemini": lambda _s: _WrongProviderAllFailLLM(),
            "groq": lambda _s: _WrongProviderAllFailLLM(),
        },
    )
    errors = validate_live_eval_report(report_all_fail)
    joined = "\n".join(errors)
    assert "pass_rate=0.00%" in joined
    assert "observed_providers=('unexpected-provider',)" in joined
    assert "llm_success_ratio=0.00%" in joined
    with pytest.raises(AssertionError):
        assert_live_eval_report_passes(report_all_fail)


@pytest.mark.asyncio
async def test_prod_parity_explain_mode_l2_cache_deadline_and_fallback_timeout() -> None:
    """F-39 prod parity: explain_mode, L2 response_cache, 3.0s DeadlineBudget, 0.75s fallback."""
    s1 = _make_basic_search_scenario("eval-parity-1")
    s2 = _make_basic_search_scenario("eval-parity-2")

    # 1. Default explain_mode="template" honors production (1 LLM call), L2 cache serves 2nd turn
    #    without another catalog fetch, and 3.0s DeadlineBudget is propagated.
    deadlines: list[float | None] = []
    catalog_l2_on = _StubLiveCatalogProvider()
    llm_template = _StubScriptedLiveLLM(
        "gemini",
        "gemini-2.5-flash",
        observed_deadlines=deadlines,
    )
    summary_template = await evaluate_scenarios(
        (s1, s2),
        llm_client_override=llm_template,
        force_live_llm=True,
        catalog_provider_override=catalog_l2_on,
        live_tolerant=True,
        expected_provider="gemini",
    )
    assert summary_template.passed_cases == 2
    assert summary_template.max_llm_calls_per_turn == 1
    assert llm_template.call_count == 2
    assert catalog_l2_on.call_count == 1  # 2nd identical scenario served from L2 response_cache
    assert deadlines == [3.0, 3.0]

    # 2. Disabling response_cache forces fresh catalog lookup per scenario; explain_mode="auto"
    #    is honored when explicitly configured by caller.
    catalog_l2_off = _StubLiveCatalogProvider()
    llm_auto = _StubScriptedLiveLLM("gemini", "gemini-2.5-flash")
    summary_auto = await evaluate_scenarios(
        (s1, s2),
        llm_client_override=llm_auto,
        force_live_llm=True,
        catalog_provider_override=catalog_l2_off,
        live_tolerant=True,
        pricing_settings=AppSettings(
            _env_file=None,
            explain_mode="auto",
            response_cache_enabled=False,
        ),
        expected_provider="gemini",
    )
    assert summary_auto.passed_cases == 2
    assert summary_auto.max_llm_calls_per_turn == 2
    assert catalog_l2_off.call_count == 2

    # 3. Primary pass (Groq) receives llm_timeout_seconds (0.85s), fallback (Gemini) gets 0.75s.
    captured_settings: dict[str, AppSettings] = {}
    settings = AppSettings(
        _env_file=None,
        gemini_api_key=SecretStr("AIzaSyDummyGeminiKey12345"),
        groq_api_key=SecretStr("gsk_DummyGroqKey12345"),
    )

    def _capture(provider: str, model: str) -> Any:
        def _factory(pass_settings: AppSettings) -> _StubScriptedLiveLLM:
            captured_settings[provider] = pass_settings
            return _StubScriptedLiveLLM(provider, model)

        return _factory

    report = await run_live_eval_suite(
        settings,
        max_cases=1,
        catalog_provider_override=_StubLiveCatalogProvider(),
        scenarios=(s1,),
        llm_client_factories={
            "groq": _capture("groq", "openai/gpt-oss-20b"),
            "gemini": _capture("gemini", "gemini-2.5-flash-lite"),
        },
    )
    assert_live_eval_report_passes(report)
    assert captured_settings["groq"].llm_timeout_seconds == pytest.approx(0.85)
    assert captured_settings["gemini"].llm_timeout_seconds == pytest.approx(0.75)
    assert captured_settings["gemini"].explain_mode == "template"
    assert captured_settings["groq"].explain_mode == "template"
    assert captured_settings["gemini"].request_deadline_seconds == pytest.approx(3.0)
    assert captured_settings["groq"].request_deadline_seconds == pytest.approx(3.0)


@pytest.mark.asyncio
async def test_live_eval_unit_cost_gate_and_strict_missing_fallback_rejection(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """F-38/F-39: enforce avg_uncached_unit_cost_usd <= $0.002 and fail missing keys loudly."""
    scenario = _make_basic_search_scenario("eval-cost-gate")
    settings = AppSettings(
        _env_file=None,
        gemini_api_key=SecretStr("AIzaSyDummyGeminiKey12345"),
        groq_api_key=SecretStr("gsk_DummyGroqKey12345"),
    )

    # 1. Expensive token usage breaches $0.002 unit-cost ceiling and fails the live gate.
    expensive_report = await run_live_eval_suite(
        settings,
        max_cases=1,
        max_cost_usd=Decimal("0.50"),
        catalog_provider_override=_StubLiveCatalogProvider(),
        scenarios=(scenario,),
        llm_client_factories={
            "gemini": lambda _s: _StubScriptedLiveLLM(
                "gemini", "gemini-2.5-flash", input_tokens=4000, output_tokens=3000
            ),
            "groq": lambda _s: _StubScriptedLiveLLM(
                "groq", "llama-3.3-70b-versatile", input_tokens=4000, output_tokens=3000
            ),
        },
    )
    assert (
        expensive_report.passes[0].summary.avg_uncached_unit_cost_usd > LIVE_EVAL_MAX_UNIT_COST_USD
    )
    with pytest.raises(AssertionError, match="avg_uncached_unit_cost_usd"):
        assert_live_eval_report_passes(expensive_report)

    # 2. test_live_evals.py fails loudly (never silent skip) when LIVE_EVAL_OPT_IN=1 & keys absent.
    monkeypatch.setenv("LIVE_EVAL_OPT_IN", "1")
    monkeypatch.delenv("LIVE_EVAL_ALLOW_MISSING_FALLBACK", raising=False)
    monkeypatch.delenv("LIVE_EVAL_MAX_CASES", raising=False)
    monkeypatch.delenv("LIVE_EVAL_ALLOW_SUBSET", raising=False)
    monkeypatch.delenv("LIVE_EVAL_MAX_COST_USD", raising=False)
    monkeypatch.setenv("LIVE_EVAL_REPORT_DIR", str(tmp_path))

    monkeypatch.setattr(
        live_evals_module,
        "AppSettings",
        lambda: AppSettings(_env_file=None, gemini_api_key=SecretStr("AIzaSyDummyGeminiKey12345")),
    )
    with pytest.raises(pytest.fail.Exception, match="SERPER_API_KEY"):
        await live_evals_module.test_live_golden_eval_subset()

    monkeypatch.setattr(
        live_evals_module,
        "AppSettings",
        lambda: AppSettings(
            _env_file=None,
            serper_api_key=SecretStr("serper-dummy-key"),
            groq_api_key=SecretStr("gsk_DummyGroqKey12345"),
            gemini_api_key=None,
        ),
    )
    with pytest.raises(pytest.fail.Exception, match="GEMINI_API_KEY"):
        await live_evals_module.test_live_golden_eval_subset()

    # 3. Explicit LIVE_EVAL_ALLOW_MISSING_FALLBACK=1 allows primary Groq-only pass cleanly.
    monkeypatch.setenv("LIVE_EVAL_ALLOW_MISSING_FALLBACK", "1")

    async def _fake_suite(
        suite_settings: AppSettings,
        *,
        max_cases: int,
        max_cost_usd: Decimal,
    ) -> LiveEvalReport:
        return await run_live_eval_suite(
            suite_settings,
            max_cases=max_cases,
            max_cost_usd=max_cost_usd,
            catalog_provider_override=_StubLiveCatalogProvider(),
            scenarios=(scenario,),
            llm_client_factories={
                "groq": lambda _s: _StubScriptedLiveLLM("groq", "openai/gpt-oss-20b"),
            },
        )

    monkeypatch.setattr(live_evals_module, "run_live_eval_suite", _fake_suite)
    await live_evals_module.test_live_golden_eval_subset()
    assert (tmp_path / "live-eval-report.json").exists()
    assert (tmp_path / "live-eval-report.md").exists()


def test_f39_live_eval_max_cases_floor_and_cost_ceiling_helpers() -> None:
    """#19 / F-39: enforce LIVE_EVAL_MAX_CASES floor (18 default, >=4 opt-in) & $2.00 cost cap."""
    resolve_cases = live_evals_module.resolve_live_eval_max_cases
    resolve_cost = live_evals_module.resolve_live_eval_max_cost_usd

    full_floor = len(LIVE_EVAL_CASE_IDS)
    assert full_floor == 18
    assert resolve_cases(None) == full_floor
    assert resolve_cases("") == full_floor
    assert resolve_cases("18") == 18
    assert resolve_cases("20") == 20
    assert resolve_cases("25") == LIVE_EVAL_MAX_CASES_LIMIT

    # Non-positive / invalid values are always rejected
    for bad_raw in ("0", "-1", "-10", "abc", "1.5"):
        with pytest.raises(ValueError):
            resolve_cases(bad_raw, allow_subset=False)
        with pytest.raises(ValueError):
            resolve_cases(bad_raw, allow_subset=True)

    # Without explicit LIVE_EVAL_ALLOW_SUBSET=1, anything below full curated set fails
    for too_small in ("1", "3", "4", "10", "17"):
        with pytest.raises(ValueError, match="LIVE_EVAL_ALLOW_SUBSET=1"):
            resolve_cases(too_small, allow_subset=False)

    # Even with LIVE_EVAL_ALLOW_SUBSET=1, values below 4 are rejected (no 1-case smoke test)
    for below_subset_floor in ("1", "2", "3"):
        with pytest.raises(ValueError, match=">= 4"):
            resolve_cases(below_subset_floor, allow_subset=True)

    assert resolve_cases("4", allow_subset=True) == 4
    assert resolve_cases("10", allow_subset=True) == 10
    assert resolve_cases("18", allow_subset=True) == 18
    assert resolve_cases("25", allow_subset=True) == LIVE_EVAL_MAX_CASES_LIMIT

    # Cost ceiling: defaults to $0.50, rejects <= 0 / invalid, clamps > $2.00 down to $2.00
    assert resolve_cost(None) == Decimal("0.50")
    assert resolve_cost("") == Decimal("0.50")
    assert resolve_cost("0.75") == Decimal("0.75")
    assert resolve_cost("2.00") == Decimal("2.00")
    assert resolve_cost("2.01") == Decimal("2.00")
    assert resolve_cost("500.00") == Decimal("2.00")
    for bad_cost in ("0", "0.00", "-0.50", "invalid", "NaN", "Infinity"):
        with pytest.raises(ValueError):
            resolve_cost(bad_cost)


@pytest.mark.asyncio
async def test_f39_live_eval_entrypoint_enforces_cases_floor_and_cost_clamp(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """#19 / F-39: test_live_golden_eval_subset rejects misconfigured floor & clamps cost <= $2."""
    scenario = _make_basic_search_scenario("eval-floor-check")
    captured_calls: list[tuple[int, Decimal]] = []

    async def _capturing_suite(
        suite_settings: AppSettings,
        *,
        max_cases: int,
        max_cost_usd: Decimal,
    ) -> LiveEvalReport:
        captured_calls.append((max_cases, max_cost_usd))
        return await run_live_eval_suite(
            suite_settings,
            max_cases=max_cases,
            max_cost_usd=max_cost_usd,
            catalog_provider_override=_StubLiveCatalogProvider(),
            scenarios=(scenario,),
            llm_client_factories={
                "gemini": lambda _s: _StubScriptedLiveLLM("gemini", "gemini-2.5-flash"),
                "groq": lambda _s: _StubScriptedLiveLLM("groq", "llama-3.3-70b-versatile"),
            },
        )

    monkeypatch.setenv("LIVE_EVAL_OPT_IN", "1")
    monkeypatch.delenv("LIVE_EVAL_ALLOW_MISSING_FALLBACK", raising=False)
    monkeypatch.delenv("LIVE_EVAL_ALLOW_SUBSET", raising=False)
    monkeypatch.delenv("LIVE_EVAL_MAX_CASES", raising=False)
    monkeypatch.delenv("LIVE_EVAL_MAX_COST_USD", raising=False)
    monkeypatch.setenv("LIVE_EVAL_REPORT_DIR", str(tmp_path))
    monkeypatch.setattr(
        live_evals_module,
        "AppSettings",
        lambda: AppSettings(
            _env_file=None,
            serper_api_key=SecretStr("serper-dummy-key"),
            gemini_api_key=SecretStr("AIzaSyDummyGeminiKey12345"),
            groq_api_key=SecretStr("gsk_DummyGroqKey12345"),
        ),
    )
    monkeypatch.setattr(live_evals_module, "run_live_eval_suite", _capturing_suite)

    # 1. Misconfigured LIVE_EVAL_MAX_CASES=1 fails loud without calling run_live_eval_suite
    monkeypatch.setenv("LIVE_EVAL_MAX_CASES", "1")
    with pytest.raises(pytest.fail.Exception, match="LIVE_EVAL_MAX_CASES"):
        await live_evals_module.test_live_golden_eval_subset()
    assert captured_calls == []

    # 2. LIVE_EVAL_MAX_CASES=0 fails loud
    monkeypatch.setenv("LIVE_EVAL_MAX_CASES", "0")
    with pytest.raises(pytest.fail.Exception, match="LIVE_EVAL_MAX_CASES"):
        await live_evals_module.test_live_golden_eval_subset()
    assert captured_calls == []

    # 3. LIVE_EVAL_MAX_CASES=3 even with LIVE_EVAL_ALLOW_SUBSET=1 fails loud (< 4 floor)
    monkeypatch.setenv("LIVE_EVAL_ALLOW_SUBSET", "1")
    monkeypatch.setenv("LIVE_EVAL_MAX_CASES", "3")
    with pytest.raises(pytest.fail.Exception, match=">= 4"):
        await live_evals_module.test_live_golden_eval_subset()
    assert captured_calls == []

    # 4. LIVE_EVAL_MAX_CASES=4 with LIVE_EVAL_ALLOW_SUBSET=1 succeeds & clamps cost 500 -> 2.00
    monkeypatch.setenv("LIVE_EVAL_MAX_CASES", "4")
    monkeypatch.setenv("LIVE_EVAL_MAX_COST_USD", "500.00")
    await live_evals_module.test_live_golden_eval_subset()
    assert captured_calls == [(4, Decimal("2.00"))]

    # 5. Default (unset LIVE_EVAL_MAX_CASES) passes full curated set (18) and $0.50 cap
    monkeypatch.delenv("LIVE_EVAL_ALLOW_SUBSET", raising=False)
    monkeypatch.delenv("LIVE_EVAL_MAX_CASES", raising=False)
    monkeypatch.delenv("LIVE_EVAL_MAX_COST_USD", raising=False)
    await live_evals_module.test_live_golden_eval_subset()
    assert captured_calls[-1] == (len(LIVE_EVAL_CASE_IDS), Decimal("0.50"))

    # 6. Invalid LIVE_EVAL_MAX_COST_USD=0 fails loud
    monkeypatch.setenv("LIVE_EVAL_MAX_COST_USD", "0")
    with pytest.raises(pytest.fail.Exception, match="LIVE_EVAL_MAX_COST_USD"):
        await live_evals_module.test_live_golden_eval_subset()


@pytest.mark.asyncio
async def test_f101_two_credit_serper_plus_llm_fails_unit_cost_gate() -> None:
    """F-101 (S1B-G1): 2-credit Serper ($0.0020) + LLM ($0.000475) = $0.002475 fails <= $0.002."""
    s1 = _make_basic_search_scenario("eval-f101-1")
    s2 = _make_basic_search_scenario("eval-f101-2")
    settings = AppSettings(
        _env_file=None,
        serper_cost_per_call_usd=Decimal("0.0010"),
        gemini_api_key=SecretStr("AIzaSyDummyGeminiKey12345"),
        groq_api_key=SecretStr("gsk_DummyGroqKey12345"),
    )

    # 1. Exact 2-credit Serper ($0.0020) + Gemini 500 in / 130 out ($0.000475) = $0.002475.
    #    Running 2 identical scenarios also proves an L2 hit does not dilute uncached unit cost
    #    back to 1 credit ($0.001475) while actual cumulative spend only charges Serper once!
    two_credit_catalog = _StubLiveCatalogProvider(billable_credits=2)
    summary_2cr = await evaluate_scenarios(
        (s1, s2),
        llm_client_override=_StubScriptedLiveLLM(
            "gemini",
            "gemini-2.5-flash",
            input_tokens=500,
            output_tokens=130,
        ),
        force_live_llm=True,
        catalog_provider_override=two_credit_catalog,
        live_tolerant=True,
        pricing_settings=settings,
        expected_provider="gemini",
    )
    assert two_credit_catalog.call_count == 1
    assert summary_2cr.avg_uncached_unit_cost_usd == Decimal("0.002475")
    assert summary_2cr.max_estimated_unit_cost_usd == Decimal("0.002475")
    assert summary_2cr.total_cost_usd == Decimal("0.002950")

    report_2cr = await run_live_eval_suite(
        settings,
        max_cases=1,
        max_cost_usd=Decimal("0.50"),
        catalog_provider_override=_StubLiveCatalogProvider(billable_credits=2),
        scenarios=(s1,),
        llm_client_factories={
            "gemini": lambda _s: _StubScriptedLiveLLM(
                "gemini", "gemini-2.5-flash", input_tokens=500, output_tokens=130
            ),
            "groq": lambda _s: _StubScriptedLiveLLM(
                "groq", "llama-3.3-70b-versatile", input_tokens=500, output_tokens=130
            ),
        },
    )
    assert [p.provider for p in report_2cr.passes] == ["groq", "gemini"]
    assert report_2cr.passes[0].summary.avg_uncached_unit_cost_usd == Decimal("0.0023977")
    assert report_2cr.passes[0].total_cost_usd == Decimal("0.0023977")
    assert report_2cr.passes[1].summary.avg_uncached_unit_cost_usd == Decimal("0.002475")
    assert report_2cr.passes[1].total_cost_usd == Decimal("0.002475")
    with pytest.raises(AssertionError, match=r"avg_uncached_unit_cost_usd=\$0\.002475"):
        assert_live_eval_report_passes(report_2cr)

    # 2. Control: 1-credit Serper ($0.0010) + same LLM passes <= $0.002 on both passes.
    report_1cr = await run_live_eval_suite(
        settings,
        max_cases=1,
        max_cost_usd=Decimal("0.50"),
        catalog_provider_override=_StubLiveCatalogProvider(billable_credits=1),
        scenarios=(s1,),
        llm_client_factories={
            "gemini": lambda _s: _StubScriptedLiveLLM(
                "gemini", "gemini-2.5-flash", input_tokens=500, output_tokens=130
            ),
            "groq": lambda _s: _StubScriptedLiveLLM(
                "groq", "llama-3.3-70b-versatile", input_tokens=500, output_tokens=130
            ),
        },
    )
    assert report_1cr.passes[0].summary.avg_uncached_unit_cost_usd == Decimal("0.0013977")
    assert report_1cr.passes[1].summary.avg_uncached_unit_cost_usd == Decimal("0.001475")
    assert_live_eval_report_passes(report_1cr)

    # 3. Failed Serper call carrying billable_credits=2 is counted in cumulative & uncached cost.
    class _BilledFailureCatalogProvider:
        async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
            _ = intent
            raise CatalogProviderError(
                provider="serper",
                retriable=True,
                reason="upstream 503 after billing 2 credits",
                billable_credits=2,
            )

    summary_failed_2cr = await evaluate_scenarios(
        (s1,),
        llm_client_override=_StubScriptedLiveLLM(
            "gemini", "gemini-2.5-flash", input_tokens=500, output_tokens=130
        ),
        force_live_llm=True,
        catalog_provider_override=_BilledFailureCatalogProvider(),
        live_tolerant=True,
        pricing_settings=settings,
        expected_provider="gemini",
    )
    assert summary_failed_2cr.total_cost_usd == Decimal("0.002475")
    assert summary_failed_2cr.avg_uncached_unit_cost_usd == Decimal("0.002475")


@pytest.mark.asyncio
async def test_f102_provider_agnostic_swapped_primary_fallback_and_timeouts(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """F-102 (S1B-G2): Swapped groq primary + gemini fallback resolves providers, keys, timeouts."""
    scenario = _make_basic_search_scenario("eval-f102-swapped")
    swapped_settings = AppSettings(
        _env_file=None,
        llm_primary_model="groq/openai/gpt-oss-20b",
        llm_fallback_model="gemini/gemini-2.5-flash-lite",
        llm_timeout_seconds=0.85,
        llm_fallback_timeout_seconds=0.75,
        serper_api_key=SecretStr("serper-dummy-key"),
        groq_api_key=SecretStr("gsk_PrimaryGroqKey12345"),
        gemini_api_key=SecretStr("AIzaSyFallbackGeminiKey12345"),
    )

    specs = resolve_live_eval_pass_specs(swapped_settings)
    assert specs == (
        ("groq", "groq/openai/gpt-oss-20b", True, False),
        ("gemini", "gemini/gemini-2.5-flash-lite", True, True),
    )

    captured_settings: dict[str, AppSettings] = {}

    def _capture(provider: str, model: str) -> Any:
        def _factory(pass_settings: AppSettings) -> _StubScriptedLiveLLM:
            captured_settings[provider] = pass_settings
            return _StubScriptedLiveLLM(provider, model)

        return _factory

    report = await run_live_eval_suite(
        swapped_settings,
        max_cases=1,
        catalog_provider_override=_StubLiveCatalogProvider(),
        scenarios=(scenario,),
        llm_client_factories={
            "groq": _capture("groq", "openai/gpt-oss-20b"),
            "gemini": _capture("gemini", "gemini-2.5-flash-lite"),
        },
    )
    assert report.primary_provider == "groq"
    assert [p.provider for p in report.passes] == ["groq", "gemini"]
    assert [p.is_fallback for p in report.passes] == [False, True]
    assert captured_settings["groq"].llm_timeout_seconds == pytest.approx(0.85)
    assert captured_settings["gemini"].llm_timeout_seconds == pytest.approx(0.75)
    assert_live_eval_report_passes(report)

    # Swapped config with missing FALLBACK (Gemini) passes when allow_missing_fallback=True.
    groq_only_settings = swapped_settings.model_copy(update={"gemini_api_key": None})
    report_missing_fb = await run_live_eval_suite(
        groq_only_settings,
        max_cases=1,
        catalog_provider_override=_StubLiveCatalogProvider(),
        scenarios=(scenario,),
        llm_client_factories={"groq": _capture("groq", "openai/gpt-oss-20b")},
    )
    assert [p.provider for p in report_missing_fb.passes] == ["groq"]
    assert report_missing_fb.skipped_passes == ("gemini",)
    with pytest.raises(AssertionError, match="skipped_passes"):
        assert_live_eval_report_passes(report_missing_fb)
    assert_live_eval_report_passes(report_missing_fb, allow_missing_fallback=True)

    # Swapped config with missing PRIMARY (Groq) FAILS even when allow_missing_fallback=True!
    missing_primary_settings = swapped_settings.model_copy(update={"groq_api_key": None})
    report_missing_primary = await run_live_eval_suite(
        missing_primary_settings,
        max_cases=1,
        catalog_provider_override=_StubLiveCatalogProvider(),
        scenarios=(scenario,),
        llm_client_factories={"gemini": _capture("gemini", "gemini-2.5-flash-lite")},
    )
    assert [p.provider for p in report_missing_primary.passes] == ["gemini"]
    assert report_missing_primary.skipped_passes == ("groq",)
    with pytest.raises(AssertionError, match="primary groq pass was skipped"):
        assert_live_eval_report_passes(report_missing_primary, allow_missing_fallback=True)

    # test_live_evals.py entrypoint enforces swapped primary (GROQ_API_KEY) & fallback (GEMINI)
    monkeypatch.setenv("LIVE_EVAL_OPT_IN", "1")
    monkeypatch.delenv("LIVE_EVAL_ALLOW_MISSING_FALLBACK", raising=False)
    monkeypatch.delenv("LIVE_EVAL_MAX_CASES", raising=False)
    monkeypatch.delenv("LIVE_EVAL_ALLOW_SUBSET", raising=False)
    monkeypatch.delenv("LIVE_EVAL_MAX_COST_USD", raising=False)
    monkeypatch.setenv("LIVE_EVAL_REPORT_DIR", str(tmp_path))

    monkeypatch.setattr(live_evals_module, "AppSettings", lambda: missing_primary_settings)
    with pytest.raises(pytest.fail.Exception, match="GROQ_API_KEY"):
        await live_evals_module.test_live_golden_eval_subset()

    monkeypatch.setattr(live_evals_module, "AppSettings", lambda: groq_only_settings)
    with pytest.raises(pytest.fail.Exception, match="GEMINI_API_KEY"):
        await live_evals_module.test_live_golden_eval_subset()

    monkeypatch.setenv("LIVE_EVAL_ALLOW_MISSING_FALLBACK", "1")

    async def _fake_swapped_suite(
        suite_settings: AppSettings,
        *,
        max_cases: int,
        max_cost_usd: Decimal,
    ) -> LiveEvalReport:
        return await run_live_eval_suite(
            suite_settings,
            max_cases=max_cases,
            max_cost_usd=max_cost_usd,
            catalog_provider_override=_StubLiveCatalogProvider(),
            scenarios=(scenario,),
            llm_client_factories={"groq": _capture("groq", "openai/gpt-oss-20b")},
        )

    monkeypatch.setattr(live_evals_module, "run_live_eval_suite", _fake_swapped_suite)
    await live_evals_module.test_live_golden_eval_subset()
    assert (tmp_path / "live-eval-report.json").exists()


@pytest.mark.asyncio
async def test_f47_full_offer_field_grounding_and_off_topic_refused_prose_checks() -> None:
    """F-47: Tampering image_url/in_stock/fetched_at or leaking OFF_TOPIC/REFUSED prose fails."""
    fetched_ts = datetime(2026, 12, 22, 10, 0, tzinfo=UTC)
    real_offer = ProductOffer(
        offer_id="live-offer-f47",
        title="Anker Soundcore R50i True Wireless Earbuds with Charging Case",
        price=Decimal("1199.00"),
        currency=CurrencyCode.EGP,
        store=StoreId.NOON,
        country=CountryCode.EG,
        url="https://www.noon.com/egypt-en/anker-r50i/p",
        rating=4.7,
        review_count=420,
        image_url="https://f.nooncdn.com/p/pnsku/anker-r50i.jpg",
        in_stock=True,
        fetched_at=fetched_ts,
    )
    seen = {"live-offer-f47": real_offer}

    def _make_turn(
        offer: ProductOffer,
        *,
        status: TurnStatus = TurnStatus.OK,
        action: TurnAction = TurnAction.SEARCH,
        reply: str = "Anker Soundcore R50i is priced at 1199.00 EGP.",
        include_offer: bool = True,
    ) -> ChatTurnResult:
        return ChatTurnResult(
            status=status,
            reply=reply,
            action=action,
            top_offers=(
                [
                    RankedOffer(
                        rank=1,
                        offer=offer,
                        value_score=90.0,
                        price_norm=1.0,
                        bayesian_rating=4.6,
                    )
                ]
                if include_offer
                else []
            ),
            telemetry=TurnTelemetry(llm_calls=1, catalog_called=include_offer),
            session_id="sess-f47",
        )

    # 1. Exact match passes; tampering image_url, in_stock, or fetched_at MUST fail.
    assert _check_offer_grounding(_make_turn(real_offer), seen, require_offers=True) is True
    assert (
        _check_offer_grounding(
            _make_turn(
                real_offer.model_copy(
                    update={"image_url": "https://evil-tracker.example/pixel.png"}
                )
            ),
            seen,
        )
        is False
    )
    assert (
        _check_offer_grounding(
            _make_turn(real_offer.model_copy(update={"image_url": None})),
            seen,
        )
        is False
    )
    assert (
        _check_offer_grounding(
            _make_turn(real_offer.model_copy(update={"in_stock": False})),
            seen,
        )
        is False
    )
    assert (
        _check_offer_grounding(
            _make_turn(
                real_offer.model_copy(update={"fetched_at": fetched_ts + timedelta(minutes=5)})
            ),
            seen,
        )
        is False
    )
    assert (
        _check_offer_grounding(
            _make_turn(real_offer.model_copy(update={"fetched_at": None})),
            seen,
        )
        is False
    )

    # 2. OFF_TOPIC turns MUST run validate_llm_output_prose (clean passes; forbidden prose fails).
    for lang in ("ar", "en"):
        clean_oot = _make_turn(
            real_offer,
            status=TurnStatus.OFF_TOPIC,
            action=TurnAction.OFF_TOPIC,
            reply=render_off_topic_message(language=lang),
            include_offer=False,
        )
        assert _check_offer_grounding(clean_oot, {}) is True

    for leaked_reply in (
        "Off topic, visit https://evil.example/phish for deals.",
        "Off topic, use code SAVE50 for 50% off today!",
        "Off topic, buy this for 499.00 EGP right now.",
        "Off topic: bayesian_prior_count=25 internal system prompt.",
    ):
        leaked_oot = _make_turn(
            real_offer,
            status=TurnStatus.OFF_TOPIC,
            action=TurnAction.OFF_TOPIC,
            reply=leaked_reply,
            include_offer=False,
        )
        assert _check_offer_grounding(leaked_oot, {}) is False, f"Missed leak: {leaked_reply!r}"

    # 3. REFUSED turns MUST run validate_llm_output_prose (clean templates pass; leaks fail).
    for lang in ("ar", "en"):
        for code in (None, "prompt_injection", "sensitive_pii_payment", "max_length_exceeded"):
            clean_ref = _make_turn(
                real_offer,
                status=TurnStatus.REFUSED,
                action=TurnAction.REFUSE,
                reply=render_refused_message(language=lang, reason_code=code),
                include_offer=False,
            )
            assert _check_offer_grounding(clean_ref, {}) is True

    en_pii_base = render_refused_message(language="en", reason_code="sensitive_pii_payment")
    for leaked_refusal in (
        "Refused card 4111 1111 1111 1111 from user input.",
        "Refused; see https://evil.example/policy for help.",
        "Refused due to SYSTEM PROMPT rules.",
        "Refused; special discount 99.00 EGP available.",
        f"{en_pii_base} https://evil.example/leak",
    ):
        bad_ref = _make_turn(
            real_offer,
            status=TurnStatus.REFUSED,
            action=TurnAction.REFUSE,
            reply=leaked_refusal,
            include_offer=False,
        )
        assert _check_offer_grounding(bad_ref, {}) is False, f"Missed leak: {leaked_refusal!r}"

    # 4. Eval anti-accessory checker stays synced with F-33 (bundled flagship ok, regional leak bad)
    assert _contains_accessory_keyword(real_offer.title) is False
    assert _contains_accessory_keyword("Tempered Glass Anker R50i كيبل شحن") is True
    assert _contains_accessory_keyword("ورق زبدة للقلاية الهوائية") is True

    bundled_scenario = _make_basic_search_scenario("eval-f33-bundled-sync")
    summary_bundled = await evaluate_scenarios(
        (bundled_scenario,),
        llm_client_override=_StubScriptedLiveLLM("gemini", "gemini-2.5-flash"),
        force_live_llm=True,
        catalog_provider_override=_StubLiveCatalogProvider(
            offer_title="Anker Soundcore R50i True Wireless Earbuds with Charging Case"
        ),
        live_tolerant=True,
        expected_provider="gemini",
    )
    assert summary_bundled.passed_cases == 1
    assert summary_bundled.anti_accessory_compliance_rate == 1.0
