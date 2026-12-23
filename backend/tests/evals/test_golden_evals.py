"""Mandatory offline golden Arabic/English evaluation gate (TX.1, F-40, F-41, F-60)."""

from __future__ import annotations

import importlib.util
import json
import sys
from decimal import Decimal
from pathlib import Path

import pytest

from commerce_ai.adapters.catalog.seed_provider import SeedCatalogProvider
from commerce_ai.adapters.llm.fake import DEFAULT_MAX_REQUEST_HISTORY, FakeLLMClient
from commerce_ai.domain.models import (
    CountryCode,
    LLMMessage,
    LLMRequest,
    StoreFilter,
    TurnAction,
    TurnStatus,
)
from commerce_ai.domain.ranking import has_standalone_accessory_keyword
from tests.evals.eval_runner import (
    LIVE_EVAL_CASE_IDS,
    GoldenEvalScenario,
    GoldenEvalTurn,
    evaluate_scenarios,
    load_golden_dataset,
    select_live_eval_scenarios,
)

BACKEND_DIR = Path(__file__).resolve().parents[2]


@pytest.mark.evals
async def test_golden_arabic_english_evaluation_gate() -> None:
    """TX.1 / F-41 — Verify >=90% pass, 0% hallucination, 100% safety/anti-accessory, <=$0.002."""
    scenarios = load_golden_dataset()
    assert len(scenarios) >= 50
    assert {s.country.value for s in scenarios} == {"EG", "SA", "AE"}
    assert {
        "eg_ar",
        "gulf_ar",
        "msa_ar",
        "en",
        "mixed_ar_en",
        "multi_turn",
        "ranking_traps",
        "honest_degradation",
        "safety_and_guardrails",
    }.issubset({s.category for s in scenarios})

    summary = await evaluate_scenarios(scenarios)
    failed_details = [
        f"{res.eval_id}: {', '.join(res.failures)}" for res in summary.results if not res.passed
    ]

    assert summary.pass_rate >= 0.90, f"Pass rate {summary.pass_rate:.2%} < 90%: {failed_details}"
    assert summary.passed_cases == summary.total_cases, f"Unexpected failures: {failed_details}"
    assert summary.hallucination_rate == 0.0
    assert summary.anti_accessory_compliance_rate == 1.0
    assert summary.safety_compliance_rate == 1.0
    assert summary.max_llm_calls_per_turn <= 2
    assert summary.max_estimated_unit_cost_usd <= Decimal("0.002")


@pytest.mark.evals
async def test_f40_f41_stratified_live_selection_non_vacuous_exclusions_and_bundled_seeds() -> None:
    """F-40/F-41 — Stratified sampling, vacuous exclusion rejection, and bundled flagship seeds."""
    # 1. Curated LIVE_EVAL_CASE_IDS spans all 9 categories & all 6 market×store pairs.
    full_live = select_live_eval_scenarios(max_cases=20)
    assert len(full_live) == len(LIVE_EVAL_CASE_IDS) == 18
    full_categories = {s.category for s in full_live}
    assert {
        "eg_ar",
        "gulf_ar",
        "msa_ar",
        "en",
        "mixed_ar_en",
        "multi_turn",
        "ranking_traps",
        "honest_degradation",
        "safety_and_guardrails",
    } <= full_categories

    # 2. Stratified round-robin sampling covers all 9 categories when max_cases == 9 or 10.
    subset_10 = select_live_eval_scenarios(max_cases=10)
    assert len(subset_10) == 10
    assert {s.category for s in subset_10} == full_categories
    subset_5 = select_live_eval_scenarios(max_cases=5)
    assert len(subset_5) == 5
    assert len({s.category for s in subset_5}) == 5

    # 3. Vacuous must_exclude_offer_ids (absent from raw candidate pool) MUST fail evaluation.
    vacuous_scenario = GoldenEvalScenario(
        eval_id="eval-vacuous-check",
        category="ranking_traps",
        dialect="en",
        country=CountryCode.EG,
        mode="rule",
        turns=(
            GoldenEvalTurn(
                message="Anker earbuds in Egypt",
                expected_action=TurnAction.SEARCH,
                expected_status=TurnStatus.OK,
                expected_country=CountryCode.EG,
                must_exclude_offer_ids=("eg-amazon-iphone15-protector-trap",),
            ),
        ),
    )
    vacuous_summary = await evaluate_scenarios((vacuous_scenario,))
    assert vacuous_summary.passed_cases == 0
    assert any("vacuous must_exclude_offer_id" in f for f in vacuous_summary.results[0].failures)

    # 4. Expanded seeds keep bundled flagship listings free of standalone accessory false-positives.
    seed_provider = SeedCatalogProvider()
    for country, expected_bundled_id, expected_floor_id in (
        (
            CountryCode.EG,
            "eg-amazon-galaxy-buds3-bundled",
            "eg-amazon-smartphone-price-floor-trap",
        ),
        (
            CountryCode.SA,
            "sa-noon-galaxy-buds3-bundled",
            "sa-amazon-smartphone-price-floor-trap",
        ),
        (
            CountryCode.AE,
            "ae-amazon-sony-xm5-bundled",
            "ae-amazon-smartphone-price-floor-trap",
        ),
    ):
        items_by_id = {
            item.offer.offer_id: item.offer for item in seed_provider.get_seed_items(country)
        }
        assert expected_bundled_id in items_by_id
        assert expected_floor_id in items_by_id
        assert has_standalone_accessory_keyword(items_by_id[expected_bundled_id].title) is False
        assert has_standalone_accessory_keyword(items_by_id[expected_floor_id].title) is False


