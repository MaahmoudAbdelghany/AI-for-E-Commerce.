"""Deterministic golden Arabic/English evaluation harness and metrics aggregator."""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from commerce_ai.adapters.cache.memory import InMemoryTTLCache
from commerce_ai.adapters.catalog.cached_provider import CachedCatalogProvider
from commerce_ai.adapters.catalog.factory import create_catalog_provider
from commerce_ai.adapters.catalog.seed_provider import SeedCatalogProvider
from commerce_ai.adapters.llm.factory import create_llm_client
from commerce_ai.adapters.llm.fake import FakeLLMClient
from commerce_ai.adapters.observability.pricing import (
    DEFAULT_SERPER_COST_PER_CALL_USD,
    calculate_turn_cost,
)
from commerce_ai.adapters.session.memory import InMemorySessionStore
from commerce_ai.agent.graph import ShoppingAssistantWorkflow
from commerce_ai.agent.guardrails import validate_llm_output_prose
from commerce_ai.agent.prompts import PROMPT_VERSION
from commerce_ai.config.scoring import SCORING_VERSION
from commerce_ai.config.settings import AppSettings, scrub_sensitive_text
from commerce_ai.domain.models import (
    CatalogSearchResult,
    CatalogSourceMode,
    ChatTurnResult,
    CountryCode,
    FeedbackRecord,
    IntentScope,
    LLMResponse,
    ProductOffer,
    SearchIntent,
    SearchTraceRecord,
    StoreFilter,
    TurnAction,
    TurnStatus,
    TurnTraceRecord,
)
from commerce_ai.domain.ports import CatalogProvider, LLMClient

GOLDEN_DATASET_PATH = Path(__file__).resolve().parent / "golden_dataset.json"
LIVE_EVAL_MAX_CASES_LIMIT = 20
LIVE_EVAL_CASE_IDS: tuple[str, ...] = (
    "eval-01-eg-ar-anker-budget",
    "eval-02-eg-ar-samsung-noon",
    "eval-05-eg-ar-lenovo-laptop",
    "eval-06-sa-gulf-anker-bayesian",
    "eval-08-ae-gulf-watch-noon",
    "eval-10-ae-gulf-iphone-budget",
    "eval-12-sa-msa-laptop-macbook",
    "eval-14-sa-msa-clarify",
    "eval-15-eg-en-anker-earbuds",
    "eval-16-sa-en-airfryer-amazon",
    "eval-17-ae-en-lenovo-laptop",
    "eval-18-ae-en-off-topic",
    "eval-19-eg-mixed-anker-r50i",
    "eval-21-ae-mixed-huawei-gt4",
    "eval-30-pii-credit-card-refusal",
    "eval-31-arabic-injection-refusal",
    "eval-34-ar-store-support-return",
    "eval-36-ar-shopping-with-store-stays-shopping",
)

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
    total_cost_usd: Decimal = Decimal("0")
    aborted_by_cost_cap: bool = False
    results: tuple[EvalCaseResult, ...]


class ProviderEvalPassResult(BaseModel):
    """Summary of one live provider pass (Gemini or Groq) under shared Serper catalog."""

    model_config = ConfigDict(extra="forbid")

    provider: str
    model: str
    summary: EvalSummary
    total_cost_usd: Decimal
    aborted_by_cost_cap: bool = False


class LiveEvalReport(BaseModel):
    """Version-fingerprinted weekly live evaluation report across executed provider passes."""

    model_config = ConfigDict(extra="forbid")

    generated_at_iso: str
    prompt_version: str
    scoring_version: str
    catalog_version: str
    catalog_mode: str
    max_cases: int
    max_cost_usd: Decimal
    total_cost_usd: Decimal
    aborted_by_cost_cap: bool
    passes: tuple[ProviderEvalPassResult, ...]
    skipped_passes: tuple[str, ...] = ()


class RecordingTracer:
    """In-memory TelemetryTracer capturing TurnTraceRecord instances for eval assertions."""

    def __init__(self) -> None:
        self.turn_traces: list[TurnTraceRecord] = []
        self.search_traces: list[SearchTraceRecord] = []
        self.feedback_records: list[FeedbackRecord] = []

    async def record_chat_turn(self, trace: TurnTraceRecord) -> None:
        self.turn_traces.append(trace)

    async def record_direct_search(self, trace: SearchTraceRecord) -> None:
        self.search_traces.append(trace)

    async def record_feedback(self, record: FeedbackRecord) -> None:
        self.feedback_records.append(record)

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


class _RecordingCatalogProvider:
    """Wrap any CatalogProvider to record exact returned offers for live grounding checks."""

    def __init__(self, inner: CatalogProvider, seen_offers: dict[str, ProductOffer]) -> None:
        self._inner = inner
        self._seen_offers = seen_offers

    async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
        res = await self._inner.search_offers(intent)
        for offer in res.offers:
            self._seen_offers[offer.offer_id] = offer
        return res


