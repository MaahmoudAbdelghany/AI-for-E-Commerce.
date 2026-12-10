"""Offline unit tests for DeadlineBudget, CircuitBreaker, and CircuitBreakerRegistry."""

from __future__ import annotations

import asyncio

import pytest

from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.resilience import (
    CircuitBreaker,
    CircuitBreakerRegistry,
    DeadlineBudget,
    bind_deadline_budget,
    get_current_deadline_budget,
    reset_deadline_budget,
)


class _ManualClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_deadline_budget_stage_timeout_and_contextvar_propagation() -> None:
    """T1.6 — DeadlineBudget returns min(stage_cap, remaining) and None below min_viable."""
    clock = _ManualClock(start=1000.0)
    budget = DeadlineBudget(3.0, clock=clock)
    assert budget.total_seconds == 3.0
    assert budget.remaining() == pytest.approx(3.0)
    assert budget.stage_timeout(1.2) == pytest.approx(1.2)

    clock.advance(2.1)
    assert budget.remaining() == pytest.approx(0.9)
    assert budget.stage_timeout(1.2) == pytest.approx(0.9)
    assert budget.stage_timeout(0.8) == pytest.approx(0.8)

    clock.advance(0.86)
    assert budget.remaining() == pytest.approx(0.04)
    assert budget.stage_timeout(1.0, min_viable_seconds=0.05) is None
    assert budget.stage_timeout(1.0, min_viable_seconds=0.02) == pytest.approx(0.04)

    clock.advance(0.1)
    assert budget.remaining() == 0.0
    assert budget.stage_timeout(1.0) is None

    assert get_current_deadline_budget() is None
    token = bind_deadline_budget(budget)
    try:
        assert get_current_deadline_budget() is budget
    finally:
        reset_deadline_budget(token)
    assert get_current_deadline_budget() is None

    with pytest.raises(ValueError):
        DeadlineBudget(0.0)
    with pytest.raises(ValueError):
        DeadlineBudget(float("nan"))


def test_circuit_breaker_consecutive_failures_cooldown_and_half_open_probe() -> None:
    """T1.8 — Opens on 5 consecutive failures, cools down 30s, half-open single probe."""
    clock = _ManualClock(start=500.0)
    breaker = CircuitBreaker(
        "gemini",
        consecutive_failures=5,
        error_rate_threshold=0.5,
        window_seconds=30.0,
        open_seconds=30.0,
        min_samples=5,
        clock=clock,
    )
    assert breaker.snapshot() == "closed"

    for idx in range(4):
        assert breaker.allow_request() is True
        breaker.record_failure()
        assert breaker.snapshot() == "closed", f"Should stay closed on failure {idx + 1}"

    assert breaker.allow_request() is True
    breaker.record_failure()
    assert breaker.snapshot() == "open"
    assert breaker.allow_request() is False

    # Still open before 30s cooldown completes
    clock.advance(29.9)
    assert breaker.allow_request() is False
    assert breaker.snapshot() == "open"

    # At 30s -> transitions to half_open and allows strictly 1 probe
    clock.advance(0.1)
    assert breaker.allow_request() is True
    assert breaker.snapshot() == "half_open"
    assert breaker.allow_request() is False

    # Probe failure re-opens for another 30s
    breaker.record_failure()
    assert breaker.snapshot() == "open"
    assert breaker.allow_request() is False

    clock.advance(30.0)
    assert breaker.allow_request() is True
    assert breaker.snapshot() == "half_open"
    assert breaker.allow_request() is False

    # Probe success closes breaker cleanly
    breaker.record_success()
    assert breaker.snapshot() == "closed"
    assert breaker.allow_request() is True