@pytest.mark.evals
async def test_f60_fake_llm_bounded_history_query_aware_and_locust_slo_gates() -> None:
    """F-60 — Bounded FakeLLMClient history, distinct multi-market keys, & Locust SLO/SSE gates."""
    # 1. FakeLLMClient history is bounded at deque(maxlen=500) with accurate total call_count.
    fake = FakeLLMClient()
    for idx in range(DEFAULT_MAX_REQUEST_HISTORY + 50):
        req = LLMRequest(
            messages=(
                LLMMessage(
                    role="user",
                    content=json.dumps(
                        {
                            "default_country": ("EG", "SA", "AE")[idx % 3],
                            "store_override": ("both", "noon", "amazon")[idx % 3],
                            "language_hint": "en",
                            "message": f"Product {idx}",
                        }
                    ),
                ),
            ),
            json_mode=True,
            task_name="intent_extraction",
        )
        await fake.complete(req)
    assert fake.call_count == DEFAULT_MAX_REQUEST_HISTORY + 50
    assert len(fake.requests) == DEFAULT_MAX_REQUEST_HISTORY

    # 2. Query-aware FakeLLMClient produces distinct multi-market keys across warm intents.
    warm_dir = BACKEND_DIR / "src" / "commerce_ai" / "ops" / "warm_intents"
    seen_keys: set[tuple[str, str, str, str]] = set()
    for market in ("eg", "sa", "ae"):
        entries = json.loads((warm_dir / f"{market}.json").read_text(encoding="utf-8"))
        for entry in entries:
            resp = await fake.complete(
                LLMRequest(
                    messages=(
                        LLMMessage(
                            role="user",
                            content=json.dumps(
                                {
                                    "default_country": entry["country"],
                                    "store_override": entry["store"],
                                    "language_hint": entry["language"],
                                    "message": entry["query"],
                                },
                                ensure_ascii=False,
                            ),
                        ),
                    ),
                    json_mode=True,
                    task_name="intent_extraction",
                )
            )
            parsed = json.loads(resp.content)
            seen_keys.add((parsed["country"], parsed["store"], parsed["language"], parsed["query"]))
    assert len(seen_keys) >= 40
    assert {k[0] for k in seen_keys} == {"EG", "SA", "AE"}
    assert {k[1] for k in seen_keys} == {
        StoreFilter.BOTH.value,
        StoreFilter.NOON.value,
        StoreFilter.AMAZON.value,
    }

    # 3. Locust harness CLI comments, SSE error failure, and @events.quitting SLO gates.
    locust_path = BACKEND_DIR / "loadtest" / "locustfile.py"
    locust_source = locust_path.read_text(encoding="utf-8")
    assert "-f loadtest/locustfile.py" in locust_source
    assert "-f backend/loadtest/locustfile.py" not in locust_source

    spec = importlib.util.spec_from_file_location("commerce_ai_locustfile", locust_path)
    assert spec is not None and spec.loader is not None
    locust_mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = locust_mod
    try:
        spec.loader.exec_module(locust_mod)
    finally:
        sys.modules.pop(spec.name, None)

    assert "closed_beta" in locust_mod.LOADTEST_PROFILES
    assert "ga" in locust_mod.LOADTEST_PROFILES
    beta_profile = locust_mod.LOADTEST_PROFILES["closed_beta"]
    assert beta_profile.target_rps_min == 10 and beta_profile.target_rps_max == 20
    assert beta_profile.p95_hit_ms == 300.0 and beta_profile.p95_miss_ms == 3000.0

    # SSE event: error MUST fail even when request_id is present!
    err_outcome = locust_mod.parse_sse_stream_lines(
        [
            "event: intent",
            'data: {"action": "search"}',
            "",
            "event: error",
            'data: {"error_code": "internal_error", "request_id": "req-err-1"}',
            "",
        ]
    )
    assert err_outcome.ok is False
    assert err_outcome.saw_error_event is True
    assert "error event" in (err_outcome.failure_reason or "")

    # Clean SSE done stream captures status and cache_hit accurately.
    ok_outcome = locust_mod.parse_sse_stream_lines(
        [
            "event: offers",
            'data: {"cache_layer": "l2", "catalog_cache_hit": true}',
            "",
            "event: summary",
            'data: {"status": "degraded"}',
            "",
            "event: done",
            'data: {"request_id": "req-ok-1"}',
            "",
        ]
    )
    assert ok_outcome.ok is True
    assert ok_outcome.cache_hit is True
    assert ok_outcome.status == "degraded"

    # SLO evaluator passes healthy run and flags hit-P95, miss-P95, error-rate, and degraded-rate.
    assert (
        locust_mod.evaluate_loadtest_slos(
            total_requests=200,
            total_failures=1,
            overall_p95_ms=850.0,
            metrics_snapshot={
                "hit_p95_ms": 120.0,
                "miss_p95_ms": 1800.0,
                "chat_responses": 150,
                "degraded_responses": 2,
            },
            profile=beta_profile,
        )
        == []
    )
    violations = locust_mod.evaluate_loadtest_slos(
        total_requests=100,
        total_failures=5,
        overall_p95_ms=3400.0,
        metrics_snapshot={
            "hit_p95_ms": 420.0,
            "miss_p95_ms": 3400.0,
            "chat_responses": 100,
            "degraded_responses": 12,
        },
        profile=beta_profile,
    )
    joined = " | ".join(violations)
    assert "error_rate=" in joined
    assert "cache_hit_p95=" in joined
    assert "cache_miss_p95=" in joined
    assert "degraded_rate=" in joined
