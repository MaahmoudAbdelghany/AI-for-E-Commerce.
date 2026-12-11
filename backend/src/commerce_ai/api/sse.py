"""UTF-8 Server-Sent Events (SSE) formatting and disconnect-safe turn runner."""

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Mapping
from typing import Any

from pydantic import BaseModel

from commerce_ai.agent.graph import ShoppingAssistantWorkflow
from commerce_ai.agent.prompts import PROMPT_VERSION
from commerce_ai.api.errors import scrub_error_text
from commerce_ai.api.schemas import (
    ChatRequest,
    ChatResponse,
    ErrorResponse,
    StreamIntentEvent,
    StreamOffersEvent,
    StreamSummaryEvent,
)
from commerce_ai.api.turn_logging import emit_chat_turn_completed_log
from commerce_ai.config.scoring import SCORING_VERSION
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.models import TurnStreamEvent

logger = logging.getLogger(__name__)

_BACKGROUND_STREAM_TASKS: set[asyncio.Task[None]] = set()

_STREAM_VALIDATORS: dict[str, type[BaseModel]] = {
    "intent": StreamIntentEvent,
    "offers": StreamOffersEvent,
    "summary": StreamSummaryEvent,
}


def format_sse_event(event_name: str, payload: BaseModel | Mapping[str, Any]) -> bytes:
    """Serialize one valid UTF-8 single-line SSE frame terminated by a blank line."""
    raw_obj = payload.model_dump(mode="json") if isinstance(payload, BaseModel) else dict(payload)
    json_data = json.dumps(raw_obj, ensure_ascii=False, separators=(",", ":"))
    safe_event = event_name.replace("\r", "").replace("\n", "")
    return f"event: {safe_event}\ndata: {json_data}\n\n".encode()


def build_sanitized_stream_error_event(*, request_id: str) -> ErrorResponse:
    """Return a sanitized generic ErrorResponse for unexpected mid-stream exceptions."""
    return ErrorResponse(
        error_code="internal_error",
        message="An unexpected internal error occurred. Please retry.",
        retriable=True,
        request_id=request_id,
        details=None,
    )


async def stream_chat_turn_sse(
    *,
    payload: ChatRequest,
    session_id: str,
    request_id: str,
    spend_cap_mode: bool,
    spend_cap_reason: str | None,
    settings: AppSettings,
    workflow: ShoppingAssistantWorkflow,
    record_spend_fn: Any,
) -> AsyncIterator[bytes]:
    """Run turn in a detached background task so client disconnect never aborts DB/spend/logs."""
    queue: asyncio.Queue[bytes | None] = asyncio.Queue()
    emitted_events: list[str] = []

    def _enqueue_workflow_event(evt: TurnStreamEvent) -> None:
        validator = _STREAM_VALIDATORS.get(evt.event)
        validated: BaseModel | Mapping[str, Any] = (
            validator.model_validate(evt.data) if validator is not None else evt.data
        )
        emitted_events.append(evt.event)
        queue.put_nowait(format_sse_event(evt.event, validated))

    async def _run_turn_task() -> None:
        try:
            turn_result = await workflow.run_turn(
                message=payload.message,
                session_id=session_id,
                default_country=payload.country,
                store_override=payload.store,
                max_budget_override=payload.max_budget,
                language_hint=payload.language,
                request_id=request_id,
                spend_cap_mode=spend_cap_mode,
                spend_cap_reason=spend_cap_reason,
                event_sink=_enqueue_workflow_event,
            )
            await record_spend_fn(turn_result)

            # Fallback synthesis only for mocked workflow subclasses that omit event_sink hooks.
            if not emitted_events:
                queue.put_nowait(
                    format_sse_event(
                        "intent",
                        StreamIntentEvent(
                            action=turn_result.action,
                            status=turn_result.status,
                            intent=turn_result.active_intent,
                            language=payload.language or "en",
                            tier_used=None,
                        ),
                    )
                )
                queue.put_nowait(
                    format_sse_event(
                        "offers",
                        StreamOffersEvent(
                            top_offers=turn_result.top_offers,
                            ranking_result=turn_result.ranking_result,
                            catalog_called=turn_result.telemetry.catalog_called,
                            catalog_cache_hit=turn_result.telemetry.catalog_cache_hit,
                            catalog_source_mode=turn_result.telemetry.catalog_source_mode,
                            cache_layer=turn_result.telemetry.cache_layer,
                        ),
                    )
                )
                queue.put_nowait(
                    format_sse_event(
                        "summary",
                        StreamSummaryEvent(
                            reply=turn_result.reply,
                            action=turn_result.action,
                            status=turn_result.status,
                            used_template_summary=turn_result.telemetry.used_template_summary,
                            degraded_reason=turn_result.telemetry.degraded_reason,
                        ),
                    )
                )

            emit_chat_turn_completed_log(
                endpoint="chat_stream",
                cache_layer=turn_result.telemetry.cache_layer,
                prompt_version=PROMPT_VERSION,
                scoring_version=SCORING_VERSION,
                catalog_version=settings.catalog_version,
                latency_ms=turn_result.telemetry.latency_ms,
                request_id=request_id,
            )
            done_payload = ChatResponse(
                status=turn_result.status,
                reply=turn_result.reply,
                action=turn_result.action,
                active_intent=turn_result.active_intent,
                top_offers=turn_result.top_offers,
                ranking_result=turn_result.ranking_result,
                telemetry=turn_result.telemetry,
                request_id=request_id,
            )
            queue.put_nowait(format_sse_event("done", done_payload))
        except Exception as exc:
            safe_exc = scrub_error_text(f"{type(exc).__name__}: {exc}", settings=settings)
            logger.warning(
                "Chat SSE stream failed mid-turn (request_id=%s): %s",
                request_id,
                safe_exc,
            )
            queue.put_nowait(
                format_sse_event(
                    "error",
                    build_sanitized_stream_error_event(request_id=request_id),
                )
            )
        finally:
            queue.put_nowait(None)

    worker_task = asyncio.create_task(_run_turn_task())
    _BACKGROUND_STREAM_TASKS.add(worker_task)
    worker_task.add_done_callback(_BACKGROUND_STREAM_TASKS.discard)

    while True:
        chunk = await queue.get()
        if chunk is None:
            break
        yield chunk
