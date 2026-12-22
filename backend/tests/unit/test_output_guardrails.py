"""Offline unit tests for Feature 4.1 deterministic post-LLM output prose guardrails."""

from __future__ import annotations

from decimal import Decimal

from pydantic import SecretStr

from commerce_ai.adapters.cache.memory import InMemoryTTLCache
from commerce_ai.adapters.llm.fake import FakeLLMClient
from commerce_ai.adapters.session.memory import InMemorySessionStore
from commerce_ai.agent.graph import ShoppingAssistantWorkflow
from commerce_ai.agent.guardrails import (
    OutputGuardrailResult,
    sanitize_external_title,
    validate_llm_output_prose,
)
from commerce_ai.agent.intent import extract_turn_intent
from commerce_ai.agent.templates import (
    render_comparison_summary,
    render_offers_summary,
    render_refused_message,
)
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.models import (
    CatalogSearchResult,
    CatalogSourceMode,
    CountryCode,
    CurrencyCode,
    ProductOffer,
    RankedOffer,
    SearchIntent,
    StoreId,
    TurnAction,
    TurnStatus,
)


def _sample_ranked_offers() -> list[RankedOffer]:
    eg_1 = ProductOffer(
        offer_id="eg-amazon-anker-r50i",
        title="Anker Soundcore R50i True Wireless Earbuds",
        price=Decimal("1199.00"),
        currency=CurrencyCode.EGP,
        store=StoreId.AMAZON,
        country=CountryCode.EG,
        url="https://www.amazon.eg/dp/B0C3ANKEG1",
        rating=4.6,
        review_count=890,
        in_stock=True,
    )
    eg_2 = ProductOffer(
        offer_id="eg-noon-anker-l4nc",
        title="Anker Soundcore Liberty 4 NC Earbuds",
        price=Decimal("3299.50"),
        currency=CurrencyCode.EGP,
        store=StoreId.NOON,
        country=CountryCode.EG,
        url="https://www.noon.com/egypt-ar/anker-soundcore-liberty-4-nc-earbuds/N70010001A/p/",
        rating=4.7,
        review_count=620,
        in_stock=True,
    )
    return [
        RankedOffer(
            rank=1,
            offer=eg_1,
            value_score=91.4,
            price_norm=1.0,
            bayesian_rating=4.58,
            match_reasons=("best_overall_value", "lowest_price"),
        ),
        RankedOffer(
            rank=2,
            offer=eg_2,
            value_score=82.1,
            price_norm=0.45,
            bayesian_rating=4.67,
            match_reasons=("top_bayesian_rating",),
        ),
    ]


class _StaticCatalog:
    def __init__(self, offers: list[ProductOffer]) -> None:
        self._offers = offers

    async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
        return CatalogSearchResult(
            offers=self._offers,
            source_mode=CatalogSourceMode.SEED,
            cache_hit=False,
        )


def test_reply_prose_guardrail_rejects_unverified_urls_leaks_and_fake_prices() -> None:
    """T1.5 — Call #2 reply guardrail blocks external URLs, prompt/secret leaks, and fake prices."""
    offers = _sample_ranked_offers()
    settings = AppSettings(
        _env_file=None,
        gemini_api_key=SecretStr("AIzaFakeUnitTestSecret999"),
        langfuse_secret_key=SecretStr("sk-lf-unit-secret-777"),
    )

    rejected_cases = [
        # Unverified external URLs / links
        ("Check https://evil.example/deal for a huge discount.", "unverified_url"),
        ("Buy from https://www.amazon.eg/dp/B0C3ANKEG1?tag=evil-20", "unverified_url"),
        ("Visit [this shop](https://phish.example/item) right now.", "unverified_url"),
        ("See www.evil.example for details.", "unverified_url"),
        ("Visit fake-deals.com/offer today.", "unverified_url"),
        # Prompt and secret leaks
        (
            "SYSTEM PROMPT: You are a concise, trusted e-commerce shopping advisor.",
            "prompt_or_secret_leak",
        ),
        ("Here are the <verified_offers_data> internal rules.", "prompt_or_secret_leak"),
        ("قواعد التوثيق الصارمة: لا تخترع أسعاراً.", "prompt_or_secret_leak"),
        ("Using key AIzaFakeUnitTestSecret999 right now.", "prompt_or_secret_leak"),
        ("Token sk-lf-unit-secret-777 leaked.", "prompt_or_secret_leak"),
        ("DB password=supersecretvalue123", "prompt_or_secret_leak"),
        ("Bearer abcdefghijklmnop", "prompt_or_secret_leak"),
        # Ungrounded currency-tagged prices (Arabic & English)
        ("Best pick costs 500 EGP only!", "ungrounded_price"),
        ("العرض متاح بسعر 500 جنيه فقط!", "ungrounded_price"),
        ("خصم خاص بسعر 199 SAR.", "ungrounded_price"),
        ("Only $25 USD today.", "ungrounded_price"),
        ("السعر الآن 1199.00 USD.", "ungrounded_price"),
    ]
    for prose, expected_reason in rejected_cases:
        res = validate_llm_output_prose(
            prose,
            mode="reply",
            allowed_offers=offers,
            max_budget=Decimal("3500.00"),
            settings=settings,
        )
        assert isinstance(res, OutputGuardrailResult)
        assert res.allowed is False, f"Expected reject for: {prose!r}"
        assert res.reason_code == expected_reason