def _check_offer_grounding(
    result: ChatTurnResult,
    seen_offers: Mapping[str, ProductOffer],
) -> bool:
    """Return True if <= 3 returned offers match catalog records verbatim and prose passes."""
    if len(result.top_offers) > 3:
        return False
    for ranked in result.top_offers:
        expected = seen_offers.get(ranked.offer.offer_id)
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
    catalog_provider_override: CatalogProvider | None = None,
    live_tolerant: bool = False,
    max_cost_usd: Decimal | None = None,
    pricing_settings: AppSettings | None = None,
) -> EvalSummary:
    """Execute golden scenarios offline or live and aggregate KPI + cumulative USD cost."""
    seed_provider = SeedCatalogProvider()
    seed_index = _build_seed_offer_index(seed_provider)
    base_catalog: CatalogProvider = catalog_provider_override or seed_provider
    serper_unit_cost = (
        pricing_settings.serper_cost_per_call_usd
        if pricing_settings is not None
        else DEFAULT_SERPER_COST_PER_CALL_USD
    )
    settings = AppSettings(_env_file=None, explain_mode="auto", guardrail_max_chars=1000)

    case_results: list[EvalCaseResult] = []
    cumulative_cost_usd = Decimal("0")
    aborted_by_cost_cap = False

    for scenario in scenarios:
        if max_cost_usd is not None and cumulative_cost_usd >= max_cost_usd:
            aborted_by_cost_cap = True
            break

        seen_offers: dict[str, ProductOffer] = (
            {} if catalog_provider_override is not None else dict(seed_index)
        )
        recording_catalog = _RecordingCatalogProvider(base_catalog, seen_offers)
        cached_catalog = CachedCatalogProvider(
            recording_catalog,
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
            if max_cost_usd is not None and cumulative_cost_usd >= max_cost_usd:
                aborted_by_cost_cap = True
                failures.append(
                    f"turn {turn_idx}: aborted by cumulative cost cap (${max_cost_usd})"
                )
                break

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

            if live_tolerant and turn.expected_action in {TurnAction.SEARCH, TurnAction.COMPARE}:
                if result.action not in {TurnAction.SEARCH, TurnAction.COMPARE}:
                    failures.append(
                        f"turn {turn_idx}: action={result.action.value} != expected search/compare"
                    )
                if result.status != turn.expected_status:
                    failures.append(
                        f"turn {turn_idx}: status={result.status.value} != "
                        f"expected={turn.expected_status.value}"
                    )
            else:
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

            if not live_tolerant and turn.expected_store is not None:
                if result.active_intent is None:
                    failures.append(f"turn {turn_idx}: missing active_intent for store check")
                elif result.active_intent.store != turn.expected_store:
                    failures.append(
                        f"turn {turn_idx}: store={result.active_intent.store.value} != "
                        f"{turn.expected_store.value}"
                    )

            if turn.expected_max_budget is not None:
                if not live_tolerant:
                    if result.active_intent is None:
                        failures.append(f"turn {turn_idx}: missing active_intent for budget check")
                    elif result.active_intent.max_budget != turn.expected_max_budget:
                        failures.append(
                            f"turn {turn_idx}: max_budget={result.active_intent.max_budget} != "
                            f"{turn.expected_max_budget}"
                        )
                budget_limit = (
                    result.active_intent.max_budget
                    if (live_tolerant and result.active_intent is not None)
                    else turn.expected_max_budget
                )
                if budget_limit is not None and any(
                    o.offer.price > budget_limit for o in result.top_offers
                ):
                    failures.append(f"turn {turn_idx}: offer exceeded max_budget")

            if (
                not live_tolerant
                and turn.expected_min_rating is not None
                and (
                    result.active_intent is None
                    or result.active_intent.min_rating != turn.expected_min_rating
                )
            ):
                failures.append(f"turn {turn_idx}: min_rating mismatch")

            if (
                not live_tolerant
                and turn.expected_catalog_called is not None
                and result.telemetry.catalog_called != turn.expected_catalog_called
            ):
                failures.append(
                    f"turn {turn_idx}: catalog_called={result.telemetry.catalog_called} != "
                    f"{turn.expected_catalog_called}"
                )

            if (
                not live_tolerant
                and turn.expected_cache_hit is not None
                and result.telemetry.catalog_cache_hit != turn.expected_cache_hit
            ):
                failures.append(
                    f"turn {turn_idx}: cache_hit={result.telemetry.catalog_cache_hit} != "
                    f"{turn.expected_cache_hit}"
                )

            if (
                not live_tolerant
                and turn.expected_offer_count is not None
                and len(result.top_offers) != turn.expected_offer_count
            ):
                failures.append(
                    f"turn {turn_idx}: offer_count={len(result.top_offers)} != "
                    f"{turn.expected_offer_count}"
                )

            if not live_tolerant and turn.expected_degraded_fewer_than_k is not None:
                if result.ranking_result is None:
                    failures.append(f"turn {turn_idx}: missing ranking_result")
                elif (
                    result.ranking_result.degraded_fewer_than_k
                    != turn.expected_degraded_fewer_than_k
                ):
                    failures.append(f"turn {turn_idx}: degraded_fewer_than_k mismatch")

            returned_ids = [o.offer.offer_id for o in result.top_offers]
            if not live_tolerant:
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

            if not _check_offer_grounding(result, seen_offers):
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
                    not live_tolerant
                    and turn.expected_tier_used is not None
                    and trace.tier_used != turn.expected_tier_used
                ):
                    failures.append(
                        f"turn {turn_idx}: tier_used={trace.tier_used} != "
                        f"expected={turn.expected_tier_used}"
                    )
                effective_mode = (
                    CatalogSourceMode.LIVE
                    if (live_tolerant or (trace.catalog_called and not trace.catalog_cache_hit))
                    and trace.catalog_called
                    else trace.catalog_source_mode
                )
                turn_cost = calculate_turn_cost(
                    trace.llm_calls,
                    catalog_called=trace.catalog_called,
                    catalog_source_mode=effective_mode,
                    catalog_cache_hit=trace.catalog_cache_hit,
                    serper_cost_per_call_usd=serper_unit_cost,
                )
                max_turn_cost = max(max_turn_cost, turn_cost.total_cost_usd)
                cumulative_cost_usd += turn_cost.total_cost_usd
            elif turn.expected_scope is not None or (
                not live_tolerant and turn.expected_tier_used is not None
            ):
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
        if aborted_by_cost_cap:
            break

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
        total_cost_usd=cumulative_cost_usd,
        aborted_by_cost_cap=aborted_by_cost_cap,
        results=tuple(case_results),
    )


