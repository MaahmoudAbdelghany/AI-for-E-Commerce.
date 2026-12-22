"""Offline workflow integration tests for L2 response cache (T2.1-T2.5, T3.5-T3.6)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from commerce_ai.adapters.cache.memory import InMemoryTTLCache
from commerce_ai.adapters.catalog.cached_provider import CachedCatalogProvider
from commerce_ai.adapters.catalog.seed_provider import SeedCatalogProvider
from commerce_ai.adapters.llm.fake import FakeLLMClient
from commerce_ai.adapters.session.memory import InMemorySessionStore
from commerce_ai.agent import graph as graph_module
from commerce_ai.agent.graph import ShoppingAssistantWorkflow
from commerce_ai.agent.response_cache import CachedChatPayload, build_l2_response_cache_key
from commerce_ai.config.scoring import SCORING_VERSION, ScoringConfig
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.errors import CacheStoreError, CatalogProviderError
from commerce_ai.domain.models import (
    CatalogSearchResult,
    CatalogSourceMode,
    SearchIntent,
    TurnAction,
    TurnStatus,
)
from commerce_ai.domain.ports import CacheStore, CatalogProvider


class _CountingCatalogProvider:
    def __init__(self, inner: CatalogProvider) -> None:
        self._inner = inner
        self.calls = 0

    async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
        self.calls += 1
        return await self._inner.search_offers(intent)


class _BrokenL2Cache:
    def __init__(self, *, fail_get: bool = True, fail_set: bool = True) -> None:
        self.fail_get = fail_get
        self.fail_set = fail_set

    async def get(self, key: str) -> str | None:
        if self.fail_get:
            raise CacheStoreError("redis read down")
        return None

    async def set(self, key: str, value: str, ttl_seconds: int) -> None:
        if self.fail_set:
            raise CacheStoreError("redis write down")

    async def delete(self, key: str) -> None:
        return None


async def test_l2_cross_session_hit_followup_and_invalidation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T2.1/T2.2 — Cross-session L2 hit skips catalog/Call #2, saves session, invalidates."""
    t0 = datetime(2026, 6, 1, 10, 0, tzinfo=UTC)
    now_holder = [t0]

    l1_cache = InMemoryTTLCache()
    l2_cache = InMemoryTTLCache()
    spy = _CountingCatalogProvider(SeedCatalogProvider(clock=lambda: now_holder[0]))
    cached_catalog = CachedCatalogProvider(
        provider=spy,
        cache=l1_cache,
        ttl_seconds=600,
        utc_clock=lambda: now_holder[0],
    )
    sessions = InMemorySessionStore()
    settings = AppSettings(
        _env_file=None,
        explain_mode="template",
        catalog_version="v1",
        response_cache_enabled=True,
    )
    wf = ShoppingAssistantWorkflow(
        settings=settings,
        catalog_provider=cached_catalog,
        session_repository=sessions,
        llm_client=FakeLLMClient(),
        response_cache=l2_cache,
        utc_clock=lambda: now_holder[0],
    )

    miss = await wf.run_turn(
        message="Anker earbuds in Egypt",
        session_id="sess-alpha",
    )
    assert miss.status == TurnStatus.OK
    assert miss.action == TurnAction.SEARCH
    assert miss.telemetry.cache_layer == "miss"
    assert miss.telemetry.catalog_called is True
    assert miss.telemetry.catalog_cache_hit is False
    assert miss.telemetry.used_template_summary is True
    assert spy.calls == 1
    assert miss.top_offers and all(o.offer.fetched_at == t0 for o in miss.top_offers)

    # T2.1 — Different session with equivalent phrasing hits L2 with 0 catalog calls and < 300ms.
    now_holder[0] = t0 + timedelta(seconds=60)
    hit = await wf.run_turn(
        message="  ANKER   earbuds in egypt!! ",
        session_id="sess-beta",
    )
    assert hit.status == TurnStatus.OK
    assert hit.action == TurnAction.SEARCH
    assert hit.telemetry.cache_layer == "l2"
    assert hit.telemetry.catalog_called is False
    assert hit.telemetry.catalog_cache_hit is True
    assert hit.telemetry.used_template_summary is True
    assert hit.telemetry.latency_ms < 300.0
    assert hit.top_offers == miss.top_offers
    assert hit.reply == miss.reply
    assert spy.calls == 1
    assert hit.cost is not None
    assert hit.cost.catalog_search_cost_usd == 0

    # Follow-up on sess-beta ("compare them") works because save_session updated offers.
    compare = await wf.run_turn(
        message="compare them",
        session_id="sess-beta",
    )
    assert compare.action == TurnAction.COMPARE
    assert compare.status == TurnStatus.OK
    assert compare.telemetry.cache_layer is None
    assert len(compare.top_offers) == len(hit.top_offers)
    assert spy.calls == 1

    # T2.2 — Sensitivity: changing budget, rating, store, language, config, or versions misses L2.
    refined_budget = await wf.run_turn(
        message="Anker earbuds in Egypt",
        max_budget_override=Decimal("2000.00"),
        session_id="sess-gamma",
    )
    assert refined_budget.telemetry.cache_layer in {"l1", "miss"}

    ar_turn = await wf.run_turn(
        message="Anker earbuds in Egypt",
        language_hint="ar",
        session_id="sess-delta",
    )
    assert ar_turn.telemetry.cache_layer in {"l1", "miss"}

    # Changing catalog_version forces L2+L1 miss even sharing the same Redis/cache store.
    wf_v2 = ShoppingAssistantWorkflow(
        settings=settings.model_copy(update={"catalog_version": "v2"}),
        catalog_provider=CachedCatalogProvider(
            provider=spy,
            cache=l1_cache,
            ttl_seconds=1800,
            catalog_version="v2",
            utc_clock=lambda: now_holder[0],
        ),
        session_repository=sessions,
        llm_client=FakeLLMClient(),
        response_cache=l2_cache,
        utc_clock=lambda: now_holder[0],
    )
    v2_res = await wf_v2.run_turn(message="Anker earbuds in Egypt", session_id="sess-eps")
    assert v2_res.telemetry.cache_layer == "miss"
    assert spy.calls == 3

    # Changing PROMPT_VERSION / SCORING_VERSION / ScoringConfig misses prior L2 key.
    with monkeypatch.context() as mp:
        mp.setattr(graph_module, "PROMPT_VERSION", "99")
        pv_res = await wf.run_turn(message="Anker earbuds in Egypt", session_id="sess-zeta")
        assert pv_res.telemetry.cache_layer == "l1"

    with monkeypatch.context() as mp:
        mp.setattr(graph_module, "SCORING_VERSION", "99")
        sv_res = await wf.run_turn(message="Anker earbuds in Egypt", session_id="sess-eta")
        assert sv_res.telemetry.cache_layer == "l1"

    wf_alt_score = ShoppingAssistantWorkflow(
        settings=settings,
        catalog_provider=cached_catalog,
        session_repository=sessions,
        llm_client=FakeLLMClient(),
        scoring_config=ScoringConfig(price_weight=0.75, rating_weight=0.25),
        response_cache=l2_cache,
        utc_clock=lambda: now_holder[0],
    )
    alt_res = await wf_alt_score.run_turn(message="Anker earbuds in Egypt", session_id="sess-theta")
    assert alt_res.telemetry.cache_layer == "l1"