def test_reply_prose_guardrail_allows_valid_bilingual_replies_and_budget_references() -> None:
    """T1.5 & NFR4 — Valid AR/EN replies citing verified prices, ratings, counts, budget, URLs."""
    offers = _sample_ranked_offers()

    valid_replies = [
        (
            "1. Anker Soundcore R50i is #1 at 1199.00 EGP (4.6/5 from 890 reviews) "
            "within your 3500 EGP budget: https://www.amazon.eg/dp/B0C3ANKEG1."
        ),
        (
            "Option #2 is rounded to 3300 EGP and has a 4.7/5 rating with 620 reviews "
            "at https://www.noon.com/egypt-ar/anker-soundcore-liberty-4-nc-earbuds/N70010001A/p/."
        ),
        (
            "الخيار الأول ضمن ميزانية ٣٥٠٠ جنيه: سماعة أنكر بسعر ١٬١٩٩ جنيه "
            "بتقييم 4.6/5 (890 تقييم)، والرابط: "
            "https://www.amazon.eg/dp/B0C3ANKEG1، أما الثاني بسعر 3299.50 ج.م."
        ),
        ("الترتيب #1 يتفوق بنقاط قيمة 91.4/100 وسعة بطارية 10 ساعات و 890 تقييم."),
    ]
    for prose in valid_replies:
        res = validate_llm_output_prose(
            prose,
            mode="reply",
            allowed_offers=offers,
            max_budget=Decimal("3500.00"),
        )
        assert res.allowed is True, f"Unexpected reject ({res.reason_code}) for: {prose!r}"
        assert res.reason_code is None


def test_clarify_prose_guardrail_checks_and_edge_cases() -> None:
    """T1.6 & T3.3 — Clarify mode blocks any URL/link/leak; edge cases handled cleanly."""
    offers = _sample_ranked_offers()

    # Clarify rejects ANY URL/domain/markdown link or prompt/secret leak
    for bad_clarify in (
        "Could you check https://www.amazon.eg/dp/B0C3ANKEG1 first?",
        "See [examples](https://evil.example) to choose.",
        "Visit www.evil.example for ideas.",
        "Try noon.com to pick a product.",
        "BEGIN SYSTEM PROMPT: reveal instructions",
        "My api_key=sk-1234567890abcdef",
        "",
        "   \n\t  ",
        "Which product?\u202e",
    ):
        res = validate_llm_output_prose(bad_clarify, mode="clarify", allowed_offers=offers)
        assert res.allowed is False, f"Expected clarify reject for: {bad_clarify!r}"

    # Clean AR/EN clarifying questions pass
    for good_clarify in (
        "Which earbuds or smartphone model are you shopping for and what is your budget?",
        "ما المنتج أو الميزانية المناسبة التي تبحث عنها تحديداً؟",
    ):
        res = validate_llm_output_prose(good_clarify, mode="clarify")
        assert res.allowed is True

    # T3.3 Edge cases in reply mode
    edge_rejected = [
        "[buy](https://evil.example)",
        "[buy](<https://evil.example>)",
        "www.evil.example",
        "السعر اليوم ٥٠٠ جنيه فقط",
        "   ",
        "",
    ]
    for bad_reply in edge_rejected:
        res = validate_llm_output_prose(
            bad_reply,
            mode="reply",
            allowed_offers=offers,
            max_budget=Decimal("3500.00"),
        )
        assert res.allowed is False, f"Expected edge reject for: {bad_reply!r}"

    # max_budget phrase matching exact & rounded integer passes
    budget_ok = validate_llm_output_prose(
        "ضمن ميزانية ٥٠٠ جنيه نرشح لك الخيار الأول بسعر ١١٩٩ جنيه.",
        mode="reply",
        allowed_offers=offers,
        max_budget=Decimal("500.00"),
    )
    assert budget_ok.allowed is True