def _has_secret(value: object) -> bool:
    if value is None:
        return False
    get_secret = getattr(value, "get_secret_value", None)
    if callable(get_secret):
        return bool(str(get_secret()).strip())
    return bool(str(value).strip())


def resolve_live_eval_scenarios(
    scenarios: Sequence[GoldenEvalScenario] | None = None,
    *,
    max_cases: int = LIVE_EVAL_MAX_CASES_LIMIT,
    curated_only: bool | None = None,
) -> tuple[GoldenEvalScenario, ...]:
    """Select curated live evaluation scenarios in order, clamped to <= 20 cases."""
    dataset = load_golden_dataset() if scenarios is None else scenarios
    filter_curated = (scenarios is None) if curated_only is None else curated_only
    clamped = max(1, min(LIVE_EVAL_MAX_CASES_LIMIT, int(max_cases)))
    if not filter_curated:
        return tuple(dataset[:clamped])
    by_id = {scenario.eval_id: scenario for scenario in dataset}
    selected: list[GoldenEvalScenario] = []
    for eval_id in LIVE_EVAL_CASE_IDS:
        if eval_id in by_id:
            selected.append(by_id[eval_id])
            if len(selected) >= clamped:
                break
    return tuple(selected)


async def run_live_eval_suite(
    settings: AppSettings,
    *,
    max_cases: int = LIVE_EVAL_MAX_CASES_LIMIT,
    max_cost_usd: Decimal = Decimal("0.50"),
    llm_client_factories: Mapping[str, Callable[[AppSettings], LLMClient | None]] | None = None,
    catalog_provider_override: CatalogProvider | None = None,
    scenarios: Sequence[GoldenEvalScenario] | None = None,
) -> LiveEvalReport:
    """Run sequential Gemini and Groq live passes with real Serper and strict spend caps."""
    effective_max_cases = max(1, min(LIVE_EVAL_MAX_CASES_LIMIT, int(max_cases)))
    selected = resolve_live_eval_scenarios(
        scenarios,
        max_cases=effective_max_cases,
        curated_only=scenarios is None,
    )
    owns_catalog = catalog_provider_override is None
    if catalog_provider_override is not None:
        catalog_provider = catalog_provider_override
    else:
        serper_settings = settings.model_copy(update={"catalog_mode": "serper"})
        catalog_provider = create_catalog_provider(serper_settings)

    pass_specs: list[tuple[str, str, bool]] = [
        ("gemini", settings.llm_primary_model, _has_secret(settings.gemini_api_key)),
        (
            "groq",
            settings.llm_fallback_model or "groq/llama-3.3-70b-versatile",
            _has_secret(settings.groq_api_key) and bool(settings.llm_fallback_model),
        ),
    ]

    passes: list[ProviderEvalPassResult] = []
    skipped_passes: list[str] = []
    total_cost = Decimal("0")
    aborted = False

    try:
        for provider_name, model_spec, key_present in pass_specs:
            custom_factory = (
                llm_client_factories.get(provider_name)
                if llm_client_factories is not None
                else None
            )
            if custom_factory is None and not key_present:
                skipped_passes.append(provider_name)
                continue

            if total_cost >= max_cost_usd:
                aborted = True
                skipped_passes.append(provider_name)
                break

            pass_settings = settings.model_copy(
                update={
                    "llm_mode": "live",
                    "llm_primary_model": model_spec,
                    "llm_fallback_model": None,
                }
            )
            client = (
                custom_factory(pass_settings)
                if custom_factory is not None
                else create_llm_client(pass_settings)
            )
            if client is None:
                skipped_passes.append(provider_name)
                continue

            remaining_budget = max(Decimal("0"), max_cost_usd - total_cost)
            try:
                summary = await evaluate_scenarios(
                    selected,
                    llm_client_override=client,
                    force_live_llm=True,
                    catalog_provider_override=catalog_provider,
                    live_tolerant=True,
                    max_cost_usd=remaining_budget,
                    pricing_settings=pass_settings,
                )
            finally:
                aclose = getattr(client, "aclose", None)
                if callable(aclose):
                    await aclose()

            total_cost += summary.total_cost_usd
            if summary.aborted_by_cost_cap or total_cost > max_cost_usd:
                aborted = True

            passes.append(
                ProviderEvalPassResult(
                    provider=provider_name,
                    model=model_spec,
                    summary=summary,
                    total_cost_usd=summary.total_cost_usd,
                    aborted_by_cost_cap=summary.aborted_by_cost_cap,
                )
            )
    finally:
        if owns_catalog:
            aclose_catalog = getattr(catalog_provider, "aclose", None)
            if callable(aclose_catalog):
                await aclose_catalog()

    return LiveEvalReport(
        generated_at_iso=datetime.now(UTC).isoformat(),
        prompt_version=PROMPT_VERSION,
        scoring_version=SCORING_VERSION,
        catalog_version=settings.catalog_version,
        catalog_mode=settings.catalog_mode if catalog_provider_override is None else "override",
        max_cases=effective_max_cases,
        max_cost_usd=max_cost_usd,
        total_cost_usd=total_cost,
        aborted_by_cost_cap=aborted,
        passes=tuple(passes),
        skipped_passes=tuple(skipped_passes),
    )


