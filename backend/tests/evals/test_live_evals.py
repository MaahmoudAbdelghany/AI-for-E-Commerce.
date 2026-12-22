"""Opt-in weekly live-model + live-Serper evaluation gate (`-m live`, deselected by default)."""

from __future__ import annotations

import os
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pytest

from commerce_ai.adapters.llm.factory import _api_key_for_provider, _parse_model_spec
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.errors import LLMProviderError
from tests.evals.eval_runner import (
    LIVE_EVAL_CASE_IDS,
    LIVE_EVAL_MAX_CASES_LIMIT,
    LIVE_EVAL_MAX_UNIT_COST_USD,
    assert_live_eval_report_passes,
    provider_api_key_env_var,
    run_live_eval_suite,
    write_live_eval_report,
)

LIVE_EVAL_FULL_SET_FLOOR = len(LIVE_EVAL_CASE_IDS)
LIVE_EVAL_SUBSET_MIN_CASES = 4
LIVE_EVAL_DEFAULT_MAX_COST_USD = Decimal("0.50")
LIVE_EVAL_MAX_COST_CEILING_USD = Decimal("2.00")


def _has_secret(value: object) -> bool:
    if value is None:
        return False
    get_secret = getattr(value, "get_secret_value", None)
    if callable(get_secret):
        return bool(str(get_secret()).strip())
    return bool(str(value).strip())


def resolve_live_eval_max_cases(
    raw_value: str | None,
    *,
    allow_subset: bool = False,
) -> int:
    """Resolve and validate LIVE_EVAL_MAX_CASES with full-set/subset floor enforcement (#19)."""
    if raw_value is None or not raw_value.strip():
        return LIVE_EVAL_FULL_SET_FLOOR
    text = raw_value.strip()
    try:
        parsed = int(text)
    except ValueError as exc:
        raise ValueError(
            f"LIVE_EVAL_MAX_CASES must be a positive integer, got {raw_value!r}."
        ) from exc

    if parsed <= 0:
        raise ValueError(f"LIVE_EVAL_MAX_CASES must be a positive integer (> 0), got {parsed}.")

    if not allow_subset and parsed < LIVE_EVAL_FULL_SET_FLOOR:
        raise ValueError(
            f"LIVE_EVAL_MAX_CASES={parsed} is below the full curated gate floor "
            f"({LIVE_EVAL_FULL_SET_FLOOR}); set LIVE_EVAL_ALLOW_SUBSET=1 to opt into "
            f"a subset (>= {LIVE_EVAL_SUBSET_MIN_CASES} cases)."
        )

    if allow_subset and parsed < LIVE_EVAL_SUBSET_MIN_CASES:
        raise ValueError(
            f"LIVE_EVAL_MAX_CASES={parsed} is below the minimum subset floor "
            f"(>= {LIVE_EVAL_SUBSET_MIN_CASES}) even with LIVE_EVAL_ALLOW_SUBSET=1."
        )

    return min(LIVE_EVAL_MAX_CASES_LIMIT, parsed)


def resolve_live_eval_max_cost_usd(raw_value: str | None) -> Decimal:
    """Resolve LIVE_EVAL_MAX_COST_USD and enforce hard ceiling <= $2.00 (F-39)."""
    if raw_value is None or not raw_value.strip():
        return LIVE_EVAL_DEFAULT_MAX_COST_USD
    text = raw_value.strip()
    try:
        parsed = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(
            f"LIVE_EVAL_MAX_COST_USD must be a finite positive decimal, got {raw_value!r}."
        ) from exc

    if not parsed.is_finite() or parsed <= Decimal("0"):
        raise ValueError(
            f"LIVE_EVAL_MAX_COST_USD must be a finite positive decimal (> 0), got {raw_value!r}."
        )

    return min(LIVE_EVAL_MAX_COST_CEILING_USD, parsed)


@pytest.mark.live
async def test_live_golden_eval_subset() -> None:
    """Execute sequential primary & fallback passes against live Serper when explicitly opted in."""
    if os.getenv("LIVE_EVAL_OPT_IN") != "1":
        pytest.skip("Live evals skipped: set LIVE_EVAL_OPT_IN=1 to enable paid live API calls.")

    allow_missing_fallback = os.getenv("LIVE_EVAL_ALLOW_MISSING_FALLBACK") == "1"
    allow_subset = os.getenv("LIVE_EVAL_ALLOW_SUBSET") == "1"
    settings = AppSettings()
    if not _has_secret(settings.serper_api_key):
        pytest.fail("Live eval gate failed: SERPER_API_KEY is required when LIVE_EVAL_OPT_IN=1.")

    try:
        primary_provider, _ = _parse_model_spec(settings.llm_primary_model)
    except LLMProviderError as exc:
        pytest.fail(f"Live eval gate failed: invalid llm_primary_model: {exc}")

    primary_env = provider_api_key_env_var(primary_provider)
    if _api_key_for_provider(settings, primary_provider) is None:
        pytest.fail(
            f"Live eval gate failed: {primary_env} is required for primary model "
            f"{settings.llm_primary_model!r} when LIVE_EVAL_OPT_IN=1."
        )

    if not allow_missing_fallback:
        if not settings.llm_fallback_model:
            pytest.fail(
                "Live eval gate failed: configured llm_fallback_model is required for fallback "
                "pass (set LIVE_EVAL_ALLOW_MISSING_FALLBACK=1 to opt out explicitly)."
            )
        try:
            fallback_provider, _ = _parse_model_spec(settings.llm_fallback_model)
        except LLMProviderError as exc:
            pytest.fail(f"Live eval gate failed: invalid llm_fallback_model: {exc}")
        fallback_env = provider_api_key_env_var(fallback_provider)
        if _api_key_for_provider(settings, fallback_provider) is None:
            pytest.fail(
                f"Live eval gate failed: {fallback_env} is required for fallback model "
                f"{settings.llm_fallback_model!r} (set LIVE_EVAL_ALLOW_MISSING_FALLBACK=1 "
                "to opt out explicitly)."
            )

    try:
        max_cases = resolve_live_eval_max_cases(
            os.getenv("LIVE_EVAL_MAX_CASES"),
            allow_subset=allow_subset,
        )
        max_cost_usd = resolve_live_eval_max_cost_usd(os.getenv("LIVE_EVAL_MAX_COST_USD"))
    except ValueError as exc:
        pytest.fail(f"Live eval gate failed: {exc}")

    report_dir = Path(os.getenv("LIVE_EVAL_REPORT_DIR", "artifacts/live-evals"))

    report = await run_live_eval_suite(
        settings,
        max_cases=max_cases,
        max_cost_usd=max_cost_usd,
    )
    write_live_eval_report(report, report_dir, settings=settings)

    assert_live_eval_report_passes(
        report,
        max_cost_usd=max_cost_usd,
        allow_missing_fallback=allow_missing_fallback,
        max_unit_cost_usd=LIVE_EVAL_MAX_UNIT_COST_USD,
    )