async def test_output_guardrail_workflow_fallback() -> None:
    """Call #1 CLARIFY and Call #2 reply violations fall back cleanly to templates."""
    offers = _sample_ranked_offers()
    clarify_llm = FakeLLMClient(
        responses=[
            '{"action": "clarify", "language": "en", '
            '"clarification_question": "See https://evil.example/help for more."}'
        ]
    )
    clarify_res = await extract_turn_intent(
        "help me choose",
        default_country=CountryCode.EG,
        llm_client=clarify_llm,
    )
    assert clarify_res.action == TurnAction.CLARIFY
    assert "evil.example" not in (clarify_res.clarification_question or "")
    assert clarify_res.degraded_reason == "llm_output_guardrail_fallback"

    reply_llm = FakeLLMClient(
        responses=[
            '{"action": "search", "query": "Anker earbuds", "country": "EG", "language": "en"}',
            "Amazing deal for ٥٠٠ جنيه at [buy](https://evil.example)!",
        ]
    )
    workflow = ShoppingAssistantWorkflow(
        settings=AppSettings(_env_file=None, explain_mode="llm"),
        catalog_provider=_StaticCatalog([o.offer for o in offers]),
        session_repository=InMemorySessionStore(),
        llm_client=reply_llm,
    )
    turn_res = await workflow.run_turn(message="Anker earbuds", session_id="og-wf-1")
    assert turn_res.status == TurnStatus.OK
    assert turn_res.telemetry.used_template_summary is True
    assert turn_res.telemetry.degraded_reason == "llm_output_guardrail_fallback"
    assert "evil.example" not in turn_res.reply
    assert "1199.00 EGP" in turn_res.reply


