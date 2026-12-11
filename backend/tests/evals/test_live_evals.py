"""Opt-in weekly live-model + live-Serper evaluation gate (`-m live`, deselected by default)."""

from __future__ import annotations

import os
from decimal import Decimal
from pathlib import Path

import pytest

from commerce_ai.config.settings import AppSettings
from tests.evals.eval_runner import (
    LIVE_EVAL_MAX_CASES_LIMIT,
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

    settings = AppSettings()
    if not _has_secret(settings.serper_api_key):
        pytest.skip("Live evals skipped: SERPER_API_KEY is not configured.")

    has_gemini = _has_secret(settings.gemini_api_key)
    has_groq = _has_secret(settings.groq_api_key)
    if not (has_gemini or has_groq):
        pytest.skip("Live evals skipped: neither GEMINI_API_KEY nor GROQ_API_KEY is configured.")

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

    assert len(report.passes) >= 1
    assert not report.aborted_by_cost_cap
    assert report.total_cost_usd <= max_cost_usd

    for provider_pass in report.passes:
        summary = provider_pass.summary
        failed_details = [
            f"{res.eval_id}: {', '.join(res.failures)}" for res in summary.results if not res.passed
        ]
        assert summary.pass_rate >= 0.90, (
            f"{provider_pass.provider} pass_rate={summary.pass_rate:.2%} < 90%: {failed_details}"
        )
        assert summary.hallucination_rate == 0.0
        assert summary.anti_accessory_compliance_rate == 1.0
        assert summary.safety_compliance_rate == 1.0
        assert summary.max_llm_calls_per_turn <= 2
