"""Deterministic Decimal USD cost accounting for LLM calls and live Serper searches."""

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from commerce_ai.domain.models import CatalogSourceMode, CostBreakdown, LLMCallUsage

_ONE_MILLION = Decimal("1000000")
# Serper.dev Starter tier published rate ($50 / 50k credits = $0.0010/credit; F-57).
DEFAULT_SERPER_COST_PER_CALL_USD = Decimal("0.0010")

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ModelRate:
    """USD per 1M input, optional cached input, and output tokens for a routed LLM model."""

    input_usd_per_1m: Decimal
    output_usd_per_1m: Decimal
    cached_input_usd_per_1m: Decimal | None = None


FALLBACK_MODEL_RATE = ModelRate(
    input_usd_per_1m=Decimal("0.60"),
    output_usd_per_1m=Decimal("2.50"),
    cached_input_usd_per_1m=None,
)

# Published GA provider rate cards (USD per 1M tokens; rate card stays in domain per INV-02).
DEFAULT_MODEL_RATES: dict[str, ModelRate] = {
    # Google Gemini 2.5 Flash GA (spec/system-design.md §2; thinking tokens billed at output rate).
    "gemini/gemini-2.5-flash": ModelRate(
        input_usd_per_1m=Decimal("0.30"),
        output_usd_per_1m=Decimal("2.50"),
        cached_input_usd_per_1m=Decimal("0.075"),
    ),
    # Google Gemini 2.5 Flash-Lite GA (90% cached input discount on $0.10/1M input).
    "gemini/gemini-2.5-flash-lite": ModelRate(
        input_usd_per_1m=Decimal("0.10"),
        output_usd_per_1m=Decimal("0.40"),
        cached_input_usd_per_1m=Decimal("0.010"),
    ),
    # Groq Llama 3.3 70B Versatile published pricing.
    "groq/llama-3.3-70b-versatile": ModelRate(
        input_usd_per_1m=Decimal("0.59"),
        output_usd_per_1m=Decimal("0.79"),
        cached_input_usd_per_1m=None,
    ),
    # Groq OpenAI gpt-oss-20b published pricing (F-96; completion_tokens includes reasoning).
    "groq/openai/gpt-oss-20b": ModelRate(
        input_usd_per_1m=Decimal("0.075"),
        output_usd_per_1m=Decimal("0.30"),
        cached_input_usd_per_1m=None,
    ),
    # OpenAI GPT-4o mini published pricing (50% cached input discount).
    "openai/gpt-4o-mini": ModelRate(
        input_usd_per_1m=Decimal("0.15"),
        output_usd_per_1m=Decimal("0.60"),
        cached_input_usd_per_1m=Decimal("0.075"),
    ),
    "fake": ModelRate(
        input_usd_per_1m=Decimal("0"),
        output_usd_per_1m=Decimal("0"),
        cached_input_usd_per_1m=Decimal("0"),
    ),
    "fake/deterministic": ModelRate(
        input_usd_per_1m=Decimal("0"),
        output_usd_per_1m=Decimal("0"),
        cached_input_usd_per_1m=Decimal("0"),
    ),
}


def resolve_model_rate(
    provider: str,
    model: str,
    *,
    pricing_table: Mapping[str, ModelRate] | None = None,
) -> tuple[ModelRate, bool]:
    """Resolve deterministic USD rate for (provider, model) and flag fallback rates."""
    rates = DEFAULT_MODEL_RATES if pricing_table is None else pricing_table
    norm_provider = provider.strip().lower()
    norm_model = model.strip().lower()

    if pricing_table is None and (
        norm_provider == "fake" or norm_model == "fake" or norm_model.startswith("fake/")
    ):
        return DEFAULT_MODEL_RATES["fake"], False

    if (
        pricing_table is None
        and norm_provider == "openrouter"
        and (norm_model in {"openrouter/free", "free"} or norm_model.endswith(":free"))
    ):
        return DEFAULT_MODEL_RATES["fake"], False

    candidates: list[str] = []
    if norm_provider and norm_model and not norm_model.startswith(f"{norm_provider}/"):
        candidates.append(f"{norm_provider}/{norm_model}")
    if norm_model:
        candidates.append(norm_model)
    if norm_provider == "fake" and "fake" not in candidates:
        candidates.append("fake")

    for candidate in candidates:
        if candidate in rates:
            return rates[candidate], False

    sorted_keys = sorted(rates.keys(), key=len, reverse=True)
    for candidate in candidates:
        for known_key in sorted_keys:
            if candidate.startswith((f"{known_key}-", f"{known_key}:", f"{known_key}.")):
                return rates[known_key], False

    logger.warning(
        "pricing_fallback_used",
        extra={
            "provider": norm_provider,
            "model": norm_model,
            "fallback_input_usd": str(FALLBACK_MODEL_RATE.input_usd_per_1m),
            "fallback_output_usd": str(FALLBACK_MODEL_RATE.output_usd_per_1m),
        },
    )
    return FALLBACK_MODEL_RATE, True


