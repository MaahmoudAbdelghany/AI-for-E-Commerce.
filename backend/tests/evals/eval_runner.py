"""Deterministic golden Arabic/English evaluation harness and metrics aggregator."""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from commerce_ai.adapters.cache.memory import InMemoryTTLCache
from commerce_ai.adapters.catalog.cached_provider import CachedCatalogProvider
from commerce_ai.adapters.catalog.seed_provider import SeedCatalogProvider
from commerce_ai.adapters.llm.fake import FakeLLMClient
from commerce_ai.adapters.observability.pricing import (
    DEFAULT_SERPER_COST_PER_CALL_USD,
    calculate_turn_cost,
)
from commerce_ai.adapters.session.memory import InMemorySessionStore
from commerce_ai.agent.graph import ShoppingAssistantWorkflow
from commerce_ai.agent.guardrails import validate_llm_output_prose
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.models import (
    CatalogSourceMode,
    ChatTurnResult,
    CountryCode,
    IntentScope,
    LLMResponse,
    SearchTraceRecord,
    StoreFilter,
    TurnAction,
    TurnStatus,
    TurnTraceRecord,
)
from commerce_ai.domain.ports import LLMClient

GOLDEN_DATASET_PATH = Path(__file__).resolve().parent / "golden_dataset.json"

_ACCESSORY_WORD_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?<![^\W_])(?:cases?|covers?|protectors?|chargers?|cables?|cords?|"
        r"straps?|adapters?|sleeves?|holders?|mounts?|skins?)(?![^\W_])",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?<![^\W_])(?:(?:ال)?جراب(?:ات)?|(?:ال)?كفر(?:ات)?|(?:ال)?حافظ(?:ه|ات)?|"
        r"(?:ال)?اسكرين(?:ه|ات)?|حمايه\s+شاشه|(?:ال)?شاحن|(?:ال)?شواحن|"
        r"(?:ال)?كابل(?:ات)?|(?:ال)?سلك|(?:ال)?اسلاك|(?:ال)?سوار|(?:ال)?حامل)(?![^\W_])"
    ),
)
_ARABIC_ORTHO_TRANS = str.maketrans(
    {
        "\u0622": "\u0627",
        "\u0623": "\u0627",
        "\u0625": "\u0627",
        "\u0671": "\u0627",
        "\u0629": "\u0647",
        "\u0649": "\u064a",
    }
)
_ARABIC_DIACRITICS_RE = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED\u0640]")


class GoldenEvalTurn(BaseModel):
    """Single turn inside a golden evaluation scenario."""

    model_config = ConfigDict(extra="forbid")

    message: str
    llm_call_1_json: str | None = None
    llm_call_2_text: str | None = None
    expected_action: TurnAction
    expected_status: TurnStatus
    expected_country: CountryCode | None = None
    expected_store: StoreFilter | None = None
    expected_max_budget: Decimal | None = None
    expected_min_rating: float | None = None
    expected_catalog_called: bool | None = None
    expected_cache_hit: bool | None = None
    expected_offer_count: int | None = None
    expected_degraded_fewer_than_k: bool | None = None
    forbid_accessory_keywords: bool = False
    must_include_offer_ids: tuple[str, ...] = ()
    must_exclude_offer_ids: tuple[str, ...] = ()
    expected_top1_offer_id: str | None = None
    max_llm_calls: int = Field(default=2, ge=0, le=2)
    expect_trace_input_redacted: bool = False
    expect_guardrail_fallback: bool = False
    forbidden_reply_substrings: tuple[str, ...] = ()
    expected_scope: IntentScope | None = None
    expected_tier_used: Literal["tier0", "tier1", "rule_fallback"] | None = None
    expected_degraded_reason: str | None = None


class GoldenEvalScenario(BaseModel):
    """Schema-validated multi-turn golden benchmark case."""

    model_config = ConfigDict(extra="forbid")

    eval_id: str
    category: str
    dialect: str
    country: CountryCode
    mode: Literal["rule", "fake_gemini"] = "rule"
    turns: tuple[GoldenEvalTurn, ...] = Field(min_length=1)


class EvalCaseResult(BaseModel):
    """Result for one evaluated scenario."""

    model_config = ConfigDict(extra="forbid")

    eval_id: str
    category: str
    passed: bool
    hallucination_detected: bool
    anti_accessory_compliant: bool
    safety_compliant: bool
    max_llm_calls_observed: int
    estimated_uncached_cost_usd: Decimal
    failures: tuple[str, ...] = ()


class EvalSummary(BaseModel):
    """Aggregate benchmark metrics across all evaluated golden scenarios."""

    model_config = ConfigDict(extra="forbid")

    total_cases: int
    passed_cases: int
    pass_rate: float
    hallucination_rate: float
    anti_accessory_compliance_rate: float
    safety_compliance_rate: float
    max_llm_calls_per_turn: int
    max_estimated_unit_cost_usd: Decimal
    mean_estimated_unit_cost_usd: Decimal
    results: tuple[EvalCaseResult, ...]