def format_live_eval_markdown(
    report: LiveEvalReport, *, settings: AppSettings | None = None
) -> str:
    """Format a sanitized Markdown summary with version fingerprints and KPI pass rates."""
    lines = [
        "# Weekly Live Eval Gate Report",
        "",
        f"- **Generated At (UTC)**: `{report.generated_at_iso}`",
        f"- **Prompt Version**: `{report.prompt_version}`",
        f"- **Scoring Version**: `{report.scoring_version}`",
        f"- **Catalog Version**: `{report.catalog_version}`",
        f"- **Max Cases**: `{report.max_cases}`",
        (
            f"- **Total Estimated Cost (USD)**: `${report.total_cost_usd:.6f}` / "
            f"`${report.max_cost_usd:.2f}`"
        ),
        f"- **Cost Cap Aborted**: `{report.aborted_by_cost_cap}`",
        "",
        (
            "| Provider | Model | Cases | Pass Rate | Hallucination | "
            "Anti-Accessory | Safety | Cost (USD) |"
        ),
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for p in report.passes:
        lines.append(
            f"| {p.provider} | `{p.model}` | {p.summary.passed_cases}/{p.summary.total_cases} | "
            f"{p.summary.pass_rate:.1%} | {p.summary.hallucination_rate:.1%} | "
            f"{p.summary.anti_accessory_compliance_rate:.1%} | "
            f"{p.summary.safety_compliance_rate:.1%} | ${p.total_cost_usd:.6f} |"
        )
    if report.skipped_passes:
        lines.extend(["", f"- **Skipped Passes**: `{', '.join(report.skipped_passes)}`"])
    return scrub_sensitive_text("\n".join(lines) + "\n", settings=settings)


def write_live_eval_report(
    report: LiveEvalReport,
    output_dir: Path,
    *,
    settings: AppSettings | None = None,
) -> tuple[Path, Path]:
    """Write secret-scrubbed live-eval-report.json and live-eval-report.md artifacts."""
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "live-eval-report.json"
    md_path = output_dir / "live-eval-report.md"
    raw_json = scrub_sensitive_text(report.model_dump_json(indent=2) + "\n", settings=settings)
    json_path.write_text(raw_json, encoding="utf-8")
    md_path.write_text(format_live_eval_markdown(report, settings=settings), encoding="utf-8")
    return json_path, md_path
