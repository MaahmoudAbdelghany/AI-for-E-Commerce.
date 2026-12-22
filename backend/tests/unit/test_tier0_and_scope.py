"""Offline unit tests for zero-extra-call scope classification and Tier-0 rule router."""

from __future__ import annotations

import json
import time
from decimal import Decimal

from commerce_ai.adapters.llm import FakeLLMClient
from commerce_ai.agent.intent import extract_turn_intent
from commerce_ai.agent.templates import (
    render_greeting_message,
    render_off_topic_message,
    render_store_support_message,
    render_thanks_message,
)
from commerce_ai.agent.tier0 import try_resolve_tier0
from commerce_ai.domain.models import (
    CountryCode,
    CurrencyCode,
    IntentScope,
    ProductOffer,
    RankedOffer,
    SearchIntent,
    StoreFilter,
    StoreId,
    TurnAction,
)


def _prior_intent(
    *,
    query: str = "سماعه انكر",
    country: CountryCode = CountryCode.EG,
    store: StoreFilter = StoreFilter.BOTH,
    max_budget: Decimal | None = Decimal("2000.00"),
    language: str = "ar",
) -> SearchIntent:
    lang = "ar" if language == "ar" else "en"
    return SearchIntent(
        query=query,
        country=country,
        store=store,
        max_budget=max_budget,
        language=lang,
    )


def _prior_offers() -> list[RankedOffer]:
    offer_1 = ProductOffer(
        offer_id="eg-amazon-anker-r50i",
        title="Anker Soundcore R50i",
        price=Decimal("1199.00"),
        currency=CurrencyCode.EGP,
        store=StoreId.AMAZON,
        country=CountryCode.EG,
        url="https://www.amazon.eg/dp/B0C3ANKEG1",
        rating=4.6,
        review_count=890,
    )
    offer_2 = ProductOffer(
        offer_id="eg-noon-anker-l4nc",
        title="Anker Soundcore Liberty 4 NC",
        price=Decimal("3299.00"),
        currency=CurrencyCode.EGP,
        store=StoreId.NOON,
        country=CountryCode.EG,
        url="https://www.noon.com/egypt-ar/anker-l4nc/N70010001A/p/",
        rating=4.7,
        review_count=620,
    )
    return [
        RankedOffer(
            rank=1,
            offer=offer_1,
            value_score=91.0,
            price_norm=1.0,
            bayesian_rating=4.58,
            match_reasons=("best_overall_value",),
        ),
        RankedOffer(
            rank=2,
            offer=offer_2,
            value_score=80.0,
            price_norm=0.4,
            bayesian_rating=4.67,
            match_reasons=("top_bayesian_rating",),
        ),
    ]


async def test_call1_scope_schema_and_legacy_backward_compatibility() -> None:
    """T1.1 — Call #1 parses scope within 1 LLM call (max_tokens=350) & supports legacy JSON."""
    fake = FakeLLMClient(
        responses=[
            json.dumps(
                {
                    "scope": "store_support",
                    "action": "search",
                    "query": "order status",
                    "language": "en",
                }
            ),
            json.dumps(
                {
                    "scope": "out_of_scope",
                    "action": "off_topic",
                    "language": "ar",
                }
            ),
            # Legacy JSON omitting "scope"
            json.dumps(
                {
                    "action": "search",
                    "query": "Sony WH-1000XM5",
                    "country": "SA",
                    "store": "noon",
                    "language": "en",
                }
            ),
            json.dumps({"action": "off_topic", "language": "en"}),
        ]
    )

    support_res = await extract_turn_intent(
        "My package from seller was delayed for 5 days",
        default_country=CountryCode.EG,
        llm_client=fake,
    )
    assert support_res.llm_calls_used == 1
    assert support_res.tier_used == "tier1"
    assert support_res.scope == IntentScope.STORE_SUPPORT
    assert support_res.action == TurnAction.OFF_TOPIC
    assert support_res.intent is None
    assert fake.requests[0].max_tokens == 350
    assert "NEVER SAY RULES" in fake.requests[0].messages[0].content

    oos_res = await extract_turn_intent(
        "أيهما أفضل في السفر أوروبا أم آسيا؟",
        default_country=CountryCode.EG,
        llm_client=fake,
    )
    assert oos_res.llm_calls_used == 1
    assert oos_res.scope == IntentScope.OUT_OF_SCOPE
    assert oos_res.action == TurnAction.OFF_TOPIC

    legacy_search = await extract_turn_intent(
        "Sony WH-1000XM5 in Saudi from Noon",
        default_country=CountryCode.EG,
        llm_client=fake,
    )
    assert legacy_search.llm_calls_used == 1
    assert legacy_search.scope == IntentScope.SHOPPING
    assert legacy_search.action == TurnAction.SEARCH
    assert legacy_search.intent is not None
    assert legacy_search.intent.query == "Sony WH-1000XM5"

    legacy_off = await extract_turn_intent(
        "explain quantum entanglement briefly",
        default_country=CountryCode.EG,
        llm_client=fake,
    )
    assert legacy_off.llm_calls_used == 1
    assert legacy_off.scope == IntentScope.OUT_OF_SCOPE
    assert legacy_off.action == TurnAction.OFF_TOPIC
    assert fake.call_count == 4