async def test_l2_freshness_guard_policy_exclusions_spend_cap_and_resilience() -> None:
    """T2.4/T2.5/T3.5/T3.6 — Freshness guard, non-cacheable paths, spend-cap L2 read, errors."""
    t0 = datetime(2026, 6, 1, 10, 0, tzinfo=UTC)
    now_holder = [t0]
    l2_cache = InMemoryTTLCache()
    l1_cache = InMemoryTTLCache()
    spy = _CountingCatalogProvider(SeedCatalogProvider(clock=lambda: now_holder[0]))
    cached_catalog = CachedCatalogProvider(
        provider=spy,
        cache=l1_cache,
        ttl_seconds=600,
        utc_clock=lambda: now_holder[0],
    )
    sessions = InMemorySessionStore()

    wf_sale = ShoppingAssistantWorkflow(
        settings=AppSettings(
            _env_file=None,
            explain_mode="template",
            sale_mode=True,
            sale_mode_cache_ttl_seconds=600,
            response_cache_enabled=True,
        ),
        catalog_provider=cached_catalog,
        session_repository=sessions,
        llm_client=FakeLLMClient(),
        response_cache=l2_cache,
        utc_clock=lambda: now_holder[0],
    )

    first = await wf_sale.run_turn(message="Anker earbuds in Egypt", session_id="s-fresh-1")
    assert first.telemetry.cache_layer == "miss"
    assert spy.calls == 1

    # Spend-cap turn reads L2 cleanly without triggering catalog/LLM spend.
    cap_l2_hit = await wf_sale.run_turn(
        message="Anker earbuds in Egypt",
        session_id="s-cap-1",
        spend_cap_mode=True,
        spend_cap_reason="spend_cap_exceeded",
    )
    assert cap_l2_hit.status == TurnStatus.OK
    assert cap_l2_hit.telemetry.cache_layer == "l2"
    assert spy.calls == 1

    # Advance clock past sale_mode_cache_ttl_seconds (600s) -> read-time freshness rejects L2 & L1.
    now_holder[0] = t0 + timedelta(seconds=650)
    stale_miss = await wf_sale.run_turn(message="Anker earbuds in Egypt", session_id="s-fresh-2")
    assert stale_miss.telemetry.cache_layer == "miss"
    assert spy.calls == 2

    # Non-cacheable turns never write to L2 (clarify, off_topic, refused, spend_cap_mode, llm).
    l2_count_before = len(l2_cache._entries)
    for msg in ("hello", "tell me a joke", "my card 4111111111111111"):
        non_search = await wf_sale.run_turn(message=msg, session_id="s-noncache")
        assert non_search.telemetry.cache_layer is None

    cap_miss = await wf_sale.run_turn(
        message="iPhone 15 in Egypt",
        session_id="s-cap-miss",
        spend_cap_mode=True,
        spend_cap_reason="spend_cap_exceeded",
    )
    assert cap_miss.status == TurnStatus.DEGRADED
    assert cap_miss.telemetry.cache_layer == "miss"

    l2_cache_llm = InMemoryTTLCache()
    wf_llm_explain = ShoppingAssistantWorkflow(
        settings=AppSettings(
            _env_file=None,
            explain_mode="llm",
            response_cache_enabled=True,
        ),
        catalog_provider=cached_catalog,
        session_repository=sessions,
        llm_client=FakeLLMClient(),
        response_cache=l2_cache_llm,
        utc_clock=lambda: now_holder[0],
    )
    llm_res = await wf_llm_explain.run_turn(
        message="Anker earbuds in Egypt",
        max_budget_override=Decimal("3000.00"),
        session_id="s-llm",
    )
    assert llm_res.telemetry.used_template_summary is False
    assert len(l2_cache_llm._entries) == 0
    assert len(l2_cache._entries) == l2_count_before

    # Disabled response cache kills L2 reads & writes cleanly.
    wf_disabled = ShoppingAssistantWorkflow(
        settings=AppSettings(_env_file=None, explain_mode="template", response_cache_enabled=False),
        catalog_provider=cached_catalog,
        session_repository=sessions,
        llm_client=FakeLLMClient(),
        response_cache=l2_cache,
        utc_clock=lambda: now_holder[0],
    )
    disabled_hit_bypassed = await wf_disabled.run_turn(
        message="Anker earbuds in Egypt", session_id="s-disabled"
    )
    assert disabled_hit_bypassed.telemetry.cache_layer == "l1"

    # T3.5 — CacheStoreError on L2 get and set degrades cleanly without failing the turn.
    broken_cache: CacheStore = _BrokenL2Cache(fail_get=True, fail_set=True)
    wf_broken = ShoppingAssistantWorkflow(
        settings=AppSettings(_env_file=None, explain_mode="template", response_cache_enabled=True),
        catalog_provider=cached_catalog,
        session_repository=sessions,
        llm_client=FakeLLMClient(),
        response_cache=broken_cache,
        utc_clock=lambda: now_holder[0],
    )
    degraded_ok = await wf_broken.run_turn(message="Anker earbuds in Egypt", session_id="s-broken")
    assert degraded_ok.status == TurnStatus.OK
    assert degraded_ok.telemetry.cache_layer == "l1"

    # T3.6 — Corrupt JSON and missing-timestamp / domain-invalid L2 entries are treated as misses.
    active_intent = first.active_intent
    assert active_intent is not None
    l2_key = build_l2_response_cache_key(
        intent=active_intent,
        language=active_intent.language,
        catalog_version="1",
        prompt_version="1",
        scoring_version=SCORING_VERSION,
        scoring_config=ScoringConfig(),
    )
    await l2_cache.set(l2_key, "{corrupt-l2-json", ttl_seconds=600)
    corrupt_res = await wf_sale.run_turn(message="Anker earbuds in Egypt", session_id="s-corrupt")
    assert corrupt_res.telemetry.cache_layer == "l1"

    # Also verify cached payload missing fetched_at on offer is rejected cleanly.
    no_ts_offers = [
        item.model_copy(update={"offer": item.offer.model_copy(update={"fetched_at": None})})
        for item in first.top_offers
    ]
    assert first.ranking_result is not None
    no_ts_payload = CachedChatPayload(
        reply=first.reply,
        active_intent=active_intent,
        top_offers=no_ts_offers,
        ranking_result=first.ranking_result.model_copy(update={"ranked_offers": no_ts_offers}),
        catalog_source_mode=first.telemetry.catalog_source_mode,  # type: ignore[arg-type]
        catalog_candidates_count=len(no_ts_offers),
        degraded_fewer_than_k=first.ranking_result.degraded_fewer_than_k,
        cached_at=now_holder[0],
    )
    await l2_cache.set(l2_key, no_ts_payload.model_dump_json(), ttl_seconds=600)
    missing_ts_res = await wf_sale.run_turn(message="Anker earbuds in Egypt", session_id="s-nots")
    assert missing_ts_res.telemetry.cache_layer == "l1"

    # Catalog error yields degraded response with cache_layer='miss' and never writes L2.
    class _ErrProvider:
        async def search_offers(self, intent: SearchIntent) -> Any:
            raise CatalogProviderError(provider="serper", retriable=True, reason="timeout")

    wf_err = ShoppingAssistantWorkflow(
        settings=AppSettings(_env_file=None, explain_mode="template", response_cache_enabled=True),
        catalog_provider=_ErrProvider(),
        session_repository=sessions,
        llm_client=FakeLLMClient(),
        response_cache=InMemoryTTLCache(),
    )
    err_res = await wf_err.run_turn(message="Anker earbuds in Egypt", session_id="s-err")
    assert err_res.status == TurnStatus.DEGRADED
    assert err_res.telemetry.cache_layer == "miss"


