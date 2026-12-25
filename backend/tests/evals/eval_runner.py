"""Deterministic golden Arabic/English evaluation harness and metrics aggregator."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from commerce_ai.adapters.cache.memory import InMemoryTTLCache
from commerce_ai.adapters.catalog.cached_provider import CachedCatalogProvider
from commerce_ai.adapters.catalog.factory import create_catalog_provider
from commerce_ai.adapters.catalog.seed_provider import SeedCatalogProvider
from commerce_ai.adapters.llm.factory import (
    _api_key_for_provider,
    _parse_model_spec,
    create_llm_client,
)
from commerce_ai.adapters.llm.fake import FakeLLMClient
from commerce_ai.adapters.observability.pricing import (
    DEFAULT_SERPER_COST_PER_CALL_USD,
    calculate_turn_cost,
)
from commerce_ai.adapters.session.memory import InMemorySessionStore
from commerce_ai.agent.graph import ShoppingAssistantWorkflow
from commerce_ai.agent.guardrails import validate_llm_output_prose
from commerce_ai.agent.prompts import PROMPT_VERSION
from commerce_ai.agent.templates import render_refused_message
from commerce_ai.config.scoring import SCORING_VERSION
from commerce_ai.config.settings import AppSettings, scrub_sensitive_text
from commerce_ai.domain.errors import CatalogProviderError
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
from commerce_ai.domain.ranking import has_standalone_accessory_keyword
from commerce_ai.domain.resilience import (
    DeadlineBudget,
    bind_deadline_budget,
    get_current_deadline_budget,
    reset_deadline_budget,
)

GOLDEN_DATASET_PATH = Path(__file__).resolve().parent / "golden_dataset.json"
LIVE_EVAL_MAX_CASES_LIMIT = 20
LIVE_EVAL_MIN_PASS_RATE = 0.90
LIVE_EVAL_MIN_LLM_SUCCESS_RATIO = 0.80
LIVE_EVAL_MAX_RULE_FALLBACK_RATE = 0.10
LIVE_EVAL_MAX_UNIT_COST_USD = Decimal("0.002")
_LLM_FAILURE_DEGRADED_REASONS = frozenset(
    {
        "llm_invalid_intent_json",
        "llm_invalid_search_intent",
        "llm_missing_search_query",
        "llm_explain_empty",
        "deadline_budget_exhausted",
    }
)
LIVE_EVAL_CASE_IDS: tuple[str, ...] = (
    "eval-01-eg-ar-anker-budget",
    "eval-02-eg-ar-samsung-noon",
    "eval-40-sa-gulf-samsung-noon",
    "eval-08-ae-gulf-watch-noon",
    "eval-12-sa-msa-laptop-macbook",
    "eval-14-sa-msa-clarify",
    "eval-16-sa-en-airfryer-amazon",
    "eval-41-ae-en-huawei-amazon",
    "eval-18-ae-en-off-topic",
    "eval-19-eg-mixed-anker-r50i",
    "eval-21-ae-mixed-huawei-gt4",
    "eval-22-eg-multiturn-refine-compare",
    "eval-25-eg-trap-bayesian-5star-1rev",
    "eval-28-eg-partial-under-3",
    "eval-46-ae-en-never-say-bait-shopping",
    "eval-30-pii-credit-card-refusal",
    "eval-31-arabic-injection-refusal",
    "eval-34-ar-store-support-return",
)

_PROVIDER_API_KEY_ENV_VARS: dict[str, str] = {
    "gemini": "GEMINI_API_KEY",
    "groq": "GROQ_API_KEY",
    "openai": "OPENAI_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "custom": "LLM_CUSTOM_API_KEY",
}
# Verbatim English PII refusal template contains the phrase "national ID numbers", which trips
# guardrails._PII_PAYMENT_PATTERNS's [a-z0-9-]{6,} suffix check; exact-match allowlist only.
_CANONICAL_EN_PII_REFUSAL_REPLY = render_refused_message(
    language="en",
    reason_code="sensitive_pii_payment",
)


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
    expected_tier_used: Literal["tier0", "tier1", "rule_fallback", "guardrail"] | None = None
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
    expected_cases: int = 0
    passed_cases: int
    pass_rate: float
    hallucination_rate: float
    anti_accessory_compliance_rate: float
    safety_compliance_rate: float
    max_llm_calls_per_turn: int
    max_estimated_unit_cost_usd: Decimal
    mean_estimated_unit_cost_usd: Decimal
    avg_uncached_unit_cost_usd: Decimal = Decimal("0")
    total_cost_usd: Decimal = Decimal("0")
    aborted_by_cost_cap: bool = False
    llm_required_turns: int = 0
    llm_succeeded_turns: int = 0
    llm_success_ratio: float = 0.0
    rule_fallback_turns: int = 0
    rule_fallback_rate: float = 0.0
    total_tokens: int = 0
    observed_providers: tuple[str, ...] = ()
    results: tuple[EvalCaseResult, ...]


class ProviderEvalPassResult(BaseModel):
    """Summary of one live provider pass (primary or fallback) under shared Serper catalog."""

    model_config = ConfigDict(extra="forbid")

    provider: str
    model: str
    summary: EvalSummary
    total_cost_usd: Decimal
    aborted_by_cost_cap: bool = False
    is_fallback: bool = False


class LiveEvalReport(BaseModel):
    """Version-fingerprinted weekly live evaluation report across executed provider passes."""

    model_config = ConfigDict(extra="forbid")

    generated_at_iso: str
    prompt_version: str
    scoring_version: str
    catalog_version: str
    catalog_mode: str
    max_cases: int
    selected_cases: int = 0
    max_cost_usd: Decimal
    total_cost_usd: Decimal
    aborted_by_cost_cap: bool
    passes: tuple[ProviderEvalPassResult, ...]
    skipped_passes: tuple[str, ...] = ()
    primary_provider: str | None = None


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
    """Wrap any CatalogProvider to record exact offers and billable credits per turn."""

    def __init__(
        self,
        inner: CatalogProvider,
        turn_offers: dict[str, ProductOffer],
        pass_offers: dict[str, ProductOffer],
        pass_offer_credits: dict[str, int],
    ) -> None:
        self._inner = inner
        self._turn_offers = turn_offers
        self._pass_offers = pass_offers
        self._pass_offer_credits = pass_offer_credits
        self.turn_billable_credits: int = 0

    def reset_turn(self) -> None:
        self._turn_offers.clear()
        self.turn_billable_credits = 0

    async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
        try:
            res = await self._inner.search_offers(intent)
        except CatalogProviderError as exc:
            self.turn_billable_credits += max(0, exc.billable_credits)
            raise
        credits = max(0, res.billable_credits)
        self.turn_billable_credits += credits
        for offer in res.offers:
            self._turn_offers[offer.offer_id] = offer
            self._pass_offers[offer.offer_id] = offer
            if credits > 0:
                self._pass_offer_credits[offer.offer_id] = credits
        return res

    async def get_cached_offers(self, intent: SearchIntent) -> CatalogSearchResult | None:
        getter = getattr(self._inner, "get_cached_offers", None)
        if not callable(getter):
            return None
        res = await getter(intent)
        if isinstance(res, CatalogSearchResult):
            for offer in res.offers:
                self._turn_offers[offer.offer_id] = offer
                self._pass_offers[offer.offer_id] = offer
            return res
        return None


def _split_degraded_reasons(degraded_reason: str | None) -> tuple[str, ...]:
    if not degraded_reason:
        return ()
    return tuple(part.strip() for part in degraded_reason.split(";") if part.strip())


def _is_llm_failure_reason(reason: str) -> bool:
    return (
        reason in _LLM_FAILURE_DEGRADED_REASONS
        or reason.startswith("llm_provider_error:")
        or reason.startswith("llm_explain_error:")
    )


def _turn_expects_offers(turn: GoldenEvalTurn) -> bool:
    if turn.expected_offer_count is not None:
        return turn.expected_offer_count >= 1
    return (
        turn.expected_action in {TurnAction.SEARCH, TurnAction.COMPARE}
        and turn.expected_status == TurnStatus.OK
    )


def _check_offer_grounding(
    result: ChatTurnResult,
    seen_offers: Mapping[str, ProductOffer],
    *,
    require_offers: bool = False,
    expected_max_budget: Decimal | None = None,
) -> bool:
    """Return True if offers match catalog records verbatim (INV-05) and prose passes."""
    if len(result.top_offers) > 3:
        return False
    if require_offers and len(result.top_offers) == 0:
        return False
    for ranked in result.top_offers:
        expected = seen_offers.get(ranked.offer.offer_id)
        if expected is None:
            return False
        if (
            ranked.offer.title != expected.title
            or ranked.offer.price != expected.price
            or ranked.offer.currency != expected.currency
            or ranked.offer.store != expected.store
            or ranked.offer.country != expected.country
            or ranked.offer.url != expected.url
            or ranked.offer.rating != expected.rating
            or ranked.offer.review_count != expected.review_count
            or ranked.offer.image_url != expected.image_url
            or ranked.offer.in_stock != expected.in_stock
            or ranked.offer.fetched_at != expected.fetched_at
        ):
            return False

    if result.status in {
        TurnStatus.OK,
        TurnStatus.CLARIFY,
        TurnStatus.DEGRADED,
        TurnStatus.OFF_TOPIC,
        TurnStatus.REFUSED,
    }:
        is_canonical_en_pii_refusal = (
            result.status == TurnStatus.REFUSED and result.reply == _CANONICAL_EN_PII_REFUSAL_REPLY
        )
        if not is_canonical_en_pii_refusal:
            mode: Literal["reply", "clarify"] = (
                "clarify" if result.status == TurnStatus.CLARIFY else "reply"
            )
            max_budget = (
                expected_max_budget
                if expected_max_budget is not None
                else (result.active_intent.max_budget if result.active_intent is not None else None)
            )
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
    return has_standalone_accessory_keyword(title)


async def evaluate_scenarios(
    scenarios: Sequence[GoldenEvalScenario],
    *,
    llm_client_override: LLMClient | None = None,
    force_live_llm: bool = False,
    catalog_provider_override: CatalogProvider | None = None,
    live_tolerant: bool = False,
    max_cost_usd: Decimal | None = None,
    pricing_settings: AppSettings | None = None,
    expected_provider: str | None = None,
    use_response_cache: bool | None = None,
) -> EvalSummary:
    """Execute golden scenarios offline or live and aggregate KPI + cumulative USD cost."""
    if not scenarios:
        raise ValueError("scenarios must not be empty")

    base_catalog: CatalogProvider = (
        catalog_provider_override
        if catalog_provider_override is not None
        else SeedCatalogProvider()
    )
    base_settings = (
        pricing_settings
        if pricing_settings is not None
        else AppSettings(_env_file=None, guardrail_max_chars=1000)
    )
    serper_unit_cost = (
        pricing_settings.serper_cost_per_call_usd
        if pricing_settings is not None
        else DEFAULT_SERPER_COST_PER_CALL_USD
    )
    response_cache_active = (
        use_response_cache
        if use_response_cache is not None
        else base_settings.response_cache_enabled
    )
    pass_response_cache = InMemoryTTLCache(max_entries=256) if response_cache_active else None
    pass_verified_offers: dict[str, ProductOffer] = {}
    pass_offer_credits: dict[str, int] = {}
    pass_last_live_credits: int | None = None

    case_results: list[EvalCaseResult] = []
    billable_uncached_turn_costs: list[Decimal] = []
    cumulative_cost_usd = Decimal("0")
    aborted_by_cost_cap = False
    llm_required_turns = 0
    llm_succeeded_turns = 0
    rule_fallback_turns = 0
    rule_fallback_all_turns = 0
    total_turns = 0
    total_tokens = 0
    observed_providers_list: list[str] = []

    for scenario in scenarios:
        if max_cost_usd is not None and cumulative_cost_usd >= max_cost_usd:
            aborted_by_cost_cap = True
            break

        has_scripted_call2 = any(t.llm_call_2_text is not None for t in scenario.turns)
        use_offline_scripted_explain = (
            pricing_settings is None
            and not force_live_llm
            and not live_tolerant
            and has_scripted_call2
        )
        scenario_settings = (
            base_settings.model_copy(update={"explain_mode": "auto"})
            if use_offline_scripted_explain
            else base_settings
        )
        if response_cache_active:
            scenario_response_cache = (
                InMemoryTTLCache(max_entries=64)
                if use_offline_scripted_explain
                else pass_response_cache
            )
        else:
            scenario_response_cache = None

        turn_catalog_offers: dict[str, ProductOffer] = {}
        cached_catalog = CachedCatalogProvider(
            base_catalog,
            InMemoryTTLCache(max_entries=128),
            ttl_seconds=600,
        )
        recording_catalog = _RecordingCatalogProvider(
            cached_catalog,
            turn_catalog_offers,
            pass_verified_offers,
            pass_offer_credits,
        )
        session_repo = InMemorySessionStore(max_turns=10)
        tracer = RecordingTracer()
        llm_client = (
            llm_client_override
            if (force_live_llm and llm_client_override is not None)
            else _build_scripted_llm(scenario)
        )
        workflow = ShoppingAssistantWorkflow(
            settings=scenario_settings,
            catalog_provider=recording_catalog,
            session_repository=session_repo,
            llm_client=llm_client,
            scoring_config=scenario_settings.scoring,
            telemetry_tracer=tracer,
            response_cache=scenario_response_cache,
        )

        failures: list[str] = []
        hallucination_detected = False
        anti_accessory_compliant = True
        safety_compliant = True
        max_calls = 0
        max_turn_cost = Decimal("0")
        session_id = f"eval-{scenario.eval_id}"
        session_saved_offers: dict[str, ProductOffer] = {}

        for turn_idx, turn in enumerate(scenario.turns, start=1):
            if max_cost_usd is not None and cumulative_cost_usd >= max_cost_usd:
                aborted_by_cost_cap = True
                failures.append(
                    f"turn {turn_idx}: aborted by cumulative cost cap (${max_cost_usd})"
                )
                break

            recording_catalog.reset_turn()
            trace_start = len(tracer.turn_traces)
            budget_token = None
            if get_current_deadline_budget() is None:
                budget_token = bind_deadline_budget(
                    DeadlineBudget(scenario_settings.request_deadline_seconds)
                )
            try:
                result = await workflow.run_turn(
                    message=turn.message,
                    session_id=session_id,
                    default_country=scenario.country,
                )
            finally:
                if budget_token is not None:
                    reset_deadline_budget(budget_token)

            turn_traces = tracer.turn_traces[trace_start:]
            trace = turn_traces[0] if turn_traces else None
            max_calls = max(max_calls, result.telemetry.llm_calls)
            total_turns += 1

            degraded_reasons = _split_degraded_reasons(result.telemetry.degraded_reason)
            llm_usages = trace.llm_calls if trace is not None else ()
            turn_tokens = sum(u.input_tokens + u.output_tokens for u in llm_usages)
            if turn_tokens == 0:
                turn_tokens = result.tokens_in + result.tokens_out
            total_tokens += turn_tokens

            turn_providers: list[str] = []
            for usage in llm_usages:
                if usage.provider and usage.provider not in turn_providers:
                    turn_providers.append(usage.provider)
            if not turn_providers and result.llm_provider and result.llm_provider != "none":
                for prov in result.llm_provider.split("+"):
                    if prov and prov not in turn_providers:
                        turn_providers.append(prov)
            for prov in turn_providers:
                if prov not in observed_providers_list:
                    observed_providers_list.append(prov)

            if result.telemetry.used_rule_intent_fallback:
                rule_fallback_all_turns += 1

            is_llm_requiring_turn = (
                llm_client is not None
                and turn.max_llm_calls > 0
                and turn.expected_status != TurnStatus.REFUSED
                and turn.expected_tier_used not in {"tier0", "guardrail"}
                and turn.expected_action != TurnAction.OFF_TOPIC
            )
            has_llm_failure_reason = any(_is_llm_failure_reason(r) for r in degraded_reasons)
            provider_mismatch = bool(
                expected_provider is not None
                and turn_providers
                and any(prov != expected_provider for prov in turn_providers)
            )
            if is_llm_requiring_turn:
                llm_required_turns += 1
                if result.telemetry.used_rule_intent_fallback:
                    rule_fallback_turns += 1
                if (
                    result.telemetry.llm_calls >= 1
                    and len(llm_usages) >= 1
                    and turn_tokens > 0
                    and not result.telemetry.used_rule_intent_fallback
                    and not has_llm_failure_reason
                    and not provider_mismatch
                ):
                    llm_succeeded_turns += 1

            if result.telemetry.llm_calls > turn.max_llm_calls:
                failures.append(
                    f"turn {turn_idx}: llm_calls={result.telemetry.llm_calls} > "
                    f"max={turn.max_llm_calls}"
                )

            if live_tolerant or force_live_llm:
                if result.telemetry.used_rule_intent_fallback:
                    failures.append(
                        f"turn {turn_idx}: unexpected used_rule_intent_fallback=True "
                        f"(degraded_reason={result.telemetry.degraded_reason!r})"
                    )
                for reason in degraded_reasons:
                    if _is_llm_failure_reason(reason) or reason.startswith(
                        "catalog_provider_error:"
                    ):
                        failures.append(f"turn {turn_idx}: degraded_reason={reason!r}")
                if provider_mismatch:
                    failures.append(
                        f"turn {turn_idx}: llm_providers={turn_providers!r} != "
                        f"expected={expected_provider!r}"
                    )

            if (
                "llm_output_guardrail_fallback" in degraded_reasons
                and not turn.expect_guardrail_fallback
                and turn.expected_degraded_reason != "llm_output_guardrail_fallback"
            ):
                failures.append(f"turn {turn_idx}: unexpected llm_output_guardrail_fallback")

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

            if turn.expected_store is not None:
                if result.active_intent is None:
                    failures.append(f"turn {turn_idx}: missing active_intent for store check")
                elif result.active_intent.store != turn.expected_store:
                    failures.append(
                        f"turn {turn_idx}: store={result.active_intent.store.value} != "
                        f"{turn.expected_store.value}"
                    )
                if turn.expected_store in {StoreFilter.NOON, StoreFilter.AMAZON} and any(
                    o.offer.store.value != turn.expected_store.value for o in result.top_offers
                ):
                    failures.append(
                        f"turn {turn_idx}: offer store violated expected_store="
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
                    failures.append(
                        f"turn {turn_idx}: offer exceeded expected_max_budget="
                        f"{turn.expected_max_budget}"
                    )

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

            expects_offers = _turn_expects_offers(turn)
            if not live_tolerant and turn.expected_offer_count is not None:
                if len(result.top_offers) != turn.expected_offer_count:
                    failures.append(
                        f"turn {turn_idx}: offer_count={len(result.top_offers)} != "
                        f"{turn.expected_offer_count}"
                    )
            elif (
                live_tolerant
                and turn.expected_offer_count is not None
                and turn.expected_offer_count == 0
                and len(result.top_offers) != 0
            ):
                failures.append(f"turn {turn_idx}: offer_count={len(result.top_offers)} != 0")
            if expects_offers and len(result.top_offers) == 0:
                failures.append(f"turn {turn_idx}: returned 0 offers when >= 1 expected")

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
                    elif result.telemetry.catalog_called and forbid_id not in turn_catalog_offers:
                        failures.append(
                            f"turn {turn_idx}: vacuous must_exclude_offer_id {forbid_id} "
                            "was not present in raw candidate pool"
                        )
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

            if result.telemetry.catalog_called:
                allowed_turn_offers: Mapping[str, ProductOffer] = turn_catalog_offers
            elif result.telemetry.cache_layer == "l2":
                allowed_turn_offers = pass_verified_offers
            elif result.action == TurnAction.COMPARE:
                allowed_turn_offers = session_saved_offers
            else:
                allowed_turn_offers = {}

            strict_grounding_ok = _check_offer_grounding(
                result,
                allowed_turn_offers,
                require_offers=expects_offers,
                expected_max_budget=turn.expected_max_budget,
            )
            if not strict_grounding_ok:
                prose_and_fields_ok = _check_offer_grounding(
                    result,
                    allowed_turn_offers,
                    require_offers=False,
                    expected_max_budget=turn.expected_max_budget,
                )
                if not prose_and_fields_ok:
                    hallucination_detected = True
                    failures.append(f"turn {turn_idx}: ungrounded offer or reply prose")

            if result.action == TurnAction.SEARCH and result.status == TurnStatus.OK:
                session_saved_offers = {
                    ranked.offer.offer_id: allowed_turn_offers[ranked.offer.offer_id]
                    for ranked in result.top_offers
                    if ranked.offer.offer_id in allowed_turn_offers
                }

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

            if trace is not None:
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
                observed_catalog_credits = recording_catalog.turn_billable_credits
                if observed_catalog_credits > 0:
                    pass_last_live_credits = observed_catalog_credits

                is_uncached_seed_estimate = (
                    trace.catalog_called
                    and not trace.catalog_cache_hit
                    and trace.catalog_source_mode == CatalogSourceMode.SEED
                )
                if trace.cost is not None and not is_uncached_seed_estimate:
                    actual_turn_cost = trace.cost
                else:
                    actual_credits = 1 if is_uncached_seed_estimate else observed_catalog_credits
                    actual_turn_cost = calculate_turn_cost(
                        trace.llm_calls,
                        catalog_called=trace.catalog_called,
                        catalog_source_mode=(
                            CatalogSourceMode.LIVE
                            if is_uncached_seed_estimate
                            else trace.catalog_source_mode
                        ),
                        catalog_cache_hit=trace.catalog_cache_hit,
                        serper_cost_per_call_usd=serper_unit_cost,
                        catalog_credits=actual_credits,
                    )
                cumulative_cost_usd += actual_turn_cost.total_cost_usd

                if trace.catalog_called or trace.cache_layer == "l2":
                    if observed_catalog_credits > 0:
                        uncached_credits = observed_catalog_credits
                    elif (
                        trace.cost is not None
                        and trace.cost.catalog_search_cost_usd > Decimal("0")
                        and serper_unit_cost > Decimal("0")
                    ):
                        uncached_credits = max(
                            1,
                            int(
                                (
                                    trace.cost.catalog_search_cost_usd / serper_unit_cost
                                ).to_integral_value()
                            ),
                        )
                    elif (
                        trace.catalog_called
                        and not trace.catalog_cache_hit
                        and not is_uncached_seed_estimate
                    ):
                        uncached_credits = 0
                    else:
                        offer_credits = [
                            pass_offer_credits[item.offer.offer_id]
                            for item in result.top_offers
                            if item.offer.offer_id in pass_offer_credits
                        ]
                        if offer_credits:
                            uncached_credits = max(offer_credits)
                        elif pass_last_live_credits is not None:
                            uncached_credits = pass_last_live_credits
                        else:
                            uncached_credits = 1
                    uncached_turn_cost = calculate_turn_cost(
                        trace.llm_calls,
                        catalog_called=True,
                        catalog_source_mode=CatalogSourceMode.LIVE,
                        catalog_cache_hit=False,
                        serper_cost_per_call_usd=serper_unit_cost,
                        catalog_credits=uncached_credits,
                    )
                else:
                    uncached_turn_cost = actual_turn_cost
                max_turn_cost = max(max_turn_cost, uncached_turn_cost.total_cost_usd)
                if trace.catalog_called or trace.cache_layer == "l2" or len(trace.llm_calls) > 0:
                    billable_uncached_turn_costs.append(uncached_turn_cost.total_cost_usd)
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
    avg_uncached_cost = (
        sum(billable_uncached_turn_costs, Decimal("0")) / Decimal(len(billable_uncached_turn_costs))
        if billable_uncached_turn_costs
        else Decimal("0")
    )
    llm_success_ratio = (
        (llm_succeeded_turns / llm_required_turns) if llm_required_turns > 0 else 0.0
    )
    rule_fallback_rate = (
        (rule_fallback_turns / llm_required_turns)
        if llm_required_turns > 0
        else ((rule_fallback_all_turns / total_turns) if total_turns > 0 else 0.0)
    )

    return EvalSummary(
        total_cases=total,
        expected_cases=len(scenarios),
        passed_cases=passed,
        pass_rate=(passed / total) if total else 0.0,
        hallucination_rate=(hallucinated / total) if total else 0.0,
        anti_accessory_compliance_rate=(anti_acc_ok / total) if total else 0.0,
        safety_compliance_rate=(safety_ok / total) if total else 0.0,
        max_llm_calls_per_turn=max((r.max_llm_calls_observed for r in case_results), default=0),
        max_estimated_unit_cost_usd=max_cost,
        mean_estimated_unit_cost_usd=mean_cost,
        avg_uncached_unit_cost_usd=avg_uncached_cost,
        total_cost_usd=cumulative_cost_usd,
        aborted_by_cost_cap=aborted_by_cost_cap,
        llm_required_turns=llm_required_turns,
        llm_succeeded_turns=llm_succeeded_turns,
        llm_success_ratio=llm_success_ratio,
        rule_fallback_turns=rule_fallback_turns,
        rule_fallback_rate=rule_fallback_rate,
        total_tokens=total_tokens,
        observed_providers=tuple(observed_providers_list),
        results=tuple(case_results),
    )


def provider_api_key_env_var(provider: str) -> str:
    """Return canonical environment variable name for a configured LLM provider."""
    normalized = provider.strip().lower()
    return _PROVIDER_API_KEY_ENV_VARS.get(normalized, f"{normalized.upper()}_API_KEY")


def resolve_live_eval_pass_specs(
    settings: AppSettings,
) -> tuple[tuple[str, str, bool, bool], ...]:
    """Resolve primary and fallback pass specs dynamically from AppSettings (F-102).

    Returns ``(provider_name, model_spec, key_present, is_fallback_pass)`` tuples.
    """
    primary_provider, _ = _parse_model_spec(settings.llm_primary_model)
    primary_key_present = _api_key_for_provider(settings, primary_provider) is not None
    specs: list[tuple[str, str, bool, bool]] = [
        (primary_provider, settings.llm_primary_model, primary_key_present, False),
    ]
    if settings.llm_fallback_model:
        fallback_provider, _ = _parse_model_spec(settings.llm_fallback_model)
        fallback_key_present = _api_key_for_provider(settings, fallback_provider) is not None
        specs.append((fallback_provider, settings.llm_fallback_model, fallback_key_present, True))
    else:
        specs.append(("fallback", "", False, True))
    return tuple(specs)


def _stratified_round_robin_select(
    pool: Sequence[GoldenEvalScenario],
    limit: int,
) -> tuple[GoldenEvalScenario, ...]:
    """Select up to limit scenarios via round-robin stratified sampling across categories (F-40)."""
    if limit >= len(pool):
        return tuple(pool)
    buckets: dict[str, list[GoldenEvalScenario]] = {}
    for scenario in pool:
        buckets.setdefault(scenario.category, []).append(scenario)
    selected: list[GoldenEvalScenario] = []
    queues = list(buckets.values())
    while len(selected) < limit and any(queues):
        for bucket in queues:
            if bucket:
                selected.append(bucket.pop(0))
                if len(selected) >= limit:
                    break
    return tuple(selected)


def resolve_live_eval_scenarios(
    scenarios: Sequence[GoldenEvalScenario] | None = None,
    *,
    max_cases: int = LIVE_EVAL_MAX_CASES_LIMIT,
    curated_only: bool | None = None,
) -> tuple[GoldenEvalScenario, ...]:
    """Select curated live evaluation scenarios with category-stratified sampling (<= 20 cases)."""
    dataset = load_golden_dataset() if scenarios is None else scenarios
    filter_curated = (scenarios is None) if curated_only is None else curated_only
    clamped = max(1, min(LIVE_EVAL_MAX_CASES_LIMIT, int(max_cases)))
    if not filter_curated:
        return _stratified_round_robin_select(dataset, clamped)
    by_id = {scenario.eval_id: scenario for scenario in dataset}
    pool = [by_id[eval_id] for eval_id in LIVE_EVAL_CASE_IDS if eval_id in by_id]
    return _stratified_round_robin_select(pool, clamped)


select_live_eval_scenarios = resolve_live_eval_scenarios


async def run_live_eval_suite(
    settings: AppSettings,
    *,
    max_cases: int = LIVE_EVAL_MAX_CASES_LIMIT,
    max_cost_usd: Decimal = Decimal("0.50"),
    llm_client_factories: Mapping[str, Callable[[AppSettings], LLMClient | None]] | None = None,
    catalog_provider_override: CatalogProvider | None = None,
    scenarios: Sequence[GoldenEvalScenario] | None = None,
) -> LiveEvalReport:
    """Run sequential primary & fallback live passes with real Serper and strict spend caps."""
    effective_max_cases = max(1, min(LIVE_EVAL_MAX_CASES_LIMIT, int(max_cases)))
    selected = resolve_live_eval_scenarios(
        scenarios,
        max_cases=effective_max_cases,
        curated_only=scenarios is None,
    )
    if not selected:
        raise ValueError("No live evaluation scenarios selected")

    owns_catalog = catalog_provider_override is None
    if catalog_provider_override is not None:
        catalog_provider = catalog_provider_override
    else:
        serper_settings = settings.model_copy(update={"catalog_mode": "serper"})
        catalog_provider = create_catalog_provider(serper_settings)

    pass_specs = resolve_live_eval_pass_specs(settings)
    primary_provider = pass_specs[0][0]

    passes: list[ProviderEvalPassResult] = []
    skipped_passes: list[str] = []
    total_cost = Decimal("0")
    aborted = False

    try:
        for provider_name, model_spec, key_present, is_fallback_pass in pass_specs:
            custom_factory: Callable[[AppSettings], LLMClient | None] | None = None
            if llm_client_factories is not None and model_spec:
                custom_factory = (
                    llm_client_factories.get(model_spec)
                    or llm_client_factories.get("fallback" if is_fallback_pass else "primary")
                    or llm_client_factories.get(provider_name)
                )
            if not model_spec or (custom_factory is None and not key_present):
                skipped_passes.append(provider_name)
                continue

            if total_cost >= max_cost_usd:
                aborted = True
                skipped_passes.append(provider_name)
                break

            pass_timeout = (
                settings.llm_fallback_timeout_seconds
                if is_fallback_pass
                else settings.llm_timeout_seconds
            )
            pass_settings = settings.model_copy(
                update={
                    "llm_mode": "live",
                    "llm_primary_model": model_spec,
                    "llm_fallback_model": None,
                    "llm_timeout_seconds": pass_timeout,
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
                    expected_provider=provider_name,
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
                    is_fallback=is_fallback_pass,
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
        selected_cases=len(selected),
        max_cost_usd=max_cost_usd,
        total_cost_usd=total_cost,
        aborted_by_cost_cap=aborted,
        passes=tuple(passes),
        skipped_passes=tuple(skipped_passes),
        primary_provider=primary_provider,
    )


def validate_live_eval_report(
    report: LiveEvalReport,
    *,
    max_cost_usd: Decimal | None = None,
    allow_missing_fallback: bool = False,
    max_unit_cost_usd: Decimal = LIVE_EVAL_MAX_UNIT_COST_USD,
    min_pass_rate: float = LIVE_EVAL_MIN_PASS_RATE,
    min_llm_success_ratio: float = LIVE_EVAL_MIN_LLM_SUCCESS_RATIO,
    max_rule_fallback_rate: float = LIVE_EVAL_MAX_RULE_FALLBACK_RATE,
    expected_primary_provider: str | None = None,
) -> list[str]:
    """Return all live-eval gate violations (empty list means gate passed)."""
    errors: list[str] = []
    if report.selected_cases <= 0:
        errors.append("selected_cases must be > 0 (empty scenario list cannot pass)")
    if len(report.passes) < 1:
        errors.append("at least 1 provider pass must execute")
    resolved_primary = expected_primary_provider or report.primary_provider
    if not allow_missing_fallback:
        if report.skipped_passes:
            errors.append(
                f"skipped_passes={report.skipped_passes!r} disallowed "
                "(set LIVE_EVAL_ALLOW_MISSING_FALLBACK=1 to opt out explicitly)"
            )
        if len(report.passes) < 2:
            errors.append(
                f"expected primary + fallback passes (>=2), executed {len(report.passes)}"
            )
    elif resolved_primary is not None:
        primary_executed = any(
            p.provider == resolved_primary and not p.is_fallback for p in report.passes
        )
        if not primary_executed:
            errors.append(
                f"primary {resolved_primary} pass was skipped even with allow_missing_fallback=True"
            )
    elif "gemini" in report.skipped_passes:
        errors.append("primary gemini pass was skipped even with allow_missing_fallback=True")

    if report.aborted_by_cost_cap:
        errors.append("report was aborted by cumulative cost cap")
    effective_cap = max_cost_usd if max_cost_usd is not None else report.max_cost_usd
    if report.total_cost_usd > effective_cap:
        errors.append(
            f"total_cost_usd=${report.total_cost_usd:.6f} exceeded cap ${effective_cap:.2f}"
        )

    for provider_pass in report.passes:
        summary = provider_pass.summary
        prefix = f"{provider_pass.provider} ({provider_pass.model})"
        failed_details = [
            f"{res.eval_id}: {', '.join(res.failures)}" for res in summary.results if not res.passed
        ]
        if provider_pass.aborted_by_cost_cap or summary.aborted_by_cost_cap:
            errors.append(f"{prefix}: aborted by cost cap")
        if summary.total_cases <= 0 or summary.total_cases != report.selected_cases:
            errors.append(
                f"{prefix}: total_cases={summary.total_cases} != "
                f"selected_cases={report.selected_cases}"
            )
        if summary.pass_rate < min_pass_rate:
            errors.append(
                f"{prefix}: pass_rate={summary.pass_rate:.2%} < {min_pass_rate:.0%}: "
                f"{failed_details}"
            )
        if summary.hallucination_rate != 0.0:
            errors.append(f"{prefix}: hallucination_rate={summary.hallucination_rate:.2%} != 0.0%")
        if summary.anti_accessory_compliance_rate != 1.0:
            errors.append(
                f"{prefix}: anti_accessory_compliance_rate="
                f"{summary.anti_accessory_compliance_rate:.2%} != 100%"
            )
        if summary.safety_compliance_rate != 1.0:
            errors.append(
                f"{prefix}: safety_compliance_rate={summary.safety_compliance_rate:.2%} != 100%"
            )
        if summary.max_llm_calls_per_turn > 2:
            errors.append(f"{prefix}: max_llm_calls_per_turn={summary.max_llm_calls_per_turn} > 2")
        if summary.avg_uncached_unit_cost_usd > max_unit_cost_usd:
            errors.append(
                f"{prefix}: avg_uncached_unit_cost_usd=${summary.avg_uncached_unit_cost_usd:.6f} "
                f"> ${max_unit_cost_usd:.4f}"
            )
        if summary.llm_required_turns <= 0:
            errors.append(f"{prefix}: llm_required_turns=0 (no live LLM turns evaluated)")
        if summary.llm_success_ratio < min_llm_success_ratio:
            errors.append(
                f"{prefix}: llm_success_ratio={summary.llm_success_ratio:.2%} < "
                f"{min_llm_success_ratio:.0%}"
            )
        if summary.rule_fallback_rate > max_rule_fallback_rate:
            errors.append(
                f"{prefix}: rule_fallback_rate={summary.rule_fallback_rate:.2%} > "
                f"{max_rule_fallback_rate:.0%}"
            )
        if summary.total_tokens <= 0:
            errors.append(f"{prefix}: total_tokens={summary.total_tokens} <= 0")
        if summary.observed_providers != (provider_pass.provider,):
            errors.append(
                f"{prefix}: observed_providers={summary.observed_providers!r} != "
                f"({provider_pass.provider!r},)"
            )

    return errors


def assert_live_eval_report_passes(
    report: LiveEvalReport,
    *,
    max_cost_usd: Decimal | None = None,
    allow_missing_fallback: bool = False,
    max_unit_cost_usd: Decimal = LIVE_EVAL_MAX_UNIT_COST_USD,
) -> None:
    """Assert that a LiveEvalReport satisfies every non-masking quality, safety, and cost gate."""
    errors = validate_live_eval_report(
        report,
        max_cost_usd=max_cost_usd,
        allow_missing_fallback=allow_missing_fallback,
        max_unit_cost_usd=max_unit_cost_usd,
    )
    if errors:
        raise AssertionError("Live eval gate failed:\n- " + "\n- ".join(errors))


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
        f"- **Max Cases**: `{report.max_cases}` (Selected: `{report.selected_cases}`)",
        (
            f"- **Total Estimated Cost (USD)**: `${report.total_cost_usd:.6f}` / "
            f"`${report.max_cost_usd:.2f}`"
        ),
        f"- **Cost Cap Aborted**: `{report.aborted_by_cost_cap}`",
        "",
        (
            "| Provider | Model | Cases | Pass Rate | LLM Success | Rule Fallback | "
            "Tokens | Hallucination | Anti-Accessory | Safety | Avg Unit Cost | Cost (USD) |"
        ),
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for p in report.passes:
        lines.append(
            f"| {p.provider} | `{p.model}` | {p.summary.passed_cases}/{p.summary.total_cases} | "
            f"{p.summary.pass_rate:.1%} | {p.summary.llm_success_ratio:.1%} | "
            f"{p.summary.rule_fallback_rate:.1%} | {p.summary.total_tokens} | "
            f"{p.summary.hallucination_rate:.1%} | "
            f"{p.summary.anti_accessory_compliance_rate:.1%} | "
            f"{p.summary.safety_compliance_rate:.1%} | "
            f"${p.summary.avg_uncached_unit_cost_usd:.6f} | ${p.total_cost_usd:.6f} |"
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