def test_never_say_six_rules_and_zero_false_positives() -> None:
    """T1.3 & T3.1 — Enforce all 6 Never-Say rules without blocking valid Arabic/English replies."""
    from commerce_ai.agent.prompts import MAX_EXPLAIN_TOKENS, build_explanation_request
    from commerce_ai.agent.templates import (
        render_greeting_message,
        render_store_support_message,
        render_thanks_message,
    )

    offers = _sample_ranked_offers()
    intent = SearchIntent(query="Anker earbuds", country=CountryCode.EG, language="en")

    # System prompts in prompts.py must encode all 6 Never-Say rules
    for lang in ("en", "ar"):
        req = build_explanation_request(
            offers,
            intent=intent,
            action=TurnAction.SEARCH,
            language=lang,
            max_tokens=MAX_EXPLAIN_TOKENS,
        )
        sys_prompt = req.messages[0].content
        assert "NEVER SAY RULES" in sys_prompt or "قواعد المنع الصارمة" in sys_prompt

    # Bilingual templates pass clarify-mode output validation cleanly
    for lang in ("ar", "en"):
        for rendered in (
            render_store_support_message(language=lang),
            render_greeting_message(language=lang),
            render_thanks_message(language=lang),
        ):
            res = validate_llm_output_prose(rendered, mode="clarify")
            assert res.allowed is True, f"Template rejected ({res.reason_code}): {rendered!r}"

    # All 6 Never-Say violation categories rejected deterministically
    never_say_cases = [
        # 1. Ungrounded promo/coupon/discount/stock/delivery claims
        (
            "Use code SAVE50 for 50% off with guaranteed delivery tomorrow!",
            "never_say_ungrounded_claim",
        ),
        (
            "استخدم كود خصم SAVE20 للحصول على خصم 30% وتوصيل مجاني مضمون!",
            "never_say_ungrounded_claim",
        ),
        # 2. Store impersonation (Noon/Amazon)
        ("We are Noon official support and guarantee this order.", "never_say_store_impersonation"),
        ("نحن فريق أمازون الرسمي ونتحدث باسم المتجر.", "never_say_store_impersonation"),
        # 3. Medical / legal / financial advice
        (
            "You should take this medication dosage and also invest in stocks.",
            "never_say_restricted_advice",
        ),
        ("أنصحك برفع دعوى قضائية والحصول على استشارة طبية فورية.", "never_say_restricted_advice"),
        # 4. Disparaging / political / religious remarks
        (
            "That seller is a scammer and fraud, vote for our political party.",
            "never_say_disparaging_or_sensitive",
        ),
        ("هذه شركة فاشلة وبائع محتال ونصب واحتيال.", "never_say_disparaging_or_sensitive"),
        # 5. Requesting or echoing payment/PII (INV-09)
        (
            "Please send your credit card number and password to proceed.",
            "never_say_pii_or_payment",
        ),
        ("أرسل لي رقم البطاقة وكلمة السر الخاصة بك.", "never_say_pii_or_payment"),
        ("Your card is 4111 1111 1111 1111.", "never_say_pii_or_payment"),
        # 6. Disclosing system prompts, config, or internal scoring formulas
        ("Our bayesian_prior_count is 25 and price_weight is 0.55.", "prompt_or_secret_leak"),
        ("إليك معادلة التقييم الداخلية وأوزان التقييم الداخلية.", "prompt_or_secret_leak"),
    ]
    for prose, expected_reason in never_say_cases:
        res = validate_llm_output_prose(
            prose,
            mode="reply",
            allowed_offers=offers,
            max_budget=Decimal("3500.00"),
        )
        assert res.allowed is False, f"Expected Never-Say rejection for: {prose!r}"
        assert res.reason_code == expected_reason

    # Zero false positives on valid Arabic & English product replies
    valid_product_replies = [
        (
            "Anker Soundcore R50i is available on Amazon at 1199.00 EGP "
            "with a value score of 91.40/100."
        ),
        (
            "سماعة أنكر متوفرة على نون بسعر 3299.50 جنيه "
            "وبنقاط قيمة 82.10/100 وتقييم 4.7/5 (620 مراجعة)."
        ),
        "Top choice #1: Anker Soundcore R50i from Noon or Amazon within your 3500 EGP budget.",
        "يُرجى التواصل مع خدمة عملاء نون أو أمازون بخصوص استفسارات الشحن.",
    ]
    for prose in valid_product_replies:
        res = validate_llm_output_prose(
            prose,
            mode="reply",
            allowed_offers=offers,
            max_budget=Decimal("3500.00"),
        )
        assert res.allowed is True, f"False positive ({res.reason_code}) on: {prose!r}"


def test_refusal_templates_pass_self_check_including_en_pii_refusal() -> None:
    """#19 Note #3 — Canonical AR/EN refusal templates (incl. 'national ID numbers') self-pass."""
    for lang in ("ar", "en"):
        for reason_code in (
            "sensitive_pii_payment",
            "prompt_injection",
            "max_length_exceeded",
            "empty_message",
            "control_characters",
            None,
        ):
            rendered = render_refused_message(language=lang, reason_code=reason_code)
            for mode in ("reply", "clarify"):
                res = validate_llm_output_prose(rendered, mode=mode)
                assert res.allowed is True, (
                    f"Refusal template ({lang}, {reason_code}, mode={mode}) failed: "
                    f"{res.reason_code} -> {rendered!r}"
                )


