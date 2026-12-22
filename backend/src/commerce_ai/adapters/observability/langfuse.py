"""Lightweight async off-hot-path httpx Langfuse batch ingestion adapter (F-49, F-63, F-79)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
from pydantic import SecretStr

from commerce_ai.adapters.observability.logging import scrub_log_value
from commerce_ai.adapters.observability.pricing import (
    DEFAULT_SERPER_COST_PER_CALL_USD,
    calculate_search_cost,
    calculate_turn_cost,
    estimate_llm_call_cost,
)
from commerce_ai.config.scoring import SCORING_VERSION
from commerce_ai.config.settings import AppSettings, scrub_sensitive_text
from commerce_ai.domain.models import (
    CostBreakdown,
    FeedbackRating,
    FeedbackRecord,
    SearchTraceRecord,
    TurnStatus,
    TurnTraceRecord,
)
from commerce_ai.domain.resilience import BreakerLease, CircuitBreaker
from commerce_ai.domain.telemetry import (
    mask_telemetry_pii,
    mask_telemetry_pii_in_obj,
    pseudonymize_session_id_for_settings,
    pseudonymize_session_id_with_secrets,
)

logger = logging.getLogger(__name__)

_REDACTED_REFUSED_INPUT = "[REDACTED_REFUSED_INPUT]"
_DEFAULT_QUEUE_MAXSIZE = 256
_DEFAULT_DRAIN_TIMEOUT_SECONDS = 2.0
_MIN_SPAN_DURATION_MS = 0.1


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _parse_iso_utc(raw: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _decimal_float(value: Decimal) -> float:
    return float(round(value, 8))


def _clamp_sample_rate(value: float) -> float:
    if not math.isfinite(value):
        return 1.0
    return min(1.0, max(0.0, float(value)))


class LangfuseTracer:
    """Async off-hot-path TelemetryTracer posting batched events to /api/public/ingestion."""

    is_non_blocking: bool = True

    def __init__(
        self,
        *,
        public_key: SecretStr,
        secret_key: SecretStr,
        host: str = "https://cloud.langfuse.com",
        timeout_seconds: float = 1.5,
        serper_cost_per_call_usd: Decimal = DEFAULT_SERPER_COST_PER_CALL_USD,
        sample_rate: float | None = None,
        queue_maxsize: int = _DEFAULT_QUEUE_MAXSIZE,
        drain_timeout_seconds: float = _DEFAULT_DRAIN_TIMEOUT_SECONDS,
        circuit_breaker: CircuitBreaker | None = None,
        http_client: httpx.AsyncClient | None = None,
        settings: AppSettings | None = None,
    ) -> None:
        self._public_key = public_key
        self._secret_key = secret_key
        self._host = host.strip().rstrip("/")
        self._timeout_seconds = max(0.05, float(timeout_seconds))
        self._serper_cost_per_call_usd = serper_cost_per_call_usd
        resolved_sample_rate = (
            sample_rate
            if sample_rate is not None
            else (settings.langfuse_sample_rate if settings is not None else 1.0)
        )
        self._sample_rate = _clamp_sample_rate(resolved_sample_rate)
        self._queue_maxsize = max(1, int(queue_maxsize))
        self._drain_timeout_seconds = max(0.05, float(drain_timeout_seconds))
        self._circuit_breaker = circuit_breaker or CircuitBreaker(
            name="langfuse",
            consecutive_failures=(
                settings.circuit_breaker_consecutive_failures if settings is not None else 5
            ),
            error_rate_threshold=(
                settings.circuit_breaker_error_rate_threshold if settings is not None else 0.5
            ),
            window_seconds=(
                settings.circuit_breaker_window_seconds if settings is not None else 30.0
            ),
            open_seconds=(settings.circuit_breaker_open_seconds if settings is not None else 30.0),
            min_samples=(settings.circuit_breaker_min_samples if settings is not None else 5),
        )
        self._client = http_client
        self._owns_client = http_client is None
        self._settings = settings

        self._queue: asyncio.Queue[list[dict[str, Any]]] | None = None
        self._queue_loop: asyncio.AbstractEventLoop | None = None
        self._worker_task: asyncio.Task[None] | None = None
        self._closing: bool = False
        self._dropped_count: int = 0
        self._sampled_out_count: int = 0
        self._breaker_skipped_count: int = 0

    @property
    def sample_rate(self) -> float:
        """Return active deterministic trace sampling rate in [0.0, 1.0]."""
        return self._sample_rate

    @property
    def serper_cost_per_call_usd(self) -> Decimal:
        """Return configured USD per Serper credit for fallback trace cost calculation."""
        return self._serper_cost_per_call_usd

    @property
    def dropped_count(self) -> int:
        """Return total trace batches dropped due to queue overflow or post-close calls."""
        return self._dropped_count

    @property
    def sampled_out_count(self) -> int:
        """Return total trace batches skipped by deterministic sampling."""
        return self._sampled_out_count

    @property
    def breaker_skipped_count(self) -> int:
        """Return total trace batches skipped while the Langfuse circuit breaker was open."""
        return self._breaker_skipped_count

    @property
    def pending_count(self) -> int:
        """Return current number of queued batches awaiting background export."""
        return self._queue.qsize() if self._queue is not None else 0

    @property
    def circuit_breaker(self) -> CircuitBreaker:
        """Expose the CircuitBreaker guarding Langfuse HTTP exports."""
        return self._circuit_breaker

    def _get_queue(self) -> asyncio.Queue[list[dict[str, Any]]]:
        running_loop = asyncio.get_running_loop()
        if self._queue is None or self._queue_loop is not running_loop:
            self._queue = asyncio.Queue(maxsize=self._queue_maxsize)
            self._queue_loop = running_loop
            self._worker_task = None
        return self._queue

    def _ensure_worker_started(self) -> None:
        if self._worker_task is not None and not self._worker_task.done():
            return
        self._worker_task = asyncio.create_task(
            self._worker_loop(),
            name="commerce_ai_langfuse_worker",
        )

    def _enqueue_batch(self, batch: list[dict[str, Any]]) -> bool:
        if self._closing:
            self._dropped_count += 1
            return False
        queue = self._get_queue()
        try:
            queue.put_nowait(batch)
        except asyncio.QueueFull:
            self._dropped_count += 1
            logger.warning(
                "Langfuse telemetry queue full (maxsize=%d, dropped_total=%d); "
                "dropping newest batch cleanly.",
                self._queue_maxsize,
                self._dropped_count,
            )
            return False
        self._ensure_worker_started()
        return True

    async def _worker_loop(self) -> None:
        queue = self._queue
        if queue is None:
            return
        try:
            while True:
                try:
                    batch = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                try:
                    await self._post_batch(batch)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning(
                        "Unexpected Langfuse worker error ignored cleanly: %s",
                        self._scrub_text(f"{type(exc).__name__}: {exc}"),
                    )
                finally:
                    queue.task_done()
        finally:
            current = asyncio.current_task()
            if self._worker_task is current:
                self._worker_task = None
            if not self._closing and self._queue is queue and not queue.empty():
                self._ensure_worker_started()

    def _should_sample(self, key: str, *, always_trace: bool) -> bool:
        if always_trace:
            return True
        if self._sample_rate >= 1.0:
            return True
        if self._sample_rate <= 0.0:
            self._sampled_out_count += 1
            return False
        digest = hashlib.sha256(key.encode("utf-8")).digest()
        bucket = int.from_bytes(digest[:8], "big") / float(1 << 64)
        if bucket < self._sample_rate:
            return True
        self._sampled_out_count += 1
        return False

    def _is_priority_chat_trace(self, trace: TurnTraceRecord) -> bool:
        return (
            trace.status in {TurnStatus.DEGRADED, TurnStatus.REFUSED}
            or trace.degraded_reason is not None
            or trace.guardrail_reason_code is not None
            or trace.used_rule_intent_fallback
            or any(call.guardrail_fallback for call in trace.llm_calls)
            or any(state == "open" for state in trace.breaker_states.values())
        )

    def _is_priority_search_trace(self, trace: SearchTraceRecord) -> bool:
        return trace.degraded_fewer_than_k or any(
            state == "open" for state in trace.breaker_states.values()
        )

    def _extra_secrets(self) -> tuple[str, ...]:
        secrets: list[str] = []
        for secret_obj in (self._public_key, self._secret_key):
            raw = secret_obj.get_secret_value()
            if raw:
                secrets.append(raw)
        return tuple(secrets)

    def _scrub_text(self, text: str) -> str:
        return scrub_sensitive_text(
            text,
            settings=self._settings,
            extra_secrets=self._extra_secrets(),
        )

    def _scrub_obj(self, payload: Any) -> Any:
        return scrub_log_value(
            payload,
            settings=self._settings,
            extra_secrets=self._extra_secrets(),
        )

    def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self._timeout_seconds)
            self._owns_client = True
        return self._client

    def _resolve_environment(self, explicit_env: str | None) -> str | None:
        if explicit_env:
            return explicit_env
        if self._settings is not None:
            return self._settings.app_env
        return None

    def _resolve_release(self, explicit_release: str | None) -> str | None:
        if explicit_release:
            return explicit_release
        if self._settings is not None:
            return self._settings.app_release
        return None

    def _resolve_stage_span_window(
        self,
        trace: TurnTraceRecord,
        stage_names: tuple[str, ...],
        *,
        fallback_end: datetime,
        fallback_duration_ms: float,
    ) -> tuple[datetime, datetime]:
        starts: list[datetime] = []
        ends: list[datetime] = []
        for name in stage_names:
            raw_span = trace.stage_spans.get(name)
            if raw_span is None:
                continue
            parsed_start = _parse_iso_utc(raw_span[0])
            parsed_end = _parse_iso_utc(raw_span[1])
            if parsed_start is not None and parsed_end is not None:
                starts.append(parsed_start)
                ends.append(parsed_end)
        if starts and ends:
            span_start = min(starts)
            span_end = max(ends)
            if span_end <= span_start:
                span_end = span_start + timedelta(milliseconds=_MIN_SPAN_DURATION_MS)
            return span_start, span_end

        stage_ms = sum(max(0.0, float(trace.stage_latencies_ms.get(n, 0.0))) for n in stage_names)
        effective_ms = max(_MIN_SPAN_DURATION_MS, stage_ms or fallback_duration_ms)
        span_end = fallback_end
        span_start = span_end - timedelta(milliseconds=effective_ms)
        return span_start, span_end

    def _build_chat_batch(
        self,
        trace: TurnTraceRecord,
        cost: CostBreakdown,
    ) -> list[dict[str, Any]]:
        now = datetime.now(UTC)
        trace_id = trace.request_id or str(uuid.uuid4())
        safe_input = (
            _REDACTED_REFUSED_INPUT
            if trace.status == TurnStatus.REFUSED
            else mask_telemetry_pii(trace.user_input)
        )
        if trace.session_id and trace.session_id.strip():
            if self._settings is not None:
                pseudonymized_session_id = pseudonymize_session_id_with_secrets(
                    trace.session_id,
                    telemetry_hmac_key=self._settings.telemetry_hmac_key,
                    session_signing_secret=self._settings.session_signing_secret,
                )
            else:
                pseudonymized_session_id = pseudonymize_session_id_for_settings(
                    trace.session_id, None
                )
        else:
            pseudonymized_session_id = ""

        safe_intent_dict = (
            mask_telemetry_pii_in_obj(trace.intent.model_dump(mode="json"))
            if trace.intent is not None
            else None
        )
        safe_intent_query = (
            safe_intent_dict.get("query")
            if isinstance(safe_intent_dict, dict)
            else (mask_telemetry_pii(trace.intent.query) if trace.intent is not None else None)
        )
        safe_top_offers = (
            mask_telemetry_pii_in_obj(list(trace.top_offers_summary))
            if trace.top_offers_summary
            else []
        )

        environment = self._resolve_environment(trace.app_env)
        release = self._resolve_release(trace.app_release)
        scoring_version = trace.scoring_version or SCORING_VERSION
        catalog_version = trace.catalog_version or (
            self._settings.catalog_version if self._settings is not None else None
        )
        scoring_fingerprint = trace.scoring_fingerprint or (
            self._settings.scoring_fingerprint if self._settings is not None else None
        )
        total_cached_input_tokens = max(
            trace.cached_input_tokens,
            sum(call.cached_input_tokens for call in trace.llm_calls),
        )
        total_reasoning_tokens = max(
            trace.reasoning_tokens,
            sum(call.reasoning_tokens for call in trace.llm_calls),
        )
        stage_latencies = {
            str(stage): round(max(0.0, float(dur)), 3)
            for stage, dur in trace.stage_latencies_ms.items()
        }
        breaker_states = {str(k): str(v) for k, v in trace.breaker_states.items()}

        tags = [
            trace.country.value,
            trace.language,
            trace.action.value,
            trace.status.value,
        ]
        if environment:
            tags.append(f"env:{environment}")
        if trace.tier_used:
            tags.append(f"tier:{trace.tier_used}")
        if trace.scope is not None:
            tags.append(f"scope:{trace.scope.value}")

        trace_body: dict[str, Any] = {
            "id": trace_id,
            "timestamp": _iso_utc(now),
            "name": "shopping_chat_turn",
            "sessionId": pseudonymized_session_id,
            "input": {
                "message": safe_input,
                "country": trace.country.value,
                "language": trace.language,
            },
            "output": {
                "action": trace.action.value,
                "status": trace.status.value,
                "top_offers_count": trace.top_offers_count,
                "degraded_reason": trace.degraded_reason,
            },
            "metadata": {
                "request_id": trace.request_id,
                "action": trace.action.value,
                "status": trace.status.value,
                "scope": trace.scope.value if trace.scope is not None else None,
                "tier_used": trace.tier_used,
                "country": trace.country.value,
                "language": trace.language,
                "intent_query": safe_intent_query,
                "intent": safe_intent_dict,
                "top_offers": safe_top_offers,
                "used_rule_intent_fallback": trace.used_rule_intent_fallback,
                "used_template_summary": trace.used_template_summary,
                "guardrail_reason_code": trace.guardrail_reason_code,
                "latency_ms": trace.latency_ms,
                "stage_latencies_ms": stage_latencies,
                "breaker_states": breaker_states,
                "llm_calls": len(trace.llm_calls),
                "cached_input_tokens": total_cached_input_tokens,
                "reasoning_tokens": total_reasoning_tokens,
                "catalog_billable_credits": trace.catalog_billable_credits,
                "cache_layer": trace.cache_layer,
                "prompt_version": trace.prompt_version,
                "scoring_version": scoring_version,
                "scoring_fingerprint": scoring_fingerprint,
                "catalog_version": catalog_version,
                "app_env": environment,
                "release": release,
                "cost_usd": _decimal_float(cost.total_cost_usd),
                "llm_cost_usd": _decimal_float(cost.llm_total_cost_usd),
                "catalog_search_cost_usd": _decimal_float(cost.catalog_search_cost_usd),
                "pricing_fallback": cost.pricing_fallback,
            },
            "tags": tags,
        }
        if environment is not None:
            trace_body["environment"] = environment
        if release is not None:
            trace_body["release"] = release

        trace_event: dict[str, Any] = {
            "id": str(uuid.uuid4()),
            "timestamp": _iso_utc(now),
            "type": "trace-create",
            "body": trace_body,
        }
        batch: list[dict[str, Any]] = [trace_event]

        total_turn_ms = max(
            _MIN_SPAN_DURATION_MS,
            float(trace.latency_ms),
            sum(max(_MIN_SPAN_DURATION_MS, call.latency_ms) for call in trace.llm_calls),
        )
        turn_start = now - timedelta(milliseconds=total_turn_ms)

        # Lay out LLM generations sequentially using real stage timestamps when available so
        # multiple generations never share overlapping fabricated endTimes (F-79).
        fallback_cursor = turn_start
        last_gen_end: datetime | None = None
        for idx, call in enumerate(trace.llm_calls):
            stage_key = (
                "intent_llm"
                if call.task_name == "intent_extraction"
                else ("explain" if call.task_name == "offer_explanation" else None)
            )
            call_duration_ms = max(_MIN_SPAN_DURATION_MS, float(call.latency_ms))
            raw_span = trace.stage_spans.get(stage_key) if stage_key is not None else None
            if raw_span is not None:
                parsed_start = _parse_iso_utc(raw_span[0])
                parsed_end = _parse_iso_utc(raw_span[1])
                if parsed_start is not None and parsed_end is not None:
                    call_start = (
                        max(parsed_start, last_gen_end)
                        if last_gen_end is not None
                        else parsed_start
                    )
                    call_end = max(
                        parsed_end,
                        call_start + timedelta(milliseconds=_MIN_SPAN_DURATION_MS),
                    )
                else:
                    call_start = fallback_cursor
                    call_end = call_start + timedelta(milliseconds=call_duration_ms)
            else:
                call_start = fallback_cursor
                call_end = call_start + timedelta(milliseconds=call_duration_ms)

            fallback_cursor = call_end + timedelta(milliseconds=_MIN_SPAN_DURATION_MS)
            last_gen_end = call_end

            in_cost, out_cost, est_total, _ = estimate_llm_call_cost(call)
            call_cost = (
                cost.per_call_costs_usd[idx] if idx < len(cost.per_call_costs_usd) else est_total
            )
            total_tokens = call.input_tokens + call.output_tokens
            batch.append(
                {
                    "id": str(uuid.uuid4()),
                    "timestamp": _iso_utc(call_end),
                    "type": "generation-create",
                    "body": {
                        "id": str(uuid.uuid4()),
                        "traceId": trace_id,
                        "name": call.task_name,
                        "startTime": _iso_utc(call_start),
                        "endTime": _iso_utc(call_end),
                        "model": (
                            call.model if "/" in call.model else f"{call.provider}/{call.model}"
                        ),
                        "usage": {
                            "input": call.input_tokens,
                            "output": call.output_tokens,
                            "total": total_tokens,
                            "cached_input_tokens": call.cached_input_tokens,
                            "reasoning_tokens": call.reasoning_tokens,
                            "unit": "TOKENS",
                        },
                        "usageDetails": {
                            "input": call.input_tokens,
                            "output": call.output_tokens,
                            "total": total_tokens,
                            "cached_input_tokens": call.cached_input_tokens,
                            "reasoning_tokens": call.reasoning_tokens,
                        },
                        "costDetails": {
                            "input": _decimal_float(in_cost),
                            "output": _decimal_float(out_cost),
                            "total": _decimal_float(call_cost),
                        },
                        "metadata": {
                            "request_id": trace.request_id,
                            "provider": call.provider,
                            "latency_ms": call.latency_ms,
                            "cached_input_tokens": call.cached_input_tokens,
                            "reasoning_tokens": call.reasoning_tokens,
                            "used_fallback_model": call.used_fallback_model,
                            "guardrail_fallback": call.guardrail_fallback,
                        },
                    },
                }
            )

        if trace.catalog_called or trace.action.value == "compare":
            llm_total_ms = sum(max(0.0, call.latency_ms) for call in trace.llm_calls)
            fallback_catalog_ms = max(
                _MIN_SPAN_DURATION_MS,
                float(trace.latency_ms) - llm_total_ms,
            )
            span_start, span_end = self._resolve_stage_span_window(
                trace,
                ("catalog", "ranking"),
                fallback_end=now,
                fallback_duration_ms=fallback_catalog_ms,
            )
            batch.append(
                {
                    "id": str(uuid.uuid4()),
                    "timestamp": _iso_utc(span_end),
                    "type": "span-create",
                    "body": {
                        "id": str(uuid.uuid4()),
                        "traceId": trace_id,
                        "name": "catalog_and_ranking",
                        "startTime": _iso_utc(span_start),
                        "endTime": _iso_utc(span_end),
                        "metadata": {
                            "request_id": trace.request_id,
                            "catalog_called": trace.catalog_called,
                            "catalog_cache_hit": trace.catalog_cache_hit,
                            "catalog_source_mode": (
                                trace.catalog_source_mode.value
                                if trace.catalog_source_mode is not None
                                else None
                            ),
                            "catalog_billable_credits": trace.catalog_billable_credits,
                            "catalog_candidates_count": trace.catalog_candidates_count,
                            "top_offers_count": trace.top_offers_count,
                            "filtered_accessories_count": trace.filtered_accessories_count,
                            "filtered_outliers_count": trace.filtered_outliers_count,
                            "scoring_version": scoring_version,
                            "catalog_version": catalog_version,
                            "catalog_latency_ms": stage_latencies.get("catalog"),
                            "ranking_latency_ms": stage_latencies.get("ranking"),
                            "catalog_search_cost_usd": _decimal_float(cost.catalog_search_cost_usd),
                        },
                    },
                }
            )

        return batch

    def _build_search_batch(
        self,
        trace: SearchTraceRecord,
        cost: CostBreakdown,
    ) -> list[dict[str, Any]]:
        now = datetime.now(UTC)
        trace_id = trace.request_id or str(uuid.uuid4())
        environment = self._resolve_environment(trace.app_env)
        release = self._resolve_release(trace.app_release)
        scoring_version = trace.scoring_version or SCORING_VERSION
        catalog_version = trace.catalog_version or (
            self._settings.catalog_version if self._settings is not None else None
        )
        breaker_states = {str(k): str(v) for k, v in trace.breaker_states.items()}
        stage_latencies = {
            str(stage): round(max(0.0, float(dur)), 3)
            for stage, dur in trace.stage_latencies_ms.items()
        }
        safe_top_offers = (
            mask_telemetry_pii_in_obj(list(trace.top_offers_summary))
            if trace.top_offers_summary
            else []
        )

        span_duration_ms = max(_MIN_SPAN_DURATION_MS, float(trace.latency_ms))
        span_end = now
        span_start = span_end - timedelta(milliseconds=span_duration_ms)

        tags = [trace.intent.country.value, trace.intent.language, "direct_search"]
        if environment:
            tags.append(f"env:{environment}")

        trace_body: dict[str, Any] = {
            "id": trace_id,
            "timestamp": _iso_utc(now),
            "name": "direct_search",
            "input": mask_telemetry_pii_in_obj(trace.intent.model_dump(mode="json")),
            "output": {
                "returned_offers_count": trace.returned_offers_count,
                "degraded_fewer_than_k": trace.degraded_fewer_than_k,
            },
            "metadata": {
                "request_id": trace.request_id,
                "source_mode": trace.source_mode.value,
                "cache_hit": trace.cache_hit,
                "latency_ms": trace.latency_ms,
                "stage_latencies_ms": stage_latencies,
                "scoring_version": scoring_version,
                "catalog_version": catalog_version,
                "breaker_states": breaker_states,
                "top_offers": safe_top_offers,
                "app_env": environment,
                "release": release,
                "cost_usd": _decimal_float(cost.total_cost_usd),
            },
            "tags": tags,
        }
        if environment is not None:
            trace_body["environment"] = environment
        if release is not None:
            trace_body["release"] = release

        return [
            {
                "id": str(uuid.uuid4()),
                "timestamp": _iso_utc(now),
                "type": "trace-create",
                "body": trace_body,
            },
            {
                "id": str(uuid.uuid4()),
                "timestamp": _iso_utc(span_end),
                "type": "span-create",
                "body": {
                    "id": str(uuid.uuid4()),
                    "traceId": trace_id,
                    "name": "catalog_and_ranking",
                    "startTime": _iso_utc(span_start),
                    "endTime": _iso_utc(span_end),
                    "metadata": {
                        "request_id": trace.request_id,
                        "source_mode": trace.source_mode.value,
                        "cache_hit": trace.cache_hit,
                        "total_candidates": trace.total_candidates,
                        "returned_offers_count": trace.returned_offers_count,
                        "filtered_accessories_count": trace.filtered_accessories_count,
                        "filtered_outliers_count": trace.filtered_outliers_count,
                        "degraded_fewer_than_k": trace.degraded_fewer_than_k,
                        "scoring_version": scoring_version,
                        "catalog_version": catalog_version,
                        "catalog_search_cost_usd": _decimal_float(cost.catalog_search_cost_usd),
                    },
                },
            },
        ]

    def _inspect_multistatus_response(self, response: httpx.Response) -> tuple[bool, int]:
        """Inspect HTTP 207 Multi-Status body for partial/full ingestion errors (F-79)."""
        try:
            parsed = response.json()
        except ValueError:
            body_preview = self._scrub_text(response.text)[:300] if response.text else ""
            logger.warning(
                "Langfuse ingestion HTTP 207 returned non-JSON body: %s",
                body_preview,
            )
            return False, 0

        if not isinstance(parsed, dict):
            return False, 0
        raw_errors = parsed.get("errors")
        if not isinstance(raw_errors, list) or not raw_errors:
            return False, 0

        scrubbed_errors = self._scrub_obj(raw_errors[:5])
        preview = self._scrub_text(json.dumps(scrubbed_errors, ensure_ascii=False))[:300]
        logger.warning(
            "Langfuse ingestion HTTP 207 reported %d error(s): %s",
            len(raw_errors),
            preview,
        )
        raw_successes = parsed.get("successes")
        all_failed = not (isinstance(raw_successes, list) and len(raw_successes) > 0)
        return all_failed, len(raw_errors)

    async def _post_batch(self, batch: list[dict[str, Any]]) -> None:
        if not self._host or not (
            self._host.startswith("http://") or self._host.startswith("https://")
        ):
            logger.warning(
                "Skipping Langfuse ingestion due to invalid host URL: %s",
                self._scrub_text(self._host),
            )
            return

        lease: BreakerLease = self._circuit_breaker.acquire_lease()
        if not lease.allowed:
            self._breaker_skipped_count += 1
            return

        endpoint = f"{self._host}/api/public/ingestion"
        scrubbed_payload = self._scrub_obj({"batch": batch})
        client = self._ensure_client()
        outcome_recorded = False

        try:
            try:
                response = await asyncio.wait_for(
                    client.post(
                        endpoint,
                        json=scrubbed_payload,
                        auth=(
                            self._public_key.get_secret_value(),
                            self._secret_key.get_secret_value(),
                        ),
                        timeout=self._timeout_seconds,
                    ),
                    timeout=self._timeout_seconds,
                )
            except (TimeoutError, httpx.HTTPError, ValueError, RuntimeError, OSError) as exc:
                self._circuit_breaker.record_failure(lease)
                outcome_recorded = True
                logger.warning(
                    "Langfuse telemetry export failed cleanly: %s",
                    self._scrub_text(f"{type(exc).__name__}: {exc}"),
                )
                return

            if response.status_code < 200 or response.status_code >= 300:
                self._circuit_breaker.record_failure(lease)
                outcome_recorded = True
                body_preview = self._scrub_text(response.text)[:300] if response.text else ""
                logger.warning(
                    "Langfuse ingestion returned HTTP %s: %s",
                    response.status_code,
                    body_preview,
                )
                return

            if response.status_code == 207:
                all_failed, _ = self._inspect_multistatus_response(response)
                if all_failed:
                    self._circuit_breaker.record_failure(lease)
                else:
                    self._circuit_breaker.record_success(lease)
                outcome_recorded = True
                return

            self._circuit_breaker.record_success(lease)
            outcome_recorded = True
        finally:
            if not outcome_recorded:
                self._circuit_breaker.release_probe(lease)

    async def record_chat_turn(self, trace: TurnTraceRecord) -> None:
        """Build chat trace batch and enqueue asynchronously off the request hot path."""
        try:
            sample_key = trace.request_id or trace.session_id or "chat"
            if not self._should_sample(
                sample_key,
                always_trace=self._is_priority_chat_trace(trace),
            ):
                return
            cost = trace.cost or calculate_turn_cost(
                trace.llm_calls,
                catalog_called=trace.catalog_called,
                catalog_source_mode=trace.catalog_source_mode,
                catalog_cache_hit=trace.catalog_cache_hit,
                serper_cost_per_call_usd=self._serper_cost_per_call_usd,
                catalog_credits=trace.catalog_billable_credits,
            )
            batch = self._build_chat_batch(trace, cost)
            self._enqueue_batch(batch)
        except Exception as exc:
            logger.warning(
                "Unexpected Langfuse chat trace error ignored cleanly: %s",
                self._scrub_text(f"{type(exc).__name__}: {exc}"),
            )

    async def record_direct_search(self, trace: SearchTraceRecord) -> None:
        """Build direct search trace batch and enqueue asynchronously off the hot path."""
        try:
            sample_key = trace.request_id or trace.intent.query
            if not self._should_sample(
                sample_key,
                always_trace=self._is_priority_search_trace(trace),
            ):
                return
            cost = trace.cost or calculate_search_cost(
                source_mode=trace.source_mode,
                cache_hit=trace.cache_hit,
                serper_cost_per_call_usd=self._serper_cost_per_call_usd,
            )
            batch = self._build_search_batch(trace, cost)
            self._enqueue_batch(batch)
        except Exception as exc:
            logger.warning(
                "Unexpected Langfuse search trace error ignored cleanly: %s",
                self._scrub_text(f"{type(exc).__name__}: {exc}"),
            )

    def _build_feedback_batch(self, record: FeedbackRecord) -> list[dict[str, Any]]:
        now = datetime.now(UTC)
        score_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"commerce_ai:feedback:{record.request_id}"))
        return [
            {
                "id": str(uuid.uuid4()),
                "timestamp": _iso_utc(now),
                "type": "score-create",
                "body": {
                    "id": score_id,
                    "traceId": record.request_id,
                    "name": "user_feedback",
                    "value": 1 if record.rating == FeedbackRating.UP else 0,
                    "dataType": "NUMERIC",
                },
            }
        ]

    async def record_feedback(self, record: FeedbackRecord) -> None:
        """Enqueue one deterministic Langfuse score-create event (always sampled at 1.0)."""
        try:
            batch = self._build_feedback_batch(record)
            self._enqueue_batch(batch)
        except Exception as exc:
            logger.warning(
                "Unexpected Langfuse feedback trace error ignored cleanly: %s",
                self._scrub_text(f"{type(exc).__name__}: {exc}"),
            )

    async def flush(self, *, timeout_seconds: float | None = None) -> bool:
        """Wait for all currently queued Langfuse batches to finish exporting."""
        queue = self._queue
        worker = self._worker_task
        if (queue is None or queue.empty()) and (worker is None or worker.done()):
            return True

        if queue is not None and not queue.empty() and (worker is None or worker.done()):
            self._ensure_worker_started()
            worker = self._worker_task

        async def _drain() -> None:
            if queue is not None:
                await queue.join()
            active = self._worker_task
            if active is not None and not active.done():
                await active

        try:
            if timeout_seconds is not None:
                await asyncio.wait_for(_drain(), timeout=max(0.01, float(timeout_seconds)))
            else:
                await _drain()
            return True
        except TimeoutError:
            return False

    async def aclose(self, *, drain_timeout_seconds: float | None = None) -> None:
        """Drain queued telemetry up to drain_timeout_seconds and close owned HTTP client."""
        self._closing = True
        effective_drain = (
            self._drain_timeout_seconds
            if drain_timeout_seconds is None
            else max(0.01, float(drain_timeout_seconds))
        )
        drained = await self.flush(timeout_seconds=effective_drain)
        if not drained:
            worker = self._worker_task
            if worker is not None and not worker.done():
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
            self._worker_task = None
            logger.warning(
                "Langfuse telemetry drain timed out after %.2fs with %d batch(es) pending.",
                effective_drain,
                self.pending_count,
            )

        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None