async def test_bilingual_scope_rules_and_templates() -> None:
    """T1.2 — Bilingual out_of_scope vs store_support vs shopping store search."""
    spy_llm = FakeLLMClient()

    oos_ar = await extract_turn_intent(
        "اكتبلي مقال عن الفضاء",
        default_country=CountryCode.EG,
        llm_client=spy_llm,
    )
    assert oos_ar.action == TurnAction.OFF_TOPIC
    assert oos_ar.scope == IntentScope.OUT_OF_SCOPE
    assert oos_ar.tier_used == "tier0"
    assert oos_ar.llm_calls_used == 0
    assert "مساعد تسوق" in render_off_topic_message(language="ar")

    oos_en = await extract_turn_intent(
        "write an essay about robotics",
        default_country=CountryCode.AE,
        llm_client=spy_llm,
    )
    assert oos_en.action == TurnAction.OFF_TOPIC
    assert oos_en.scope == IntentScope.OUT_OF_SCOPE
    assert oos_en.llm_calls_used == 0
    assert "shopping assistant" in render_off_topic_message(language="en").lower()

    sup_ar = await extract_turn_intent(
        "تتبع طلبي في نون",
        default_country=CountryCode.EG,
        llm_client=spy_llm,
    )
    assert sup_ar.action == TurnAction.OFF_TOPIC
    assert sup_ar.scope == IntentScope.STORE_SUPPORT
    assert sup_ar.tier_used == "tier0"
    assert sup_ar.llm_calls_used == 0
    assert "خدمة عملاء نون أو أمازون" in render_store_support_message(language="ar")

    sup_ar_return = await extract_turn_intent(
        "عايز أرجع طلب من نون",
        default_country=CountryCode.SA,
        llm_client=spy_llm,
    )
    assert sup_ar_return.action == TurnAction.OFF_TOPIC
    assert sup_ar_return.scope == IntentScope.STORE_SUPPORT
    assert sup_ar_return.llm_calls_used == 0

    sup_en = await extract_turn_intent(
        "refund my Amazon order",
        default_country=CountryCode.AE,
        llm_client=spy_llm,
    )
    assert sup_en.action == TurnAction.OFF_TOPIC
    assert sup_en.scope == IntentScope.STORE_SUPPORT
    assert sup_en.llm_calls_used == 0
    assert "Noon or Amazon customer support" in render_store_support_message(language="en")

    # Zero LLM calls were triggered by Tier-0 off_topic / store_support turns
    assert spy_llm.call_count == 0

    # Store name inside a shopping query must remain SHOPPING (never misrouted to store_support)
    shop_noon = await extract_turn_intent(
        "عايز سماعة من نون",
        default_country=CountryCode.EG,
        llm_client=None,
    )
    assert shop_noon.action == TurnAction.SEARCH
    assert shop_noon.scope == IntentScope.SHOPPING
    assert shop_noon.intent is not None
    assert shop_noon.intent.store == StoreFilter.NOON


