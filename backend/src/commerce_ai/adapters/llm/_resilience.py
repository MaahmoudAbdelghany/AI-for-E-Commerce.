"""Shared deadline-budget and circuit-breaker execution guard for LLM HTTP adapters."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import structlog

from commerce_ai.domain.errors import LLMProviderError
from commerce_ai.domain.models import LLMResponse
from commerce_ai.domain.resilience import CircuitBreaker, resolve_stage_timeout

logger = structlog.get_logger(__name__)


async def execute_bounded_llm_call(
    *,
    provider: str,
    default_timeout_seconds: float,
    circuit_breaker: CircuitBreaker | None,
    call_fn: Callable[[float], Awaitable[LLMResponse]],
    operation: str = "complete",
) -> LLMResponse:
    """Execute one non-retried LLM call guarded by DeadlineBudget and CircuitBreaker."""
    viable, effective_timeout = resolve_stage_timeout(default_timeout_seconds)
    if not viable:
        raise LLMProviderError(
            provider=provider,
            retriable=True,
            reason=f"{provider} skipped: request deadline budget exhausted",
        )

    if circuit_breaker is not None and not circuit_breaker.allow_request():
        raise LLMProviderError(
            provider=provider,
            retriable=True,
            reason=f"{provider} circuit breaker is open",
        )

    outcome_recorded = False
    try:
        try:
            response = await asyncio.wait_for(
                call_fn(effective_timeout),
                timeout=effective_timeout,
            )
        except TimeoutError as exc:
            logger.warning(
                "llm_call_timeout",
                adapter=provider,
                operation=operation,
                timeout_seconds=round(effective_timeout, 3),
            )
            raise LLMProviderError(
                provider=provider,
                retriable=True,
                reason=f"{provider} request timed out after {effective_timeout:.2f}s",
            ) from exc
    except LLMProviderError:
        if circuit_breaker is not None:
            circuit_breaker.record_failure()
            outcome_recorded = True
        raise
    else:
        if circuit_breaker is not None:
            circuit_breaker.record_success()
            outcome_recorded = True
        return response
    finally:
        if not outcome_recorded and circuit_breaker is not None:
            circuit_breaker.release_probe()