def test_circuit_breaker_error_rate_window_and_min_samples() -> None:
    """T1.8 — Opens on >= 50% failure rate in 30s window only once >= min_samples."""
    clock = _ManualClock(start=10.0)
    breaker = CircuitBreaker(
        "serper",
        consecutive_failures=5,
        error_rate_threshold=0.5,
        window_seconds=30.0,
        open_seconds=30.0,
        min_samples=5,
        clock=clock,
    )

    # 1/1 or 2/3 errors must not trip before min_samples=5
    assert breaker.allow_request() is True
    breaker.record_failure()
    assert breaker.snapshot() == "closed"

    assert breaker.allow_request() is True
    breaker.record_success()
    assert breaker.allow_request() is True
    breaker.record_failure()
    assert breaker.snapshot() == "closed"

    # Add 1 success + 1 failure -> 3/5 = 60% failure rate >= 50% -> trips open
    assert breaker.allow_request() is True
    breaker.record_success()
    assert breaker.snapshot() == "closed"

    assert breaker.allow_request() is True
    breaker.record_failure()
    assert breaker.snapshot() == "open"

    # Window pruning: recover, record old failures, advance > 30s, new failure stays closed
    clock.advance(30.0)
    assert breaker.allow_request() is True
    breaker.record_success()
    assert breaker.snapshot() == "closed"

    for ok in (False, False, True, True):
        assert breaker.allow_request() is True
        if ok:
            breaker.record_success()
        else:
            breaker.record_failure()
        clock.advance(2.0)

    # Advance past 30s window so prior 4 samples expire
    clock.advance(31.0)
    assert breaker.allow_request() is True
    breaker.record_failure()
    assert breaker.snapshot() == "closed"


async def test_circuit_breaker_half_open_concurrent_probe_race() -> None:
    """T3.5 — Concurrent gather after 30s cooldown allows strictly 1 half-open probe."""
    clock = _ManualClock(start=200.0)
    breaker = CircuitBreaker(
        "groq",
        consecutive_failures=2,
        open_seconds=30.0,
        min_samples=5,
        clock=clock,
    )
    for _ in range(2):
        assert breaker.allow_request() is True
        breaker.record_failure()
    assert breaker.snapshot() == "open"

    clock.advance(30.0)

    probe_started = asyncio.Event()
    release_probe = asyncio.Event()
    executed_probes = 0
    rejected_peers = 0

    async def _worker(idx: int) -> str:
        nonlocal executed_probes, rejected_peers
        if not breaker.allow_request():
            rejected_peers += 1
            return f"fast-fail-{idx}"
        executed_probes += 1
        probe_started.set()
        await release_probe.wait()
        breaker.record_success()
        return f"probe-ok-{idx}"

    first_task = asyncio.create_task(_worker(0))
    await probe_started.wait()
    peer_tasks = [asyncio.create_task(_worker(i)) for i in range(1, 6)]
    peer_results = await asyncio.gather(*peer_tasks)
    release_probe.set()
    first_result = await first_task

    assert executed_probes == 1
    assert rejected_peers == 5
    assert first_result == "probe-ok-0"
    assert all(res.startswith("fast-fail-") for res in peer_results)
    assert breaker.snapshot() == "closed"


def test_circuit_breaker_release_probe_and_registry() -> None:
    """release_probe() unblocks half-open probe on cancel; Registry initializes per container."""
    clock = _ManualClock(start=0.0)
    settings = AppSettings(_env_file=None)
    reg_a = CircuitBreakerRegistry.from_settings(settings, clock=clock)
    reg_b = CircuitBreakerRegistry.from_settings(settings, clock=clock)

    assert set(reg_a.snapshot()) == {"gemini", "groq", "serper"}
    assert reg_a.get("gemini") is reg_a.get("GEMINI")
    assert reg_a.get("gemini") is not reg_b.get("gemini")

    cb = CircuitBreaker("serper", consecutive_failures=1, open_seconds=30.0, clock=clock)
    assert cb.allow_request() is True
    cb.record_failure()
    assert cb.snapshot() == "open"

    clock.advance(30.0)
    assert cb.allow_request() is True
    assert cb.snapshot() == "half_open"
    assert cb.allow_request() is False
    cb.release_probe()
    assert cb.allow_request() is True
    cb.record_success()
    assert cb.snapshot() == "closed"
