"""Shared deadline-budget, structured-JSON, and circuit-breaker guard for LLM HTTP adapters."""

from __future__ import annotations

import asyncio
import json
import math
import re
from collections.abc import Awaitable, Callable, Mapping
from decimal import Decimal, InvalidOperation
from typing import Any

import structlog

from commerce_ai.domain.errors import LLMProviderError
from commerce_ai.domain.models import LLMCallUsage, LLMResponse
from commerce_ai.domain.resilience import BreakerLease, CircuitBreaker, resolve_stage_timeout

logger = structlog.get_logger(__name__)

_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL | re.IGNORECASE)

_INTENT_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["action"],
    "properties": {
        "scope": {
            "type": ["string", "null"],
            "enum": ["shopping", "out_of_scope", "store_support"],
        },
        "action": {"type": "string", "enum": ["search", "compare", "clarify", "off_topic"]},
        "query": {"type": ["string", "null"]},
        "country": {"type": ["string", "null"], "enum": ["EG", "SA", "AE"]},
        "store": {"type": ["string", "null"], "enum": ["noon", "amazon", "both"]},
        "max_budget": {"type": ["number", "null"], "accept_numeric_string": True},
        "min_rating": {"type": ["number", "null"], "minimum": 0.0, "maximum": 5.0},
        "exclude_keywords": {"type": ["array", "null"], "items": {"type": "string"}},
        "include_accessories": {"type": ["boolean", "null"]},
        "is_new_product": {"type": ["boolean", "null"]},
        "language": {"type": ["string", "null"], "enum": ["ar", "en"]},
        "clarification_question": {"type": ["string", "null"]},
    },
}

_TASK_JSON_SCHEMAS: dict[str, dict[str, Any]] = {
    "intent_extraction": _INTENT_JSON_SCHEMA,
}


class NonCircuitBreakingLLMError(LLMProviderError):
    """LLMProviderError for non-infrastructure errors (4xx/safety) that must not trip breakers."""

    trip_breaker: bool = False


def _strip_json_code_fences(raw: str) -> str:
    stripped = raw.strip()
    match = _CODE_FENCE_RE.match(stripped)
    if match:
        return match.group(1).strip()
    return stripped


def _is_valid_schema_value(value: Any, prop_schema: Mapping[str, Any]) -> bool:
    allowed_types_raw = prop_schema.get("type")
    allowed_types: tuple[str, ...]
    if isinstance(allowed_types_raw, str):
        allowed_types = (allowed_types_raw,)
    elif isinstance(allowed_types_raw, (list, tuple)):
        allowed_types = tuple(str(t) for t in allowed_types_raw)
    else:
        allowed_types = ()

    if value is None:
        return not allowed_types or "null" in allowed_types

    if allowed_types:
        matched_type = False
        for expected in allowed_types:
            if expected == "string" and isinstance(value, str):
                matched_type = True
                break
            if expected == "boolean" and isinstance(value, bool):
                matched_type = True
                break
            if expected == "integer" and isinstance(value, int) and not isinstance(value, bool):
                matched_type = True
                break
            if expected == "number":
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    if math.isfinite(float(value)):
                        matched_type = True
                        break
                elif prop_schema.get("accept_numeric_string") and isinstance(value, str):
                    try:
                        parsed_dec = Decimal(value.strip())
                    except (InvalidOperation, ValueError):
                        parsed_dec = None
                    if parsed_dec is not None and parsed_dec.is_finite():
                        matched_type = True
                        break
            if expected == "array" and isinstance(value, list):
                matched_type = True
                break
            if expected == "object" and isinstance(value, dict):
                matched_type = True
                break
        if not matched_type:
            return False

    enum_values = prop_schema.get("enum")
    if isinstance(enum_values, (list, tuple)) and value not in enum_values:
        return False

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        num = float(value)
        if not math.isfinite(num):
            return False
        minimum = prop_schema.get("minimum")
        if isinstance(minimum, (int, float)) and num < float(minimum):
            return False
        maximum = prop_schema.get("maximum")
        if isinstance(maximum, (int, float)) and num > float(maximum):
            return False

    if isinstance(value, list):
        items_schema = prop_schema.get("items")
        if isinstance(items_schema, Mapping):
            for elem in value:
                if not _is_valid_schema_value(elem, items_schema):
                    return False

    return True