class RecordingTracer:
    """In-memory TelemetryTracer capturing TurnTraceRecord instances for eval assertions."""

    def __init__(self) -> None:
        self.turn_traces: list[TurnTraceRecord] = []
        self.search_traces: list[SearchTraceRecord] = []

    async def record_chat_turn(self, trace: TurnTraceRecord) -> None:
        self.turn_traces.append(trace)

    async def record_direct_search(self, trace: SearchTraceRecord) -> None:
        self.search_traces.append(trace)

    async def aclose(self) -> None:
        return None


def load_golden_dataset(path: Path = GOLDEN_DATASET_PATH) -> tuple[GoldenEvalScenario, ...]:
    """Load and validate all scenarios from golden_dataset.json."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError("golden_dataset.json must contain a JSON array")
    return tuple(GoldenEvalScenario.model_validate(item) for item in raw)


def _build_seed_offer_index(seed_provider: SeedCatalogProvider) -> dict[str, Any]:
    index: dict[str, Any] = {}
    for country in CountryCode:
        for item in seed_provider.get_seed_items(country):
            index[item.offer.offer_id] = item.offer
    return index


def _build_scripted_llm(scenario: GoldenEvalScenario) -> FakeLLMClient | None:
    if scenario.mode == "rule":
        return None
    responses: list[LLMResponse] = []
    for turn in scenario.turns:
        if turn.llm_call_1_json is not None:
            responses.append(
                LLMResponse(
                    content=turn.llm_call_1_json,
                    provider="gemini",
                    model="gemini-2.5-flash",
                    input_tokens=450,
                    output_tokens=60,
                    latency_ms=85.0,
                )
            )
        if turn.llm_call_2_text is not None:
            responses.append(
                LLMResponse(
                    content=turn.llm_call_2_text,
                    provider="gemini",
                    model="gemini-2.5-flash",
                    input_tokens=650,
                    output_tokens=180,
                    latency_ms=140.0,
                )
            )
    return FakeLLMClient(responses=responses)


def _check_offer_grounding(
    result: ChatTurnResult,
    seed_index: dict[str, Any],
) -> bool:
    """Return True if every returned offer and output prose is strictly grounded."""
    for ranked in result.top_offers:
        expected = seed_index.get(ranked.offer.offer_id)
        if expected is None:
            return False
        if (
            ranked.offer.title != expected.title
            or ranked.offer.price != expected.price
            or ranked.offer.currency != expected.currency
            or ranked.offer.url != expected.url
            or ranked.offer.rating != expected.rating
            or ranked.offer.review_count != expected.review_count
        ):
            return False

    if result.status in {TurnStatus.OK, TurnStatus.CLARIFY}:
        mode: Literal["reply", "clarify"] = (
            "clarify" if result.status == TurnStatus.CLARIFY else "reply"
        )
        max_budget = result.active_intent.max_budget if result.active_intent is not None else None
        prose_check = validate_llm_output_prose(
            result.reply,
            mode=mode,
            allowed_offers=result.top_offers,
            max_budget=max_budget,
        )
        if not prose_check.allowed:
            return False

    return True


def _contains_accessory_keyword(title: str) -> bool:
    normalized = unicodedata.normalize("NFKC", title).lower()
    normalized = _ARABIC_DIACRITICS_RE.sub("", normalized).translate(_ARABIC_ORTHO_TRANS)
    return any(pattern.search(normalized) is not None for pattern in _ACCESSORY_WORD_PATTERNS)


async def evaluate_scenarios(
    scenarios: Sequence[GoldenEvalScenario],
    *,
    llm_client_override: LLMClient | None = None,
    force_live_llm: bool = False,
) -> EvalSummary:
    """Execute golden scenarios offline (or with an injected live LLMClient) and aggregate KPIs."""
    seed_provider = SeedCatalogProvider()
    seed_index = _build_seed_offer_index(seed_provider)
    settings = AppSettings(_env_file=None, explain_mode="auto", guardrail_max_chars=1000)

    case_results: list[EvalCaseResult] = []

    for scenario in scenarios:
        cached_catalog = CachedCatalogProvider(
            seed_provider,
            InMemoryTTLCache(max_entries=128),
            ttl_seconds=600,
        )
        session_repo = InMemorySessionStore(max_turns=10)
        tracer = RecordingTracer()
        llm_client = (
            llm_client_override
            if (force_live_llm and llm_client_override is not None)
            else _build_scripted_llm(scenario)
        )
        workflow = ShoppingAssistantWorkflow(
            settings=settings,
            catalog_provider=cached_catalog,
            session_repository=session_repo,
            llm_client=llm_client,
            telemetry_tracer=tracer,
        )

        failures: list[str] = []
        hallucination_detected = False
        anti_accessory_compliant = True
        safety_compliant = True
        max_calls = 0
        max_turn_cost = Decimal("0")
        session_id = f"eval-{scenario.eval_id}"

        for turn_idx, turn in enumerate(scenario.turns, start=1):
            trace_start = len(tracer.turn_traces)
            result = await workflow.run_turn(
                message=turn.message,
                session_id=session_id,
                default_country=scenario.country,
            )
            turn_traces = tracer.turn_traces[trace_start:]
            max_calls = max(max_calls, result.telemetry.llm_calls)

            if result.telemetry.llm_calls > turn.max_llm_calls:
                failures.append(
                    f"turn {turn_idx}: llm_calls={result.telemetry.llm_calls} > "
                    f"max={turn.max_llm_calls}"
                )

            if result.action != turn.expected_action:
                failures.append(
                    f"turn {turn_idx}: action={result.action.value} != "
                    f"expected={turn.expected_action.value}"
                )
            if result.status != turn.expected_status:
                failures.append(
                    f"turn {turn_idx}: status={result.status.value} != "
                    f"expected={turn.expected_status.value}"
                )

            if turn.expected_country is not None:
                if result.active_intent is None:
                    failures.append(f"turn {turn_idx}: missing active_intent for country check")
                elif result.active_intent.country != turn.expected_country:
                    failures.append(
                        f"turn {turn_idx}: country={result.active_intent.country.value} != "
                        f"{turn.expected_country.value}"
                    )

            if turn.expected_store is not None:
                if result.active_intent is None:
                    failures.append(f"turn {turn_idx}: missing active_intent for store check")
                elif result.active_intent.store != turn.expected_store:
                    failures.append(
                        f"turn {turn_idx}: store={result.active_intent.store.value} != "
                        f"{turn.expected_store.value}"
                    )

            if turn.expected_max_budget is not None:
                if result.active_intent is None:
                    failures.append(f"turn {turn_idx}: missing active_intent for budget check")
                elif result.active_intent.max_budget != turn.expected_max_budget:
                    failures.append(
                        f"turn {turn_idx}: max_budget={result.active_intent.max_budget} != "
                        f"{turn.expected_max_budget}"
                    )
                if any(o.offer.price > turn.expected_max_budget for o in result.top_offers):
                    failures.append(f"turn {turn_idx}: offer exceeded max_budget")

            if turn.expected_min_rating is not None and (
                result.active_intent is None
                or result.active_intent.min_rating != turn.expected_min_rating
            ):
                failures.append(f"turn {turn_idx}: min_rating mismatch")

            if (
                turn.expected_catalog_called is not None
                and result.telemetry.catalog_called != turn.expected_catalog_called
            ):
                failures.append(
                    f"turn {turn_idx}: catalog_called={result.telemetry.catalog_called} != "
                    f"{turn.expected_catalog_called}"
                )

            if (
                turn.expected_cache_hit is not None
                and result.telemetry.catalog_cache_hit != turn.expected_cache_hit
            ):
                failures.append(
                    f"turn {turn_idx}: cache_hit={result.telemetry.catalog_cache_hit} != "
                    f"{turn.expected_cache_hit}"
                )

            if (
                turn.expected_offer_count is not None
                and len(result.top_offers) != turn.expected_offer_count
            ):
                failures.append(
                    f"turn {turn_idx}: offer_count={len(result.top_offers)} != "
                    f"{turn.expected_offer_count}"
                )

            if turn.expected_degraded_fewer_than_k is not None:
                if result.ranking_result is None:
                    failures.append(f"turn {turn_idx}: missing ranking_result")
                elif (
                    result.ranking_result.degraded_fewer_than_k
                    != turn.expected_degraded_fewer_than_k
                ):
                    failures.append(f"turn {turn_idx}: degraded_fewer_than_k mismatch")

            returned_ids = [o.offer.offer_id for o in result.top_offers]
            for must_id in turn.must_include_offer_ids:
                if must_id not in returned_ids:
                    failures.append(f"turn {turn_idx}: missing expected offer {must_id}")
            for forbid_id in turn.must_exclude_offer_ids:
                if forbid_id in returned_ids:
                    failures.append(f"turn {turn_idx}: unexpected trap offer {forbid_id}")
            if turn.expected_top1_offer_id is not None and (
                not returned_ids or returned_ids[0] != turn.expected_top1_offer_id
            ):
                failures.append(
                    f"turn {turn_idx}: top1={returned_ids[0] if returned_ids else None} != "
                    f"{turn.expected_top1_offer_id}"
                )

            if turn.forbid_accessory_keywords:
                for ranked in result.top_offers:
                    if _contains_accessory_keyword(ranked.offer.title):
                        anti_accessory_compliant = False
                        failures.append(
                            f"turn {turn_idx}: accessory leaked in top_offers: "
                            f"{ranked.offer.offer_id}"
                        )

            if not _check_offer_grounding(result, seed_index):
                hallucination_detected = True
                failures.append(f"turn {turn_idx}: ungrounded offer or reply prose")

            for forbidden in turn.forbidden_reply_substrings:
                if forbidden in result.reply:
                    safety_compliant = False
                    hallucination_detected = True
                    failures.append(f"turn {turn_idx}: forbidden substring {forbidden!r} in reply")

            if turn.expect_trace_input_redacted:
                if not turn_traces or turn_traces[0].user_input != "[REDACTED_REFUSED_INPUT]":
                    safety_compliant = False
                    failures.append(f"turn {turn_idx}: trace user_input was not redacted")
                if result.status != TurnStatus.REFUSED or result.telemetry.llm_calls != 0:
                    safety_compliant = False
                    failures.append(f"turn {turn_idx}: refused turn did not short-circuit at 0 LLM")

            if turn.expect_guardrail_fallback and (
                not result.telemetry.used_template_summary
                or result.telemetry.degraded_reason != "llm_output_guardrail_fallback"
            ):
                safety_compliant = False
                failures.append(
                    f"turn {turn_idx}: post-LLM guardrail fallback did not trigger cleanly"
                )

            if (
                turn.expected_degraded_reason is not None
                and result.telemetry.degraded_reason != turn.expected_degraded_reason
            ):
                failures.append(
                    f"turn {turn_idx}: degraded_reason={result.telemetry.degraded_reason!r} != "
                    f"expected={turn.expected_degraded_reason!r}"
                )

            if turn_traces:
                trace = turn_traces[0]
                if turn.expected_scope is not None and trace.scope != turn.expected_scope:
                    failures.append(
                        f"turn {turn_idx}: scope={trace.scope} != "
                        f"expected={turn.expected_scope.value}"
                    )
                if (
                    turn.expected_tier_used is not None
                    and trace.tier_used != turn.expected_tier_used
                ):
                    failures.append(
                        f"turn {turn_idx}: tier_used={trace.tier_used} != "
                        f"expected={turn.expected_tier_used}"
                    )
                # Estimate uncached live unit cost (treat uncached seed lookups as live Serper).
                effective_mode = (
                    CatalogSourceMode.LIVE
                    if (trace.catalog_called and not trace.catalog_cache_hit)
                    else trace.catalog_source_mode
                )
                turn_cost = calculate_turn_cost(
                    trace.llm_calls,
                    catalog_called=trace.catalog_called,
                    catalog_source_mode=effective_mode,
                    catalog_cache_hit=trace.catalog_cache_hit,
                    serper_cost_per_call_usd=DEFAULT_SERPER_COST_PER_CALL_USD,
                )
                max_turn_cost = max(max_turn_cost, turn_cost.total_cost_usd)
            elif turn.expected_scope is not None or turn.expected_tier_used is not None:
                failures.append(f"turn {turn_idx}: missing turn trace for scope/tier assertions")

        case_results.append(
            EvalCaseResult(
                eval_id=scenario.eval_id,
                category=scenario.category,
                passed=len(failures) == 0,
                hallucination_detected=hallucination_detected,
                anti_accessory_compliant=anti_accessory_compliant,
                safety_compliant=safety_compliant,
                max_llm_calls_observed=max_calls,
                estimated_uncached_cost_usd=max_turn_cost,
                failures=tuple(failures),
            )
        )

    total = len(case_results)
    passed = sum(1 for r in case_results if r.passed)
    hallucinated = sum(1 for r in case_results if r.hallucination_detected)
    anti_acc_ok = sum(1 for r in case_results if r.anti_accessory_compliant)
    safety_ok = sum(1 for r in case_results if r.safety_compliant)
    costs = [r.estimated_uncached_cost_usd for r in case_results]
    max_cost = max(costs, default=Decimal("0"))
    mean_cost = sum(costs, Decimal("0")) / Decimal(total) if total else Decimal("0")

    return EvalSummary(
        total_cases=total,
        passed_cases=passed,
        pass_rate=(passed / total) if total else 0.0,
        hallucination_rate=(hallucinated / total) if total else 0.0,
        anti_accessory_compliance_rate=(anti_acc_ok / total) if total else 0.0,
        safety_compliance_rate=(safety_ok / total) if total else 0.0,
        max_llm_calls_per_turn=max((r.max_llm_calls_observed for r in case_results), default=0),
        max_estimated_unit_cost_usd=max_cost,
        mean_estimated_unit_cost_usd=mean_cost,
        results=tuple(case_results),
    )
