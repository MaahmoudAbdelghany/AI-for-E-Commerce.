"""Lightweight async httpx Langfuse batch ingestion adapter with INV-08 degradation."""

import logging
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
from commerce_ai.config.settings import AppSettings, scrub_sensitive_text
from commerce_ai.domain.models import (
    CostBreakdown,
    FeedbackRating,
    FeedbackRecord,
    SearchTraceRecord,
    TurnStatus,
    TurnTraceRecord,
)
from commerce_ai.domain.telemetry import (
    mask_telemetry_pii,
    mask_telemetry_pii_in_obj,
    pseudonymize_session_id_for_settings,
    pseudonymize_session_id_with_secrets,
)

logger = logging.getLogger(__name__)

_REDACTED_REFUSED_INPUT = "[REDACTED_REFUSED_INPUT]"


def _iso_utc(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


def _decimal_float(value: Decimal) -> float:
    return float(round(value, 8))


class LangfuseTracer:
    """Async TelemetryTracer posting batched Langfuse events to /api/public/ingestion."""

    def __init__(
        self,
        *,
        public_key: SecretStr,
        secret_key: SecretStr,
        host: str = "https://cloud.langfuse.com",
        timeout_seconds: float = 1.5,
        serper_cost_per_call_usd: Decimal = DEFAULT_SERPER_COST_PER_CALL_USD,
        http_client: httpx.AsyncClient | None = None,
        settings: AppSettings | None = None,
    ) -> None:
        self._public_key = public_key
        self._secret_key = secret_key
        self._host = host.strip().rstrip("/")
        self._timeout_seconds = max(0.05, float(timeout_seconds))
        self._serper_cost_per_call_usd = serper_cost_per_call_usd
        self._client = http_client
        self._owns_client = http_client is None
        self._settings = settings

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
        safe_intent_query = (
            mask_telemetry_pii(trace.intent.query) if trace.intent is not None else None
        )

        trace_event: dict[str, Any] = {
            "id": str(uuid.uuid4()),
            "timestamp": _iso_utc(now),
            "type": "trace-create",
            "body": {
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
                    "country": trace.country.value,
                    "language": trace.language,
                    "intent_query": safe_intent_query,
                    "used_rule_intent_fallback": trace.used_rule_intent_fallback,
                    "used_template_summary": trace.used_template_summary,
                    "guardrail_reason_code": trace.guardrail_reason_code,
                    "latency_ms": trace.latency_ms,
                    "llm_calls": len(trace.llm_calls),
                    "cache_layer": trace.cache_layer,
                    "prompt_version": trace.prompt_version,
                    "scoring_version": trace.scoring_version,
                    "catalog_version": trace.catalog_version,
                    "cost_usd": _decimal_float(cost.total_cost_usd),
                    "llm_cost_usd": _decimal_float(cost.llm_total_cost_usd),
                    "catalog_search_cost_usd": _decimal_float(cost.catalog_search_cost_usd),
                    "pricing_fallback": cost.pricing_fallback,
                },
                "tags": [
                    trace.country.value,
                    trace.language,
                    trace.action.value,
                    trace.status.value,
                ],
            },
        }
        batch: list[dict[str, Any]] = [trace_event]

        for idx, call in enumerate(trace.llm_calls):
            call_end = now
            call_start = call_end - timedelta(milliseconds=max(0.0, call.latency_ms))
            in_cost, out_cost, est_total, _ = estimate_llm_call_cost(call)
            call_cost = (
                cost.per_call_costs_usd[idx] if idx < len(cost.per_call_costs_usd) else est_total
            )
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
                            "total": call.input_tokens + call.output_tokens,
                            "cached_input_tokens": call.cached_input_tokens,
                            "unit": "TOKENS",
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
                            "used_fallback_model": call.used_fallback_model,
                            "guardrail_fallback": call.guardrail_fallback,
                        },
                    },
                }
            )

        if trace.catalog_called or trace.action.value == "compare":
            batch.append(
                {
                    "id": str(uuid.uuid4()),
                    "timestamp": _iso_utc(now),
                    "type": "span-create",
                    "body": {
                        "id": str(uuid.uuid4()),
                        "traceId": trace_id,
                        "name": "catalog_and_ranking",
                        "startTime": _iso_utc(now),
                        "endTime": _iso_utc(now),
                        "metadata": {
                            "request_id": trace.request_id,
                            "catalog_called": trace.catalog_called,
                            "catalog_cache_hit": trace.catalog_cache_hit,
                            "catalog_source_mode": (
                                trace.catalog_source_mode.value
                                if trace.catalog_source_mode is not None
                                else None
                            ),
                            "catalog_candidates_count": trace.catalog_candidates_count,
                            "top_offers_count": trace.top_offers_count,
                            "filtered_accessories_count": trace.filtered_accessories_count,
                            "filtered_outliers_count": trace.filtered_outliers_count,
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
        return [
            {
                "id": str(uuid.uuid4()),
                "timestamp": _iso_utc(now),
                "type": "trace-create",
                "body": {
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
                        "cost_usd": _decimal_float(cost.total_cost_usd),
                    },
                    "tags": [trace.intent.country.value, trace.intent.language, "direct_search"],
                },
            },
            {
                "id": str(uuid.uuid4()),
                "timestamp": _iso_utc(now),
                "type": "span-create",
                "body": {
                    "id": str(uuid.uuid4()),
                    "traceId": trace_id,
                    "name": "catalog_and_ranking",
                    "startTime": _iso_utc(now),
                    "endTime": _iso_utc(now),
                    "metadata": {
                        "request_id": trace.request_id,
                        "source_mode": trace.source_mode.value,
                        "cache_hit": trace.cache_hit,
                        "total_candidates": trace.total_candidates,
                        "returned_offers_count": trace.returned_offers_count,
                        "filtered_accessories_count": trace.filtered_accessories_count,
                        "filtered_outliers_count": trace.filtered_outliers_count,
                        "degraded_fewer_than_k": trace.degraded_fewer_than_k,
                        "catalog_search_cost_usd": _decimal_float(cost.catalog_search_cost_usd),
                    },
                },
            },
        ]

    async def _post_batch(self, batch: list[dict[str, Any]]) -> None:
        if not self._host or not (
            self._host.startswith("http://") or self._host.startswith("https://")
        ):
            logger.warning(
                "Skipping Langfuse ingestion due to invalid host URL: %s",
                self._scrub_text(self._host),
            )
            return

        endpoint = f"{self._host}/api/public/ingestion"
        scrubbed_payload = self._scrub_obj({"batch": batch})
        client = self._ensure_client()

        try:
            response = await client.post(
                endpoint,
                json=scrubbed_payload,
                auth=(self._public_key.get_secret_value(), self._secret_key.get_secret_value()),
                timeout=self._timeout_seconds,
            )
        except (httpx.HTTPError, ValueError, RuntimeError, OSError) as exc:
            logger.warning(
                "Langfuse telemetry export failed cleanly: %s",
                self._scrub_text(f"{type(exc).__name__}: {exc}"),
            )
            return

        if response.status_code < 200 or response.status_code >= 300:
            body_preview = self._scrub_text(response.text)[:300] if response.text else ""
            logger.warning(
                "Langfuse ingestion returned HTTP %s: %s",
                response.status_code,
                body_preview,
            )

    async def record_chat_turn(self, trace: TurnTraceRecord) -> None:
        """Calculate deterministic cost and export batched chat trace events to Langfuse."""
        try:
            cost = trace.cost or calculate_turn_cost(
                trace.llm_calls,
                catalog_called=trace.catalog_called,
                catalog_source_mode=trace.catalog_source_mode,
                catalog_cache_hit=trace.catalog_cache_hit,
                serper_cost_per_call_usd=self._serper_cost_per_call_usd,
            )
            batch = self._build_chat_batch(trace, cost)
            await self._post_batch(batch)
        except Exception as exc:
            logger.warning(
                "Unexpected Langfuse chat trace error ignored cleanly: %s",
                self._scrub_text(f"{type(exc).__name__}: {exc}"),
            )

    async def record_direct_search(self, trace: SearchTraceRecord) -> None:
        """Calculate deterministic cost and export batched direct search trace events."""
        try:
            cost = trace.cost or calculate_search_cost(
                source_mode=trace.source_mode,
                cache_hit=trace.cache_hit,
                serper_cost_per_call_usd=self._serper_cost_per_call_usd,
            )
            batch = self._build_search_batch(trace, cost)
            await self._post_batch(batch)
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
        """Post one deterministic Langfuse score-create event best-effort without raising."""
        try:
            batch = self._build_feedback_batch(record)
            await self._post_batch(batch)
        except Exception as exc:
            logger.warning(
                "Unexpected Langfuse feedback trace error ignored cleanly: %s",
                self._scrub_text(f"{type(exc).__name__}: {exc}"),
            )

    async def aclose(self) -> None:
        """Close internally owned httpx.AsyncClient if created."""
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None