async def test_f32_l2_write_and_lookup_use_same_mode_through_wrapped_seed_provider() -> None:
    """F-32 — Wrapped SeedCatalogProvider hits L2 on turn 2; explicit LIVE mode stays isolated."""
    t0 = datetime(2026, 6, 1, 10, 0, tzinfo=UTC)
    l1_cache = InMemoryTTLCache()
    l2_cache = InMemoryTTLCache()
    spy = _CountingCatalogProvider(SeedCatalogProvider(clock=lambda: t0))
    # CachedCatalogProvider defaults source_mode=LIVE because spy wraps SeedCatalogProvider,
    # while inner SeedCatalogProvider declares SEED.
    cached_catalog = CachedCatalogProvider(
        provider=spy,
        cache=l1_cache,
        ttl_seconds=600,
        utc_clock=lambda: t0,
    )
    assert cached_catalog.source_mode == CatalogSourceMode.LIVE

    sessions = InMemorySessionStore()
    settings = AppSettings(
        _env_file=None,
        explain_mode="template",
        catalog_version="v1",
        response_cache_enabled=True,
    )
    wf = ShoppingAssistantWorkflow(
        settings=settings,
        catalog_provider=cached_catalog,
        session_repository=sessions,
        llm_client=FakeLLMClient(),
        response_cache=l2_cache,
        utc_clock=lambda: t0,
    )

    turn1 = await wf.run_turn(message="Anker earbuds in Egypt", session_id="wrap-s1")
    assert turn1.status == TurnStatus.OK
    assert turn1.telemetry.cache_layer == "miss"
    assert turn1.telemetry.catalog_source_mode == CatalogSourceMode.SEED
    assert spy.calls == 1
    assert any(key.startswith("l2:seed:template:") for key in l2_cache._entries)

    turn2 = await wf.run_turn(message="Anker earbuds in Egypt", session_id="wrap-s2")
    assert turn2.status == TurnStatus.OK
    assert turn2.telemetry.cache_layer == "l2"
    assert turn2.telemetry.catalog_called is False
    assert turn2.telemetry.catalog_cache_hit is True
    assert turn2.top_offers == turn1.top_offers
    assert spy.calls == 1

    # Explicit catalog_source_mode=LIVE stays isolated from l2:seed:* and never poisons l2:live:*.
    wf_explicit_live = ShoppingAssistantWorkflow(
        settings=settings,
        catalog_provider=cached_catalog,
        session_repository=sessions,
        llm_client=FakeLLMClient(),
        response_cache=l2_cache,
        catalog_source_mode=CatalogSourceMode.LIVE,
        utc_clock=lambda: t0,
    )
    live_turn = await wf_explicit_live.run_turn(
        message="Anker earbuds in Egypt",
        session_id="wrap-live-1",
    )
    assert live_turn.status == TurnStatus.OK
    assert live_turn.telemetry.cache_layer == "l1"
    assert not any(key.startswith("l2:live:template:") for key in l2_cache._entries)
