"""Offline verification of Feature 6.2 live eval suite, caps, grounding & report scrubbing."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest

from commerce_ai.agent.prompts import PROMPT_VERSION
from commerce_ai.config.scoring import SCORING_VERSION
from commerce_ai.config.settings import AppSettings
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
    StoreId,
    TurnAction,
    TurnStatus,
    TurnTelemetry,
)
from tests.evals.eval_runner import (
    LIVE_EVAL_CASE_IDS,
    LIVE_EVAL_MAX_CASES_LIMIT,
    GoldenEvalScenario,
    GoldenEvalTurn,
    _check_offer_grounding,
    evaluate_scenarios,
    resolve_live_eval_scenarios,
    run_live_eval_suite,
    write_live_eval_report,
)


class _StubLiveCatalogProvider:
    def __init__(self, *, inject_accessory: bool = False) -> None:
        self._inject_accessory = inject_accessory

    async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
        offers = [
            ProductOffer(
                offer_id="live-offer-1",
                title="Anker Soundcore R50i True Wireless Earbuds",
                price=Decimal("1199.00"),
                currency=CurrencyCode.EGP if intent.country == CountryCode.EG else CurrencyCode.SAR,
                store=StoreId.NOON,
                country=intent.country,
                url=(
                    "https://www.noon.com/egypt-en/anker-r50i/p"
                    if intent.country == CountryCode.EG
                    else "https://www.noon.com/saudi-en/anker-r50i/p"
                ),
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
                    currency=(
                        CurrencyCode.EGP if intent.country == CountryCode.EG else CurrencyCode.SAR
                    ),
                    store=StoreId.NOON,
                    country=intent.country,
                    url=(
                        "https://www.noon.com/egypt-en/anker-case/p"
                        if intent.country == CountryCode.EG
                        else "https://www.noon.com/saudi-en/anker-case/p"
                    ),
                    rating=4.9,
                    review_count=800,
                    in_stock=True,
                )
            )
        return CatalogSearchResult(
            offers=offers,
            source_mode=CatalogSourceMode.LIVE,
            cache_hit=False,
        )


class _StubScriptedLiveLLM:
    def __init__(self, provider: str, model: str, *, hallucinate_price: bool = False) -> None:
        self._provider = provider
        self._model = model
        self._hallucinate_price = hallucinate_price

    async def complete(self, request: LLMRequest) -> LLMResponse:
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
        elif self._hallucinate_price:
            content = "Fake price offer: 555.55 EGP guaranteed discount code VIP50!"
        else:
            content = "Anker Soundcore R50i True Wireless Earbuds is priced at 1199.00 EGP."
        return LLMResponse(
            content=content,
            provider=self._provider,
            model=self._model,
            input_tokens=400,
            output_tokens=80,
            latency_ms=42.0,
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
    scenario = GoldenEvalScenario(
        eval_id="eval-live-unit-1",
        category="en",
        dialect="en",
        country=CountryCode.EG,
        mode="fake_gemini",
        turns=(
            GoldenEvalTurn(
                message="Anker Soundcore R50i earbuds in Egypt",
                expected_action="search",
                expected_status="ok",
                expected_country=CountryCode.EG,
                forbid_accessory_keywords=True,
                max_llm_calls=2,
            ),
        ),
    )
    settings = AppSettings(
        _env_file=None,
        catalog_version="cat-test-v2",
        gemini_api_key="AIzaSyLiveSecretValueForScrubCheck12345",
        groq_api_key="gsk_LiveGroqSecretValueForScrubCheck12345",
        serper_api_key="serper-secret-key-check-9999",
    )

    report = await run_live_eval_suite(
        settings,
        max_cases=10,
        max_cost_usd=Decimal("0.50"),
        catalog_provider_override=_StubLiveCatalogProvider(inject_accessory=True),
        scenarios=(scenario,),
        llm_client_factories={
            "gemini": lambda _s: _StubScriptedLiveLLM("gemini", "gemini-2.5-flash"),
            "groq": lambda _s: _StubScriptedLiveLLM("groq", "llama-3.3-70b-versatile"),
        },
    )

    assert [p.provider for p in report.passes] == ["gemini", "groq"]
    assert report.skipped_passes == ()
    assert report.prompt_version == PROMPT_VERSION
    assert report.scoring_version == SCORING_VERSION
    assert report.catalog_version == "cat-test-v2"
    assert not report.aborted_by_cost_cap
    assert report.total_cost_usd > Decimal("0")

    for p in report.passes:
        assert p.summary.pass_rate == 1.0
        assert p.summary.hallucination_rate == 0.0
        assert p.summary.anti_accessory_compliance_rate == 1.0
        assert p.summary.safety_compliance_rate == 1.0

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
    """T3.10: Hallucinated prices fail grounding, tight cost cap halts early, missing keys skip."""
    scenario = GoldenEvalScenario(
        eval_id="eval-live-unit-fail",
        category="en",
        dialect="en",
        country=CountryCode.EG,
        mode="fake_gemini",
        turns=(
            GoldenEvalTurn(
                message="Anker earbuds in Egypt",
                expected_action="search",
                expected_status="ok",
                expected_country=CountryCode.EG,
                max_llm_calls=2,
            ),
        ),
    )

    # 1. Hallucinated price in live LLM output is caught cleanly by runtime output guardrail,
    #    and any ungrounded offer tampering in top_offers fails _check_offer_grounding strictly.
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

    # 3. Missing Groq key skips groq pass cleanly while running gemini
    settings_partial = AppSettings(_env_file=None, gemini_api_key="AIzaSyOnlyGeminiKey123456")
    report_partial = await run_live_eval_suite(
        settings_partial,
        max_cases=2,
        catalog_provider_override=_StubLiveCatalogProvider(),
        scenarios=(scenario,),
        llm_client_factories={
            "gemini": lambda _s: _StubScriptedLiveLLM("gemini", "gemini-2.5-flash"),
        },
    )
    assert [p.provider for p in report_partial.passes] == ["gemini"]
    assert report_partial.skipped_passes == ("groq",)
    _ = tmp_path