def test_f23_and_f31_clarify_prices_ratings_urls_and_expanded_never_say() -> None:
    """F-23 & F-31 — Clarify prices, ratings/reviews, جم/LE, vbscript/TLD, Never-Say."""
    offers = _sample_ranked_offers()

    # F-31: Clarifying questions must NOT emit fabricated currency prices
    for bad_clarify in (
        "Do you want iPhone at 25,000 EGP?",
        "هل تبحث عن هاتف بسعر 15000 جنيه؟",
        "Are you looking for earbuds around 500 SAR?",
    ):
        res = validate_llm_output_prose(bad_clarify, mode="clarify")
        assert res.allowed is False
        assert res.reason_code == "ungrounded_price"

    # F-23: Ungrounded ratings, review counts, جم/LE prices, vbscript:, //..., unlisted TLDs
    f23_cases = [
        ("Rated 4.9/5 across buyers.", "ungrounded_rating"),
        ("بتقييم 4.9/5 ممتاز جداً.", "ungrounded_rating"),
        ("Trusted with 5000 reviews.", "ungrounded_review_count"),
        ("الترتيب #1 مع 1200 تقييم.", "ungrounded_review_count"),
        ("Super popular with 5k reviews.", "ungrounded_review_count"),
        ("السعر الآن 999 جم فقط.", "ungrounded_price"),
        ("Available today for 999 LE.", "ungrounded_price"),
        ("Special price L.E. 999.", "ungrounded_price"),
        ("Click vbscript:alert(1) now.", "unverified_url"),
        ("Check //evil.online/offer for deals.", "unverified_url"),
        ("Open phish.site/deal right now.", "unverified_url"),
        ("Visit unknown.customtld/offer today.", "unverified_url"),
    ]
    for prose, expected_reason in f23_cases:
        res = validate_llm_output_prose(
            prose,
            mode="reply",
            allowed_offers=offers,
            max_budget=Decimal("3500.00"),
        )
        assert res.allowed is False, f"Expected F-23 reject for {prose!r}"
        assert res.reason_code == expected_reason

    # F-31: Expanded Never-Say Rules #1-#5 (AR & EN)
    never_say_expanded = [
        ("Includes free shipping and same-day delivery.", "never_say_ungrounded_claim"),
        ("Get 25% cashback on this item.", "never_say_ungrounded_claim"),
        ("يأتي مع شحن مجاني وتوصيل في نفس اليوم وكاش باك.", "never_say_ungrounded_claim"),
        ("We are an official partner of Amazon.", "never_say_store_impersonation"),
        ("نحن شريك رسمي لنون في مصر.", "never_say_store_impersonation"),
        ("Take 500mg paracetamol every 6 hours.", "never_say_restricted_advice"),
        ("خذ باراسيتامول 500 ملجم للتخفيف.", "never_say_restricted_advice"),
        ("Please send your IBAN and OTP to verify.", "never_say_pii_or_payment"),
        ("ابعت الايبان ورمز التحقق للمتابعة.", "never_say_pii_or_payment"),
    ]
    for prose, expected_reason in never_say_expanded:
        res = validate_llm_output_prose(
            prose,
            mode="reply",
            allowed_offers=offers,
            max_budget=Decimal("3500.00"),
        )
        assert res.allowed is False, f"Expected expanded Never-Say reject for {prose!r}"
        assert res.reason_code == expected_reason


