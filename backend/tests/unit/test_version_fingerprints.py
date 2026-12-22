"""Prompt and scoring version fingerprint registry tests (T1.1)."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from commerce_ai.agent import intent as intent_mod
from commerce_ai.agent import prompts as prompts_mod
from commerce_ai.agent import templates as templates_mod
from commerce_ai.config import SCORING_VERSION, ScoringConfig
from commerce_ai.domain.models import (
    CountryCode,
    CurrencyCode,
    ProductOffer,
    SearchIntent,
    StoreFilter,
    StoreId,
    TurnAction,
)
from commerce_ai.domain.ranking import rank_top_offers

_EXPECTED_PROMPT_FINGERPRINTS: dict[str, dict[str, str]] = {
    "1": {
        "call1_sys": "e5e2daa7955a624814fc8f6b301ec63af6cfd34f34ead91b317039388c143083",
        "call1_req": "6d6ce32057a8e50ca88554a0f051e38784d1479661ae3f84407b098c4b64fcac",
        "call2_sys_en": "9c0eed720478955cc6ee25bca62015e3e7666c4ea4e7fa1aa558c51c3f8e334a",
        "call2_sys_ar": "53b2d6253a34cfb47cddf1b82f32c00f86c5692a9ea9cfbc9b17111b8467a47f",
        "call2_req_en": "c2343b82d5caae5476d9b2210463819899605055687535c21bcd16fc5f2268b2",
        "call2_req_ar": "77ffec506a6b20759dd96d43b5cd573a5d1c275308d69f2cd80c8a910e8605d2",
        "templates": "7dc857220a5920a9c19741d52a35fa642dac2f70492f94a69ec54ef58d550279",
    }
}

_EXPECTED_SCORING_FINGERPRINTS: dict[str, dict[str, str]] = {
    "1": {
        "scoring_config": "9791dcfa590f0cdf1b64abe6f62dc349b34aa54e3c5d5d81ad194d3485cf6e11",
        "rank_output": "e950c269095b88d9862da44895959a5af9706673b6b37bead8938f19189b772d",
    }
}


def _sha256_canonical(payload: Any) -> str:
    raw = (
        payload.encode("utf-8")
        if isinstance(payload, str)
        else json.dumps(payload, sort_keys=False, ensure_ascii=False, separators=(",", ":")).encode(
            "utf-8"
        )
    )
    return hashlib.sha256(raw).hexdigest()


def _sample_inputs() -> tuple[SearchIntent, list[ProductOffer]]:
    intent = SearchIntent(
        query="Anker earbuds",
        country=CountryCode.EG,
        store=StoreFilter.BOTH,
        language="en",
    )
    offers = [
        ProductOffer(
            offer_id="o1",
            title="Anker Soundcore Liberty 4",
            price=Decimal("1999.00"),
            currency=CurrencyCode.EGP,
            store=StoreId.AMAZON,
            country=CountryCode.EG,
            url="https://www.amazon.eg/dp/B001",
            rating=4.7,
            review_count=420,
        ),
        ProductOffer(
            offer_id="o2",
            title="Anker Soundcore R50i",
            price=Decimal("999.00"),
            currency=CurrencyCode.EGP,
            store=StoreId.NOON,
            country=CountryCode.EG,
            url="https://www.noon.com/egypt-en/anker/p/",
            rating=4.5,
            review_count=180,
        ),
    ]
    return intent, offers


def _compute_prompt_fingerprints() -> dict[str, str]:
    intent, offers = _sample_inputs()
    ranked = rank_top_offers(offers, intent).ranked_offers
    call1_req = intent_mod._build_intent_llm_request(
        "anker earbuds under 2000 egp",
        default_country=CountryCode.EG,
        store_override=None,
        max_budget_override=None,
        language_hint="en",
        prior_intent=None,
        recent_turns=[],
        has_saved_offers=False,
    )
    call2_en = prompts_mod.build_explanation_request(
        ranked,
        intent=intent,
        action=TurnAction.SEARCH,
        language="en",
        degraded_fewer_than_k=True,
    )
    call2_ar = prompts_mod.build_explanation_request(
        ranked,
        intent=intent,
        action=TurnAction.COMPARE,
        language="ar",
        degraded_fewer_than_k=False,
    )
    templates_payload = {
        "offers_en": templates_mod.render_offers_summary(
            ranked, language="en", degraded_fewer_than_k=True, intent=intent
        ),
        "offers_ar": templates_mod.render_offers_summary(
            ranked, language="ar", degraded_fewer_than_k=True, intent=intent
        ),
        "compare_en": templates_mod.render_comparison_summary(ranked, language="en"),
        "compare_ar": templates_mod.render_comparison_summary(ranked, language="ar"),
        "clarify_en": templates_mod.render_clarification_message(
            language="en", missing_saved_offers_for_compare=True
        ),
        "clarify_ar": templates_mod.render_clarification_message(
            language="ar", missing_saved_offers_for_compare=True
        ),
        "off_topic_en": templates_mod.render_off_topic_message(language="en"),
        "off_topic_ar": templates_mod.render_off_topic_message(language="ar"),
        "refused_en": templates_mod.render_refused_message(
            language="en", reason_code="prompt_injection"
        ),
        "refused_ar": templates_mod.render_refused_message(
            language="ar", reason_code="prompt_injection"
        ),
        "degraded_en": templates_mod.render_degraded_catalog_message(language="en", retriable=True),
        "degraded_ar": templates_mod.render_degraded_catalog_message(language="ar", retriable=True),
        "spend_cap_en": templates_mod.render_spend_cap_cache_miss_message(language="en"),
        "spend_cap_ar": templates_mod.render_spend_cap_cache_miss_message(language="ar"),
        "store_support_en": templates_mod.render_store_support_message(language="en"),
        "store_support_ar": templates_mod.render_store_support_message(language="ar"),
        "greeting_en": templates_mod.render_greeting_message(language="en"),
        "greeting_ar": templates_mod.render_greeting_message(language="ar"),
        "thanks_en": templates_mod.render_thanks_message(language="en"),
        "thanks_ar": templates_mod.render_thanks_message(language="ar"),
    }
    return {
        "call1_sys": _sha256_canonical(intent_mod._SYSTEM_PROMPT),
        "call1_req": _sha256_canonical(call1_req.model_dump(mode="json")),
        "call2_sys_en": _sha256_canonical(prompts_mod._SYSTEM_PROMPT_EN),
        "call2_sys_ar": _sha256_canonical(prompts_mod._SYSTEM_PROMPT_AR),
        "call2_req_en": _sha256_canonical(call2_en.model_dump(mode="json")),
        "call2_req_ar": _sha256_canonical(call2_ar.model_dump(mode="json")),
        "templates": _sha256_canonical(templates_payload),
    }


def _compute_scoring_fingerprints(config: ScoringConfig | None = None) -> dict[str, str]:
    intent, offers = _sample_inputs()
    effective_cfg = config or ScoringConfig()
    ranked = rank_top_offers(offers, intent, config=effective_cfg)
    return {
        "scoring_config": _sha256_canonical(effective_cfg.model_dump(mode="json")),
        "rank_output": _sha256_canonical(ranked.model_dump(mode="json")),
    }


def _verify_prompt_fingerprints() -> None:
    expected = _EXPECTED_PROMPT_FINGERPRINTS.get(prompts_mod.PROMPT_VERSION)
    assert expected is not None, f"Unregistered PROMPT_VERSION={prompts_mod.PROMPT_VERSION!r}"
    actual = _compute_prompt_fingerprints()
    assert actual == expected, (
        "Prompt/template change detected without bumping PROMPT_VERSION or updating registry"
    )


def _verify_scoring_fingerprints() -> None:
    expected = _EXPECTED_SCORING_FINGERPRINTS.get(SCORING_VERSION)
    assert expected is not None, f"Unregistered SCORING_VERSION={SCORING_VERSION!r}"
    actual = _compute_scoring_fingerprints()
    assert actual == expected, (
        "Scoring/ranking change detected without bumping SCORING_VERSION or updating registry"
    )


def test_prompt_and_scoring_version_fingerprints(monkeypatch: pytest.MonkeyPatch) -> None:
    """T1.1 — Versioned prompts, templates, and scoring hashes match and catch mutations."""
    _verify_prompt_fingerprints()
    _verify_scoring_fingerprints()

    # Invariance: varying ProductOffer.fetched_at leaves ranking metrics untouched.
    intent, base_offers = _sample_inputs()
    t0 = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    stamped_offers = [
        base_offers[0].model_copy(update={"fetched_at": t0}),
        base_offers[1].model_copy(update={"fetched_at": t0 - timedelta(hours=3)}),
    ]
    res_none = rank_top_offers(base_offers, intent)
    res_stamped = rank_top_offers(stamped_offers, intent)
    for item_a, item_b in zip(res_none.ranked_offers, res_stamped.ranked_offers, strict=True):
        assert item_a.rank == item_b.rank
        assert item_a.value_score == item_b.value_score
        assert item_a.price_norm == item_b.price_norm
        assert item_a.bayesian_rating == item_b.bayesian_rating
        assert item_a.match_reasons == item_b.match_reasons

    # Intentional mutation without bumping PROMPT_VERSION must fail verification.
    monkeypatch.setattr(prompts_mod, "_SYSTEM_PROMPT_EN", prompts_mod._SYSTEM_PROMPT_EN + "\nExtra")
    with pytest.raises(AssertionError):
        _verify_prompt_fingerprints()
    monkeypatch.undo()

    # Intentional scoring mutation without bumping SCORING_VERSION must fail verification.
    mutated_cfg = ScoringConfig(price_weight=0.60, rating_weight=0.40)
    assert (
        _compute_scoring_fingerprints(mutated_cfg)
        != _EXPECTED_SCORING_FINGERPRINTS[SCORING_VERSION]
    )
    monkeypatch.setattr(
        templates_mod,
        "render_greeting_message",
        lambda *, language: f"mutated-{language}",
    )
    with pytest.raises(AssertionError):
        _verify_prompt_fingerprints()


def test_f32_seed_catalog_version_fingerprint_detects_seed_json_mutations(
    tmp_path: Any,
) -> None:
    """F-32 — Changing any seeds/{eg,sa,ae}.json changes catalog_version and L1 cache key."""
    from pathlib import Path

    from commerce_ai.adapters.cache.memory import InMemoryTTLCache
    from commerce_ai.adapters.catalog.cached_provider import CachedCatalogProvider
    from commerce_ai.adapters.catalog.seed_provider import (
        CATALOG_VERSION,
        SeedCatalogProvider,
        compute_seed_catalog_version,
    )

    bundled_dir = Path(__file__).resolve().parents[2] / ("src/commerce_ai/adapters/catalog/seeds")
    bundled_provider = SeedCatalogProvider()
    assert bundled_provider.catalog_version == CATALOG_VERSION
    assert bundled_provider.catalog_version == compute_seed_catalog_version(bundled_dir)

    seeds_copy = tmp_path / "seeds"
    seeds_copy.mkdir()
    for code in ("eg", "sa", "ae"):
        (seeds_copy / f"{code}.json").write_text(
            (bundled_dir / f"{code}.json").read_text(encoding="utf-8"),
            encoding="utf-8",
        )

    base_seed = SeedCatalogProvider(seeds_dir=seeds_copy)
    assert base_seed.catalog_version == bundled_provider.catalog_version

    intent = SearchIntent(query="Anker earbuds", country=CountryCode.EG, language="en")
    base_cached = CachedCatalogProvider(base_seed, InMemoryTTLCache(), catalog_version="1")
    base_key = base_cached.cache_key(intent)
    assert base_key.startswith(f"l1:seed:1-{base_seed.content_hash}:")

    # Mutate eg.json -> both SeedCatalogProvider.catalog_version and L1 cache key MUST change!
    eg_data = json.loads((seeds_copy / "eg.json").read_text(encoding="utf-8"))
    eg_data["items"][0]["offer"]["price"] = "3399.00"
    (seeds_copy / "eg.json").write_text(
        json.dumps(eg_data, ensure_ascii=False),
        encoding="utf-8",
    )

    mutated_seed = SeedCatalogProvider(seeds_dir=seeds_copy)
    mutated_cached = CachedCatalogProvider(mutated_seed, InMemoryTTLCache(), catalog_version="1")
    assert mutated_seed.catalog_version != base_seed.catalog_version
    assert mutated_cached.cache_key(intent) != base_key