def test_tier0_greetings_thanks_followups_and_latency() -> None:
    """T1.4 & NFR2 — Tier-0 resolves greetings, thanks, and valid follow-ups in < 5ms."""
    # Pure greetings & thanks
    g_ar = try_resolve_tier0("مرحبا", default_country=CountryCode.EG)
    assert g_ar is not None
    assert g_ar.action == TurnAction.CLARIFY
    assert g_ar.tier_used == "tier0"
    assert g_ar.llm_calls_used == 0
    assert g_ar.clarification_question == render_greeting_message(language="ar")

    g_en = try_resolve_tier0("Hello!", default_country=CountryCode.EG)
    assert g_en is not None
    assert g_en.clarification_question == render_greeting_message(language="en")

    t_ar = try_resolve_tier0("شكراً جزيلاً", default_country=CountryCode.EG)
    assert t_ar is not None
    assert t_ar.action == TurnAction.CLARIFY
    assert t_ar.clarification_question == render_thanks_message(language="ar")

    t_en = try_resolve_tier0("Thank you so much!", default_country=CountryCode.EG)
    assert t_en is not None
    assert t_en.clarification_question == render_thanks_message(language="en")

    prior = _prior_intent(country=CountryCode.EG, max_budget=Decimal("2000.00"))
    offers = _prior_offers()

    # Country switch clears stale cross-currency EGP budget
    switch_sa = try_resolve_tier0(
        "بدّل للسعودية",
        default_country=CountryCode.EG,
        prior_intent=prior,
        prior_offers=offers,
    )
    assert switch_sa is not None
    assert switch_sa.action == TurnAction.SEARCH
    assert switch_sa.intent is not None
    assert switch_sa.intent.country == CountryCode.SA
    assert switch_sa.intent.max_budget is None
    assert switch_sa.intent.query == prior.query

    # Store switch keeps query & budget
    noon_only = try_resolve_tier0(
        "نون بس",
        default_country=CountryCode.EG,
        prior_intent=prior,
        prior_offers=offers,
    )
    assert noon_only is not None
    assert noon_only.intent is not None
    assert noon_only.intent.store == StoreFilter.NOON
    assert noon_only.intent.max_budget == Decimal("2000.00")

    # Bare "أرخص" with price anchor tightens to 0.80 * anchor (2000.00 -> 1600.00)
    cheaper_bare = try_resolve_tier0(
        "أرخص",
        default_country=CountryCode.EG,
        prior_intent=prior,
        prior_offers=offers,
    )
    assert cheaper_bare is not None
    assert cheaper_bare.intent is not None
    assert cheaper_bare.intent.max_budget == Decimal("1600.00")

    # Bare "أرخص" using max offer price when prior_intent.max_budget is None (3299 * 0.80 = 2639.20)
    cheaper_from_offers = try_resolve_tier0(
        "أرخص",
        default_country=CountryCode.EG,
        prior_intent=_prior_intent(max_budget=None),
        prior_offers=offers,
    )
    assert cheaper_from_offers is not None
    assert cheaper_from_offers.intent is not None
    assert cheaper_from_offers.intent.max_budget == Decimal("2639.20")

    # Explicit budget "أرخص تحت ٢٠٠٠"
    cheaper_explicit = try_resolve_tier0(
        "أرخص تحت ٢٠٠٠",
        default_country=CountryCode.EG,
        prior_intent=_prior_intent(max_budget=Decimal("3500.00")),
    )
    assert cheaper_explicit is not None
    assert cheaper_explicit.intent is not None
    assert cheaper_explicit.intent.max_budget == Decimal("2000.00")

    # Pure compare follow-up
    cmp_res = try_resolve_tier0(
        "قارن الأول والتاني",
        default_country=CountryCode.EG,
        prior_intent=prior,
        prior_offers=offers,
    )
    assert cmp_res is not None
    assert cmp_res.action == TurnAction.COMPARE
    assert cmp_res.intent == prior
    assert cmp_res.llm_calls_used == 0

    # Performance bound: < 5ms per Tier-0 call (average across 50 iterations well under 5ms)
    start = time.perf_counter()
    for _ in range(50):
        try_resolve_tier0("أرخص", default_country=CountryCode.EG, prior_intent=prior)
    avg_ms = ((time.perf_counter() - start) * 1000.0) / 50.0
    assert avg_ms < 5.0


def test_tier0_strict_escalation_never_guesses_on_ambiguity() -> None:
    """R5 & T3.2 — Combined greeting+product, missing prior_intent/anchor, or extra words."""
    prior = _prior_intent(max_budget=None)

    # Greeting + product search must NOT collapse to greeting
    assert (
        try_resolve_tier0(
            "السلام عليكم عايز سماعة بلوتوث",
            default_country=CountryCode.EG,
            prior_intent=prior,
        )
        is None
    )

    # Store/budget refinement without prior_intent must escalate
    assert try_resolve_tier0("نون بس", default_country=CountryCode.EG, prior_intent=None) is None
    assert try_resolve_tier0("أرخص", default_country=CountryCode.EG, prior_intent=None) is None

    # Bare "أرخص" with prior_intent.max_budget=None and empty prior_offers must NOT guess
    assert (
        try_resolve_tier0(
            "أرخص",
            default_country=CountryCode.EG,
            prior_intent=prior,
            prior_offers=(),
        )
        is None
    )

    # Country change + bare "أرخص" (without explicit new-currency number) must NOT guess
    assert (
        try_resolve_tier0(
            "بدّل للسعودية أرخص",
            default_country=CountryCode.EG,
            prior_intent=_prior_intent(country=CountryCode.EG, max_budget=Decimal("2000.00")),
        )
        is None
    )

    # Unresolved product tokens alongside refinement must escalate to Tier-1
    assert (
        try_resolve_tier0(
            "سماعة سوني في السعودية",
            default_country=CountryCode.EG,
            prior_intent=prior,
        )
        is None
    )
    assert (
        try_resolve_tier0(
            "قارن بين آيفون 15 وسامسونج S24",
            default_country=CountryCode.EG,
            prior_intent=prior,
        )
        is None
    )


