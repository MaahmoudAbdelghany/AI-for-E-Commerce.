"""Opt-in weekly live-model + live-Serper evaluation gate (`-m live`, deselected by default)."""

from __future__ import annotations

import os
from decimal import Decimal
from pathlib import Path

import pytest

from commerce_ai.config.settings import AppSettings
from tests.evals.eval_runner import (
    LIVE_EVAL_MAX_CASES_LIMIT,
    LIVE_EVAL_MAX_UNIT_COST_USD,
    assert_live_eval_report_passes,
    run_live_eval_suite,
    write_live_eval_report,
)


def _has_secret(value: object) -> bool:
    if value is None:
        return False
    get_secret = getattr(value, "get_secret_value", None)
    if callable(get_secret):
        return bool(str(get_secret()).strip())
    return bool(str(value).strip())


@pytest.mark.live
async def test_live_golden_eval_subset() -> None:
    """Execute sequential Gemini & Groq live passes against live Serper when explicitly opted in."""
    if os.getenv("LIVE_EVAL_OPT_IN") != "1":
        pytest.skip("Live evals skipped: set LIVE_EVAL_OPT_IN=1 to enable paid live API calls.")

    allow_missing_fallback = os.getenv("LIVE_EVAL_ALLOW_MISSING_FALLBACK") == "1"
    settings = AppSettings()
    if not _has_secret(settings.serper_api_key):
        pytest.fail("Live eval gate failed: SERPER_API_KEY is required when LIVE_EVAL_OPT_IN=1.")

    if not _has_secret(settings.gemini_api_key):
        pytest.fail("Live eval gate failed: GEMINI_API_KEY is required when LIVE_EVAL_OPT_IN=1.")

    if not allow_missing_fallback and (
        not settings.llm_fallback_model or not _has_secret(settings.groq_api_key)
    ):
        pytest.fail(
            "Live eval gate failed: configured llm_fallback_model and GROQ_API_KEY are required "
            "for fallback pass (set LIVE_EVAL_ALLOW_MISSING_FALLBACK=1 to opt out explicitly)."
        )

    max_cases = max(
        1,
        min(LIVE_EVAL_MAX_CASES_LIMIT, int(os.getenv("LIVE_EVAL_MAX_CASES", "18"))),
    )
    max_cost_usd = Decimal(os.getenv("LIVE_EVAL_MAX_COST_USD", "0.50"))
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