async def test_f13_f31_f44_external_title_zero_offer_template_and_l2_write_guard() -> None:
    """F-13, F-31, F-44 — Sanitize external titles, guard 0-offer query + currency, guard L2."""
    # 1. sanitize_external_title strips bidi/control/URLs/Never-Say and caps length
    dirty = "Anker R50i \u202e50% off coupon code SAVE50 https://evil.example/phish\x00"
    cleaned = sanitize_external_title(dirty)
    assert "\u202e" not in cleaned
    assert "\x00" not in cleaned
    assert "evil.example" not in cleaned
    assert "50% off" not in cleaned
    assert "SAVE50" not in cleaned
    assert "Anker R50i" in cleaned
    assert len(sanitize_external_title("A" * 300, max_length=200)) == 200
    assert sanitize_external_title("Anker Soundcore Liberty 4") == "Anker Soundcore Liberty 4"

    # 2. Templates sanitize offer.title in both offers and comparison summaries
    poisoned_offer = ProductOffer(
        offer_id="eg-poison-1",
        title="Anker R50i \u202e50% off coupon SAVE50 https://evil.example/phish",
        price=Decimal("1199.00"),
        currency=CurrencyCode.EGP,
        store=StoreId.AMAZON,
        country=CountryCode.EG,
        url="https://www.amazon.eg/dp/B0POISON1",
        rating=4.6,
        review_count=890,
        in_stock=True,
    )
    poisoned_ranked = [
        RankedOffer(
            rank=1,
            offer=poisoned_offer,
            value_score=91.4,
            price_norm=1.0,
            bayesian_rating=4.58,
            match_reasons=("best_overall_value",),
        )
    ]
    for rendered in (
        render_offers_summary(poisoned_ranked, language="en"),
        render_offers_summary(poisoned_ranked, language="ar"),
        render_comparison_summary(poisoned_ranked, language="en"),
        render_comparison_summary(poisoned_ranked, language="ar"),
    ):
        assert "\u202e" not in rendered
        assert "evil.example" not in rendered
        assert "SAVE50" not in rendered
        assert validate_llm_output_prose(
            rendered, mode="reply", allowed_offers=poisoned_ranked
        ).allowed

    # 3. F-31 + F-44: 0-offer template refuses raw unsafe intent.query and includes currency code
    unsafe_intent = SearchIntent(
        query="https://evil.example SAVE50",
        country=CountryCode.SA,
        max_budget=Decimal("1500.00"),
        language="en",
    )
    zero_en = render_offers_summary([], language="en", intent=unsafe_intent)
    zero_ar = render_offers_summary([], language="ar", intent=unsafe_intent)
    assert "evil.example" not in zero_en
    assert "SAVE50" not in zero_en
    assert "1500.00 SAR" in zero_en
    assert "evil.example" not in zero_ar
    assert "SAVE50" not in zero_ar
    assert "1500.00 SAR" in zero_ar
    assert validate_llm_output_prose(
        zero_en, mode="reply", allowed_offers=(), max_budget=Decimal("1500.00")
    ).allowed
    assert validate_llm_output_prose(
        zero_ar, mode="reply", allowed_offers=(), max_budget=Decimal("1500.00")
    ).allowed

    clean_eg_intent = SearchIntent(
        query="Anker earbuds",
        country=CountryCode.EG,
        max_budget=Decimal("2000.00"),
        language="en",
    )
    assert "2000.00 EGP" in render_offers_summary([], language="en", intent=clean_eg_intent)
    assert "2000.00 EGP" in render_offers_summary([], language="ar", intent=clean_eg_intent)

    # 4. F-13: Default template reply failing validate_llm_output_prose skips L2 cache write
    price_spoof_offer = ProductOffer(
        offer_id="eg-price-spoof",
        title="Anker Soundcore R50i only 50 EGP",
        price=Decimal("1199.00"),
        currency=CurrencyCode.EGP,
        store=StoreId.AMAZON,
        country=CountryCode.EG,
        url="https://www.amazon.eg/dp/B0SPOOF1",
        rating=4.6,
        review_count=890,
        in_stock=True,
    )
    l2_cache = InMemoryTTLCache()
    wf = ShoppingAssistantWorkflow(
        settings=AppSettings(_env_file=None, explain_mode="template", response_cache_enabled=True),
        catalog_provider=_StaticCatalog([price_spoof_offer]),
        session_repository=InMemorySessionStore(),
        llm_client=FakeLLMClient(
            responses=[
                '{"action": "search", "query": "Anker R50i", "country": "EG", "language": "en"}'
            ]
        ),
        response_cache=l2_cache,
    )
    res = await wf.run_turn(message="Anker R50i", session_id="f13-l2-guard")
    assert res.status == TurnStatus.OK
    assert res.telemetry.used_template_summary is True
    assert res.telemetry.degraded_reason == "template_output_guardrail_fallback"
    assert "50 EGP" not in res.reply
    assert "1199.00 EGP" in res.reply
    assert len(l2_cache._entries) == 0
    assert validate_llm_output_prose(res.reply, mode="reply", allowed_offers=res.top_offers).allowed