def estimate_llm_call_cost(
    usage: LLMCallUsage,
    *,
    pricing_table: Mapping[str, ModelRate] | None = None,
) -> tuple[Decimal, Decimal, Decimal, bool]:
    """Compute exact (input_cost_usd, output_cost_usd, total_cost_usd, pricing_fallback)."""
    rate, is_fallback = resolve_model_rate(
        usage.provider,
        usage.model,
        pricing_table=pricing_table,
    )
    cached_tokens = min(max(0, usage.cached_input_tokens), usage.input_tokens)
    uncached_tokens = usage.input_tokens - cached_tokens
    cached_rate = (
        rate.cached_input_usd_per_1m
        if rate.cached_input_usd_per_1m is not None
        else rate.input_usd_per_1m
    )
    undiscounted_input_cost = (Decimal(usage.input_tokens) * rate.input_usd_per_1m) / _ONE_MILLION
    raw_input_cost = (
        Decimal(uncached_tokens) * rate.input_usd_per_1m + Decimal(cached_tokens) * cached_rate
    ) / _ONE_MILLION
    input_cost = min(undiscounted_input_cost, max(Decimal("0"), raw_input_cost))
    # usage.output_tokens already includes reasoning/thinking tokens;
    # usage.reasoning_tokens is informational only and must NEVER be added here.
    output_cost = (Decimal(usage.output_tokens) * rate.output_usd_per_1m) / _ONE_MILLION
    return input_cost, output_cost, input_cost + output_cost, is_fallback


calculate_llm_call_cost = estimate_llm_call_cost


def calculate_turn_cost(
    llm_calls: Sequence[LLMCallUsage],
    *,
    catalog_called: bool,
    catalog_source_mode: CatalogSourceMode | None,
    catalog_cache_hit: bool,
    serper_cost_per_call_usd: Decimal = DEFAULT_SERPER_COST_PER_CALL_USD,
    catalog_credits: int | None = None,
    pricing_table: Mapping[str, ModelRate] | None = None,
) -> CostBreakdown:
    """Aggregate exact Decimal USD costs across all turn LLM calls and live Serper lookup."""
    total_input = Decimal("0")
    total_output = Decimal("0")
    per_call_costs: list[Decimal] = []
    any_fallback = False

    for call in llm_calls:
        in_cost, out_cost, call_total, is_fallback = estimate_llm_call_cost(
            call,
            pricing_table=pricing_table,
        )
        total_input += in_cost
        total_output += out_cost
        per_call_costs.append(call_total)
        any_fallback = any_fallback or is_fallback

    llm_total = total_input + total_output
    if catalog_credits is not None:
        effective_credits = max(0, catalog_credits)
        catalog_cost = (
            Decimal(effective_credits) * serper_cost_per_call_usd
            if catalog_source_mode != CatalogSourceMode.SEED and effective_credits > 0
            else Decimal("0")
        )
    else:
        live_serper = (
            catalog_called
            and catalog_source_mode == CatalogSourceMode.LIVE
            and not catalog_cache_hit
        )
        catalog_cost = serper_cost_per_call_usd if live_serper else Decimal("0")

    return CostBreakdown(
        llm_input_cost_usd=total_input,
        llm_output_cost_usd=total_output,
        llm_total_cost_usd=llm_total,
        catalog_search_cost_usd=catalog_cost,
        total_cost_usd=llm_total + catalog_cost,
        pricing_fallback=any_fallback,
        per_call_costs_usd=tuple(per_call_costs),
    )


def calculate_search_cost(
    *,
    source_mode: CatalogSourceMode,
    cache_hit: bool,
    serper_cost_per_call_usd: Decimal = DEFAULT_SERPER_COST_PER_CALL_USD,
    catalog_credits: int | None = None,
) -> CostBreakdown:
    """Compute deterministic USD cost for a zero-LLM direct catalog search request."""
    if catalog_credits is not None:
        effective_credits = max(0, catalog_credits)
        catalog_cost = (
            Decimal(effective_credits) * serper_cost_per_call_usd
            if source_mode != CatalogSourceMode.SEED and effective_credits > 0
            else Decimal("0")
        )
    else:
        catalog_cost = (
            serper_cost_per_call_usd
            if source_mode == CatalogSourceMode.LIVE and not cache_hit
            else Decimal("0")
        )
    return CostBreakdown(
        catalog_search_cost_usd=catalog_cost,
        total_cost_usd=catalog_cost,
    )
