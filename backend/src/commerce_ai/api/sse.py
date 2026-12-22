"""UTF-8 Server-Sent Events (SSE) formatting and disconnect-safe turn runner."""

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from typing import Any

import structlog
from pydantic import BaseModel

from commerce_ai.agent.graph import ShoppingAssistantWorkflow
from commerce_ai.api.errors import scrub_error_text
from commerce_ai.api.schemas import (
    ChatRequest,
    ChatResponse,
    ErrorResponse,
    StreamIntentEvent,
    StreamOffersEvent,
    StreamSummaryEvent,
)
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.models import ChatTurnResult, TurnStreamEvent

logger = logging.getLogger(__name__)
_SSE_LOGGER = structlog.get_logger("commerce_ai.api.sse")

_BACKGROUND_STREAM_TASKS: set[asyncio.Task[Any]] = set()
DEFAULT_SSE_HEARTBEAT_INTERVAL_SECONDS: float = 15.0
_FINALIZE_SHIELD_TIMEOUT_SECONDS: float = 2.0
_SSE_HEARTBEAT_FRAME: bytes = b": keep-alive\n\n"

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
    finalize_turn_fn: Callable[[ChatTurnResult], Awaitable[None]],
    record_error_spend_fn: Callable[[BaseException], Awaitable[None]] | None = None,
    heartbeat_interval_seconds: float | None = DEFAULT_SSE_HEARTBEAT_INTERVAL_SECONDS,
) -> AsyncIterator[bytes]:
    """Run turn in a detached background task with heartbeats and disconnect-safe metering."""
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
        turn_result: ChatTurnResult | None = None
        finalized = False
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
            await finalize_turn_fn(turn_result)
            finalized = True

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
        except asyncio.CancelledError as exc:
            if record_error_spend_fn is not None and turn_result is None:
                try:
                    await asyncio.shield(
                        asyncio.wait_for(
                            record_error_spend_fn(exc),
                            timeout=_FINALIZE_SHIELD_TIMEOUT_SECONDS,
                        )
                    )
                except Exception as spend_exc:
                    logger.warning(
                        "Cancelled SSE error-spend metering failed cleanly (request_id=%s): %s",
                        request_id,
                        scrub_error_text(
                            f"{type(spend_exc).__name__}: {spend_exc}", settings=settings
                        ),
                    )
            raise
        except Exception as exc:
            if record_error_spend_fn is not None and not finalized:
                try:
                    await asyncio.shield(
                        asyncio.wait_for(
                            record_error_spend_fn(exc),
                            timeout=_FINALIZE_SHIELD_TIMEOUT_SECONDS,
                        )
                    )
                except Exception as spend_exc:
                    logger.warning(
                        "Mid-stream SSE error-spend metering failed cleanly (request_id=%s): %s",
                        request_id,
                        scrub_error_text(
                            f"{type(spend_exc).__name__}: {spend_exc}", settings=settings
                        ),
                    )
            safe_exc = scrub_error_text(f"{type(exc).__name__}: {exc}", settings=settings)
            safe_error_type = scrub_error_text(type(exc).__name__, settings=settings) or "Exception"
            _SSE_LOGGER.error(
                "sse_stream_error",
                request_id=request_id,
                error_type=safe_error_type,
                reason=safe_exc,
                emitted_events=list(emitted_events),
            )
            queue.put_nowait(
                format_sse_event(
                    "error",
                    build_sanitized_stream_error_event(request_id=request_id),
                )
            )
        finally:
            if turn_result is not None and not finalized:
                try:
                    await asyncio.shield(
                        asyncio.wait_for(
                            finalize_turn_fn(turn_result),
                            timeout=_FINALIZE_SHIELD_TIMEOUT_SECONDS,
                        )
                    )
                except Exception as fin_exc:
                    logger.warning(
                        "Shielded SSE finalize failed cleanly (request_id=%s): %s",
                        request_id,
                        scrub_error_text(f"{type(fin_exc).__name__}: {fin_exc}", settings=settings),
                    )
            queue.put_nowait(None)

    worker_task = asyncio.create_task(_run_turn_task())
    _BACKGROUND_STREAM_TASKS.add(worker_task)
    worker_task.add_done_callback(_BACKGROUND_STREAM_TASKS.discard)

    while True:
        if heartbeat_interval_seconds is not None and heartbeat_interval_seconds > 0.0:
            try:
                chunk = await asyncio.wait_for(
                    queue.get(),
                    timeout=heartbeat_interval_seconds,
                )
            except TimeoutError:
                if worker_task.done() and queue.empty():
                    break
                yield _SSE_HEARTBEAT_FRAME
                continue
        else:
            chunk = await queue.get()
        if chunk is None:
            break
        yield chunk
