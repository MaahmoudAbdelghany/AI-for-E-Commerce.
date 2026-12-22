"""Offline unit tests for L2 response cache key, policy, freshness, and cache_layer (T1.5-T1.7)."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from commerce_ai.agent.response_cache import (
    CachedChatPayload,
    build_cached_chat_payload,
    build_l2_response_cache_key,
    compute_remaining_l2_ttl_seconds,
    is_l2_cacheable,
    is_l2_payload_fresh,
    resolve_cache_layer,
)
from commerce_ai.config.scoring import ScoringConfig
from commerce_ai.domain.models import (
    CatalogSourceMode,
    CountryCode,
    CurrencyCode,
    ProductOffer,
    RankedOffer,
    RankingResult,
    SearchIntent,
    StoreFilter,
    StoreId,
    TurnAction,
    TurnStatus,
)


def _sample_intent(**overrides: object) -> SearchIntent:
    base: dict[str, object] = {
        "query": "Anker earbuds",
        "country": CountryCode.EG,
        "store": StoreFilter.BOTH,
        "language": "en",
        "max_budget": Decimal("2500.00"),
        "min_rating": 4.2,
        "exclude_keywords": ("case", "cover"),
        "include_accessories": False,
    }
    base.update(overrides)
    return SearchIntent(**base)  # type: ignore[arg-type]


def _sample_ranked(fetched_at: datetime | None) -> tuple[list[RankedOffer], RankingResult]:
    offer = ProductOffer(
        offer_id="eg-anker-1",
        title="Anker Soundcore Liberty 4 NC",
        price=Decimal("2200.00"),
        currency=CurrencyCode.EGP,
        store=StoreId.AMAZON,
        country=CountryCode.EG,
        url="https://www.amazon.eg/dp/B0TESTL2",
        rating=4.7,
        review_count=320,
        fetched_at=fetched_at,
    )
    ranked = [
        RankedOffer(
            rank=1,
            offer=offer,
            value_score=91.5,
            price_norm=1.0,
            bayesian_rating=4.65,
            match_reasons=("best_overall_value",),
        )
    ]
    res = RankingResult(
        ranked_offers=ranked,
        total_candidates=1,
        filtered_accessories_count=0,
        filtered_outliers_count=0,
        degraded_fewer_than_k=True,
    )
    return ranked, res


def test_l2_response_cache_key_sensitivity_and_privacy() -> None:
    """T1.5 — L2 key changes on every intent/version/scoring input and omits session/message."""
    intent = _sample_intent()
    cfg = ScoringConfig()
    base_key = build_l2_response_cache_key(
        intent=intent,
        language="en",
        catalog_version="1",
        prompt_version="1",
        scoring_version="1",
        scoring_config=cfg,
    )

    # Equivalent resolved intent from reordered exclude_keywords / case variants hits same key.
    equivalent_intent = _sample_intent(
        query="  anker   EARBUDS! ",
        exclude_keywords=("Cover", "CASE"),
    )
    assert (
        build_l2_response_cache_key(
            intent=equivalent_intent,
            language="en",
            catalog_version="1",
            prompt_version="1",
            scoring_version="1",
            scoring_config=cfg,
        )
        == base_key
    )
    assert "session" not in base_key.casefold()
    assert "please find" not in base_key.casefold()

    variants = [
        build_l2_response_cache_key(
            intent=_sample_intent(country=CountryCode.SA),
            language="en",
            catalog_version="1",
            prompt_version="1",
            scoring_version="1",
            scoring_config=cfg,
        ),
        build_l2_response_cache_key(
            intent=_sample_intent(store=StoreFilter.AMAZON),
            language="en",
            catalog_version="1",
            prompt_version="1",
            scoring_version="1",
            scoring_config=cfg,
        ),
        build_l2_response_cache_key(
            intent=_sample_intent(language="ar"),
            language="en",
            catalog_version="1",
            prompt_version="1",
            scoring_version="1",
            scoring_config=cfg,
        ),
        build_l2_response_cache_key(
            intent=_sample_intent(query="Samsung Buds"),
            language="en",
            catalog_version="1",
            prompt_version="1",
            scoring_version="1",
            scoring_config=cfg,
        ),
        build_l2_response_cache_key(
            intent=_sample_intent(max_budget=Decimal("3000.00")),
            language="en",
            catalog_version="1",
            prompt_version="1",
            scoring_version="1",
            scoring_config=cfg,
        ),
        build_l2_response_cache_key(
            intent=_sample_intent(min_rating=4.5),
            language="en",
            catalog_version="1",
            prompt_version="1",
            scoring_version="1",
            scoring_config=cfg,
        ),
        build_l2_response_cache_key(
            intent=_sample_intent(exclude_keywords=("used",)),
            language="en",
            catalog_version="1",
            prompt_version="1",
            scoring_version="1",
            scoring_config=cfg,
        ),
        build_l2_response_cache_key(
            intent=_sample_intent(include_accessories=True),
            language="en",
            catalog_version="1",
            prompt_version="1",
            scoring_version="1",
            scoring_config=cfg,
        ),
        build_l2_response_cache_key(
            intent=intent,
            language="ar",
            catalog_version="1",
            prompt_version="1",
            scoring_version="1",
            scoring_config=cfg,
        ),
        build_l2_response_cache_key(
            intent=intent,
            language="en",
            catalog_version="2",
            prompt_version="1",
            scoring_version="1",
            scoring_config=cfg,
        ),
        build_l2_response_cache_key(
            intent=intent,
            language="en",
            catalog_version="1",
            prompt_version="2",
            scoring_version="1",
            scoring_config=cfg,
        ),
        build_l2_response_cache_key(
            intent=intent,
            language="en",
            catalog_version="1",
            prompt_version="1",
            scoring_version="2",
            scoring_config=cfg,
        ),
        build_l2_response_cache_key(
            intent=intent,
            language="en",
            catalog_version="1",
            prompt_version="1",
            scoring_version="1",
            scoring_config=ScoringConfig(price_weight=0.70, rating_weight=0.30),
        ),
        build_l2_response_cache_key(
            intent=intent,
            language="en",
            catalog_version="1",
            prompt_version="1",
            scoring_version="1",
            scoring_config=cfg,
            source_mode=CatalogSourceMode.LIVE,
        ),
        build_l2_response_cache_key(
            intent=intent,
            language="en",
            catalog_version="1",
            prompt_version="1",
            scoring_version="1",
            scoring_config=cfg,
            explain_mode="llm",
        ),
        build_l2_response_cache_key(
            intent=intent,
            language="en",
            catalog_version="1",
            prompt_version="1",
            scoring_version="1",
            scoring_config=cfg,
            explain_mode="auto",
        ),
    ]
    assert all(variant != base_key for variant in variants)
    assert base_key.startswith("l2:seed:template:")
    assert variants[-3].startswith("l2:live:template:")
    assert variants[-2].startswith("l2:seed:llm:")


def test_l2_cacheability_policy_freshness_and_cache_layer_resolution() -> None:
    """T1.6/T1.7 — Strict L2 write gating, freshness guard, and cache_layer resolution."""
    t0 = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    intent = _sample_intent()
    ranked, ranking_res = _sample_ranked(t0)

    assert is_l2_cacheable(
        response_cache_enabled=True,
        action=TurnAction.SEARCH,
        status=TurnStatus.OK,
        used_template_summary=True,
        degraded_reasons=[],
        top_offers=ranked,
        spend_cap_mode=False,
        active_intent=intent,
        ranking_result=ranking_res,
        catalog_source_mode=CatalogSourceMode.SEED,
    )

    non_cacheable_cases: list[dict[str, object]] = [
        {"response_cache_enabled": False},
        {"action": TurnAction.COMPARE},
        {"action": TurnAction.CLARIFY},
        {"action": TurnAction.OFF_TOPIC},
        {"action": TurnAction.REFUSE},
        {"status": TurnStatus.DEGRADED},
        {"used_template_summary": False},
        {"degraded_reasons": ["llm_provider_error:gemini"]},
        {"top_offers": []},
        {"spend_cap_mode": True},
        {"active_intent": None},
        {"ranking_result": None},
        {"catalog_source_mode": None},
    ]
    for override in non_cacheable_cases:
        kwargs: dict[str, object] = {
            "response_cache_enabled": True,
            "action": TurnAction.SEARCH,
            "status": TurnStatus.OK,
            "used_template_summary": True,
            "degraded_reasons": [],
            "top_offers": ranked,
            "spend_cap_mode": False,
            "active_intent": intent,
            "ranking_result": ranking_res,
            "catalog_source_mode": CatalogSourceMode.SEED,
        }
        kwargs.update(override)
        assert is_l2_cacheable(**kwargs) is False  # type: ignore[arg-type]

    payload = build_cached_chat_payload(
        reply="Summary",
        active_intent=intent,
        top_offers=ranked,
        ranking_result=ranking_res,
        catalog_source_mode=CatalogSourceMode.SEED,
        catalog_candidates_count=3,
        degraded_fewer_than_k=True,
        now_utc=t0,
    )
    assert is_l2_payload_fresh(
        payload,
        effective_ttl_seconds=600,
        now_utc=t0 + timedelta(seconds=599),
    )
    assert (
        is_l2_payload_fresh(
            payload,
            effective_ttl_seconds=600,
            now_utc=t0 + timedelta(seconds=601),
        )
        is False
    )

    missing_ts_ranked, missing_ts_res = _sample_ranked(None)
    payload_no_ts = CachedChatPayload(
        reply="Summary",
        active_intent=intent,
        top_offers=missing_ts_ranked,
        ranking_result=missing_ts_res,
        catalog_source_mode=CatalogSourceMode.SEED,
        catalog_candidates_count=1,
        degraded_fewer_than_k=True,
        cached_at=t0,
    )
    assert is_l2_payload_fresh(payload_no_ts, effective_ttl_seconds=1800, now_utc=t0) is False

    # T1.7 — cache_layer resolution
    assert resolve_cache_layer(l2_hit=True, catalog_called=False, catalog_cache_hit=True) == "l2"
    assert resolve_cache_layer(l2_hit=False, catalog_called=True, catalog_cache_hit=True) == "l1"
    assert resolve_cache_layer(l2_hit=False, catalog_called=True, catalog_cache_hit=False) == "miss"
    assert (
        resolve_cache_layer(
            l2_hit=False,
            catalog_called=False,
            catalog_cache_hit=False,
            explicit_cache_layer="miss",
        )
        == "miss"
    )
    assert resolve_cache_layer(l2_hit=False, catalog_called=False, catalog_cache_hit=False) is None


def test_f48_and_f64_ranking_result_timestamps_and_remaining_l2_ttl_cap() -> None:
    """F-48 & F-64 — ranking_result preserves/stamps fetched_at and caps L2 TTL to L1 age."""
    t0 = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    intent = _sample_intent()

    # F-48: None fetched_at gets stamped on BOTH top_offers AND ranking_result.ranked_offers
    none_ranked, none_res = _sample_ranked(None)
    stamped_payload = build_cached_chat_payload(
        reply="Summary",
        active_intent=intent,
        top_offers=none_ranked,
        ranking_result=none_res,
        catalog_source_mode=CatalogSourceMode.LIVE,
        catalog_candidates_count=1,
        degraded_fewer_than_k=True,
        now_utc=t0,
    )
    assert stamped_payload.top_offers[0].offer.fetched_at == t0
    assert stamped_payload.ranking_result.ranked_offers[0].offer.fetched_at == t0

    # F-64: Aged L1 hit caps L2 write TTL to remaining freshness window
    aged_ts = t0 - timedelta(seconds=450)
    aged_ranked, aged_res = _sample_ranked(aged_ts)
    aged_payload = build_cached_chat_payload(
        reply="Summary",
        active_intent=intent,
        top_offers=aged_ranked,
        ranking_result=aged_res,
        catalog_source_mode=CatalogSourceMode.LIVE,
        catalog_candidates_count=1,
        degraded_fewer_than_k=True,
        now_utc=t0,
    )
    assert aged_payload.ranking_result.ranked_offers[0].offer.fetched_at == aged_ts
    assert (
        compute_remaining_l2_ttl_seconds(
            aged_payload,
            effective_ttl_seconds=600,
            now_utc=t0,
        )
        == 150
    )
    assert (
        compute_remaining_l2_ttl_seconds(
            aged_payload,
            effective_ttl_seconds=400,
            now_utc=t0,
        )
        == 0
    )
    assert (
        compute_remaining_l2_ttl_seconds(
            stamped_payload,
            effective_ttl_seconds=600,
            now_utc=t0,
        )
        == 600
    )