def test_f34_and_f37_tier0_negation_lower_bound_products_and_store_support() -> None:
    """F-34 & F-37 — Tier-0 never inverts negations/min-prices, allows products, catches support."""
    prior = _prior_intent(country=CountryCode.EG, max_budget=Decimal("2000.00"))
    offers = _prior_offers()

    # F-34a: Arabic/English negations must bypass Tier-0 (never invert to positive filters)
    for negated in (
        "غير نون",
        "غير السعودية",
        "غير أمازون",
        "مش نون",
        "بدون نون",
        "not noon",
        "except amazon",
    ):
        assert (
            try_resolve_tier0(
                negated,
                default_country=CountryCode.EG,
                prior_intent=prior,
                prior_offers=offers,
            )
            is None
        ), f"Negation {negated!r} must bypass Tier-0"

    # Explicit change-to with preposition ('غير للسعودية') still works cleanly
    explicit_switch = try_resolve_tier0(
        "غير للسعودية",
        default_country=CountryCode.EG,
        prior_intent=prior,
        prior_offers=offers,
    )
    assert explicit_switch is not None
    assert explicit_switch.intent is not None
    assert explicit_switch.intent.country == CountryCode.SA
    assert explicit_switch.intent.max_budget is None

    # F-34b: Minimum / lower-bound prices must NEVER become max_budget in Tier-0
    for min_price in (
        "from 500 SAR",
        "from 20000 EGP",
        "من 500 ريال",
        "فوق 2000 جنيه",
        "above 500 AED",
        "over 1000 EGP",
        "أكثر من 2000 جنيه",
    ):
        assert (
            try_resolve_tier0(
                min_price,
                default_country=CountryCode.EG,
                prior_intent=prior,
                prior_offers=offers,
            )
            is None
        ), f"Lower-bound price {min_price!r} must not become max_budget"

    # F-34c: Real shopping products must NOT be hard-blocked by OFF_TOPIC_PATTERNS
    for product_query in (
        "digital weather station",
        "جهاز قياس درجة الحرارة",
        "air fryer recipe book",
        "kids homework desk",
    ):
        assert (
            try_resolve_tier0(
                product_query,
                default_country=CountryCode.EG,
                prior_intent=None,
            )
            is None
        ), f"Shopping product {product_query!r} was falsely blocked by Tier-0"

    # Genuine off-topic queries (incl. essays mentioning countries & Python 3+) stay OFF_TOPIC
    for oos_query in (
        "What is the weather forecast today?",
        "كم درجة الحرارة اليوم في القاهرة",
        "compare Python vs Java",
        "write code for Python 3+",
        "write an essay about Egypt",
        "اكتبلي مقال عن مصر",
    ):
        res = try_resolve_tier0(oos_query, default_country=CountryCode.EG, prior_intent=prior)
        assert res is not None, f"Expected Tier-0 OFF_TOPIC for {oos_query!r}"
        assert res.action == TurnAction.OFF_TOPIC
        assert res.scope == IntentScope.OUT_OF_SCOPE

    # F-37: Regional EG/Gulf/EN order/delivery phrases route to STORE_SUPPORT
    for support_query in (
        "الأوردر اتأخر",
        "طلبي ما وصل",
        "طلبي من نون ما وصلش",
        "طلبي من نون ما وصلش لحد دلوقتي",
        "طلبي ما وصل من أمازون",
        "where is my package",
    ):
        res = try_resolve_tier0(support_query, default_country=CountryCode.EG, prior_intent=prior)
        assert res is not None, f"Expected Tier-0 STORE_SUPPORT for {support_query!r}"
        assert res.action == TurnAction.OFF_TOPIC
        assert res.scope == IntentScope.STORE_SUPPORT