def validate_json_response_content(
    content: str,
    *,
    provider: str,
    json_mode: bool,
    json_schema: Mapping[str, Any] | None = None,
    task_name: str | None = None,
    usage: LLMCallUsage | None = None,
) -> None:
    """Validate structured JSON object syntax and optional schema before recording CB success."""
    if not json_mode and json_schema is None:
        return

    cleaned = _strip_json_code_fences(content)
    try:
        parsed: Any = json.loads(cleaned)
    except ValueError as exc:
        raise LLMProviderError(
            provider=provider,
            retriable=True,
            reason=f"{provider} returned malformed JSON content in json_mode",
            usage=usage,
        ) from exc

    if not isinstance(parsed, dict):
        raise LLMProviderError(
            provider=provider,
            retriable=True,
            reason=f"{provider} returned non-object JSON content in json_mode",
            usage=usage,
        )

    effective_schema: Mapping[str, Any] | None = (
        json_schema
        if json_schema is not None
        else (_TASK_JSON_SCHEMAS.get(task_name) if (json_mode and task_name is not None) else None)
    )
    if effective_schema is None:
        return

    required = effective_schema.get("required")
    if isinstance(required, (list, tuple)):
        for req_key in required:
            if req_key not in parsed:
                raise LLMProviderError(
                    provider=provider,
                    retriable=True,
                    reason=f"{provider} JSON response missing required field {req_key!r}",
                    usage=usage,
                )

    properties = effective_schema.get("properties")
    if isinstance(properties, Mapping):
        for field_name, prop_schema in properties.items():
            if field_name not in parsed or not isinstance(prop_schema, Mapping):
                continue
            if not _is_valid_schema_value(parsed[field_name], prop_schema):
                raise LLMProviderError(
                    provider=provider,
                    retriable=True,
                    reason=f"{provider} JSON response failed schema validation for {field_name!r}",
                    usage=usage,
                )


def usage_from_response(response: LLMResponse, *, task_name: str) -> LLMCallUsage | None:
    """Build billed LLMCallUsage from an LLMResponse when any usage metadata was reported."""
    if (
        response.input_tokens > 0
        or response.output_tokens > 0
        or response.reasoning_tokens > 0
        or response.cached_input_tokens > 0
    ):
        return LLMCallUsage(
            task_name=task_name,
            provider=response.provider,
            model=response.model,
            input_tokens=response.input_tokens,
            cached_input_tokens=min(response.input_tokens, response.cached_input_tokens),
            output_tokens=response.output_tokens,
            reasoning_tokens=response.reasoning_tokens,
            latency_ms=response.latency_ms,
            used_fallback_model=response.used_fallback_model,
        )
    return None


async def execute_bounded_llm_call(
    *,
    provider: str,
    default_timeout_seconds: float,
    circuit_breaker: CircuitBreaker | None,
    call_fn: Callable[[float], Awaitable[LLMResponse]],
    operation: str = "complete",
    json_mode: bool = False,
    json_schema: Mapping[str, Any] | None = None,
) -> LLMResponse:
    """Execute one non-retried LLM call guarded by DeadlineBudget, JSON gate, and CircuitBreaker."""
    viable, effective_timeout = resolve_stage_timeout(default_timeout_seconds)
    if not viable:
        raise LLMProviderError(
            provider=provider,
            retriable=True,
            reason=f"{provider} skipped: request deadline budget exhausted",
        )

    lease: BreakerLease | None = None
    if circuit_breaker is not None:
        lease = circuit_breaker.acquire_lease()
        if not lease.allowed:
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

        if json_mode or json_schema is not None:
            validate_json_response_content(
                response.content,
                provider=response.provider or provider,
                json_mode=json_mode,
                json_schema=json_schema,
                task_name=operation,
                usage=usage_from_response(response, task_name=operation),
            )
    except LLMProviderError as exc:
        if circuit_breaker is not None and getattr(exc, "trip_breaker", True):
            circuit_breaker.record_failure(lease)
            outcome_recorded = True
        raise
    else:
        if circuit_breaker is not None:
            circuit_breaker.record_success(lease)
            outcome_recorded = True
        return response
    finally:
        if not outcome_recorded and circuit_breaker is not None and lease is not None:
            circuit_breaker.release_probe(lease)
