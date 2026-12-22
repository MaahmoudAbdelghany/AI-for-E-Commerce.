"""Offline unit tests for DeadlineBudget, CircuitBreaker, and CircuitBreakerRegistry."""

from __future__ import annotations

import asyncio
import io
import json
import logging

import pytest

from commerce_ai.adapters.llm._resilience import (
    NonCircuitBreakingLLMError,
    execute_bounded_llm_call,
)
from commerce_ai.adapters.observability.logging import configure_logging
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.errors import LLMProviderError
from commerce_ai.domain.models import LLMResponse
from commerce_ai.domain.resilience import (
    BreakerLease,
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


async def test_execute_bounded_llm_call_logs_structured_timeout_warning() -> None:
    """F-08 — _resilience.py emits structured warning on TimeoutError before raising."""
    stream = io.StringIO()
    configure_logging(
        AppSettings(_env_file=None, log_json=True, log_level="WARNING"), stream=stream
    )
    try:

        async def _slow_call(_timeout: float) -> LLMResponse:
            await asyncio.sleep(0.5)
            return LLMResponse(content="late", provider="gemini", model="gemini-2.5-flash")

        with pytest.raises(LLMProviderError) as exc_info:
            await execute_bounded_llm_call(
                provider="gemini",
                default_timeout_seconds=0.05,
                circuit_breaker=None,
                call_fn=_slow_call,
                operation="intent_extraction",
            )
        assert exc_info.value.provider == "gemini"
        assert exc_info.value.retriable is True
    finally:
        logging.getLogger().handlers = [
            h
            for h in logging.getLogger().handlers
            if getattr(h, "_commerce_ai_managed", False) is not True
        ]

    lines = [line for line in stream.getvalue().splitlines() if line.strip()]
    assert len(lines) == 1
    parsed = json.loads(lines[0])
    assert parsed["event"] == "llm_call_timeout"
    assert parsed["level"] == "warning"
    assert parsed["adapter"] == "gemini"
    assert parsed["operation"] == "intent_extraction"
    assert parsed["timeout_seconds"] == pytest.approx(0.05, abs=0.01)


def test_f52_circuit_breaker_generation_leases_stale_outcomes_and_probe_ownership() -> None:
    """F-52 — Stale success/failure/release_probe cannot corrupt open or half_open state."""
    clock = _ManualClock(start=100.0)
    cb = CircuitBreaker(
        "gemini",
        consecutive_failures=2,
        open_seconds=30.0,
        min_samples=5,
        clock=clock,
    )

    # Acquire two concurrent pre-open leases in generation 0.
    stale_lease_ok = cb.acquire_lease()
    stale_lease_fail = cb.acquire_lease()
    assert isinstance(stale_lease_ok, BreakerLease)
    assert stale_lease_ok.allowed is True
    assert stale_lease_ok.generation == 0
    assert stale_lease_ok.is_probe is False

    # Two other calls fail and open the breaker at t=100.0 (generation becomes 1).
    l1 = cb.acquire_lease()
    l2 = cb.acquire_lease()
    cb.record_failure(l1)
    cb.record_failure(l2)
    assert cb.snapshot() == "open"
    assert cb.generation == 1

    # 1. Stale pre-open record_success (with lease AND legacy without lease) CANNOT close open!
    cb.record_success(stale_lease_ok)
    assert cb.snapshot() == "open"
    cb.record_success()
    assert cb.snapshot() == "open"

    # 2. Late record_failure while already open does NOT reset/extend opened_at.
    clock.advance(20.0)  # t=120.0
    cb.record_failure(stale_lease_fail)
    cb.record_failure()
    assert cb.snapshot() == "open"

    # Advancing only +10s more (total 30s from original t=100.0, NOT from t=120.0!) opens half_open.
    clock.advance(10.0)  # t=130.0
    probe_lease_1 = cb.acquire_lease()
    assert probe_lease_1.allowed is True
    assert probe_lease_1.is_probe is True
    assert probe_lease_1.probe_token is not None
    assert cb.snapshot() == "half_open"
    assert cb.generation == 2

    # 3. Stale release_probe from non-probe pre-open caller CANNOT free active half-open probe!
    assert cb.release_probe(stale_lease_ok) is False
    assert cb.acquire_lease().allowed is False  # Probe 1 still exclusively owns half-open slot!

    # Stale pre-open record_success/record_failure also ignored during half_open!
    cb.record_success(stale_lease_ok)
    assert cb.snapshot() == "half_open"
    cb.record_failure(stale_lease_fail)
    assert cb.snapshot() == "half_open"

    # 4. Owning caller CAN release probe; subsequent caller gets a new probe token.
    assert cb.release_probe(probe_lease_1) is True
    probe_lease_2 = cb.acquire_lease()
    assert probe_lease_2.allowed is True
    assert probe_lease_2.is_probe is True
    assert probe_lease_2.probe_token != probe_lease_1.probe_token

    # Duplicate release/outcome using old probe_lease_1 cannot disrupt probe_lease_2!
    assert cb.release_probe(probe_lease_1) is False
    cb.record_failure(probe_lease_1)
    assert cb.snapshot() == "half_open"
    assert cb.acquire_lease().allowed is False

    # Probe 2 succeeds -> closes breaker cleanly (generation increments to 3).
    cb.record_success(probe_lease_2)
    assert cb.snapshot() == "closed"
    assert cb.generation == 3


def test_f52_circuit_breaker_emits_structured_transition_logs() -> None:
    """F-52 / F-78 — All 4 state transitions emit structured circuit_breaker_transition logs."""
    clock = _ManualClock(start=10.0)
    stream = io.StringIO()
    configure_logging(AppSettings(_env_file=None, log_json=True, log_level="INFO"), stream=stream)
    try:
        cb = CircuitBreaker(
            "groq",
            consecutive_failures=1,
            open_seconds=30.0,
            clock=clock,
        )
        # closed -> open
        lease_1 = cb.acquire_lease()
        cb.record_failure(lease_1)

        # open -> half_open -> open
        clock.advance(30.0)
        probe_fail = cb.acquire_lease()
        cb.record_failure(probe_fail)

        # open -> half_open -> closed
        clock.advance(30.0)
        probe_ok = cb.acquire_lease()
        cb.record_success(probe_ok)
    finally:
        logging.getLogger().handlers = [
            h
            for h in logging.getLogger().handlers
            if getattr(h, "_commerce_ai_managed", False) is not True
        ]

    events = [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]
    transitions = [e for e in events if e.get("event") == "circuit_breaker_transition"]
    assert [(e["from_state"], e["to_state"], e["level"]) for e in transitions] == [
        ("closed", "open", "warning"),
        ("open", "half_open", "info"),
        ("half_open", "open", "warning"),
        ("open", "half_open", "info"),
        ("half_open", "closed", "info"),
    ]
    assert all(e["provider"] == "groq" for e in transitions)
    assert [e["generation"] for e in transitions] == [1, 2, 3, 4, 5]


async def test_f52_non_circuit_breaking_error_does_not_trip_and_releases_probe() -> None:
    """F-52 — NonCircuitBreakingLLMError keeps breaker closed and releases half-open probes."""
    clock = _ManualClock(start=50.0)
    cb = CircuitBreaker("gemini", consecutive_failures=1, open_seconds=30.0, clock=clock)

    async def _raise_400(_timeout: float) -> LLMResponse:
        raise NonCircuitBreakingLLMError(provider="gemini", retriable=False, reason="HTTP 400")

    for _ in range(3):
        with pytest.raises(LLMProviderError, match="HTTP 400"):
            await execute_bounded_llm_call(
                provider="gemini",
                default_timeout_seconds=1.0,
                circuit_breaker=cb,
                call_fn=_raise_400,
            )
    assert cb.snapshot() == "closed"

    # Trip via real 503 failure, advance to half_open, hit NonCircuitBreakingLLMError:
    # probe must be released (not deadlocked and not falsely re-opened).
    cb.record_failure(cb.acquire_lease())
    assert cb.snapshot() == "open"
    clock.advance(30.0)

    with pytest.raises(LLMProviderError, match="HTTP 400"):
        await execute_bounded_llm_call(
            provider="gemini",
            default_timeout_seconds=1.0,
            circuit_breaker=cb,
            call_fn=_raise_400,
        )
    assert cb.snapshot() == "half_open"

    # Next healthy call claims the released half-open probe and closes the breaker.
    async def _ok_call(_timeout: float) -> LLMResponse:
        return LLMResponse(content='{"ok": true}', provider="gemini", model="gemini-2.5-flash")

    res = await execute_bounded_llm_call(
        provider="gemini",
        default_timeout_seconds=1.0,
        circuit_breaker=cb,
        call_fn=_ok_call,
        json_mode=True,
    )
    assert res.content == '{"ok": true}'
    assert cb.snapshot() == "closed"
