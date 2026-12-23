"""Versioned FastAPI REST routes for chat, zero-LLM search, markets, and health."""

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal, cast

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from commerce_ai.agent.graph import ShoppingAssistantWorkflow
from commerce_ai.agent.guardrails import check_input_guardrails
from commerce_ai.agent.prompts import PROMPT_VERSION
from commerce_ai.agent.templates import (
    render_degraded_catalog_message,
    render_off_topic_message,
    render_refused_message,
    render_store_support_message,
)
from commerce_ai.agent.tier0 import (
    is_off_topic_message,
    is_store_support_message,
    normalize_digits_and_arabic,
)
from commerce_ai.api.dependencies import (
    get_catalog_provider,
    get_daily_quota_store,
    get_feedback_store,
    get_optional_circuit_breakers,
    get_optional_feedback_store,
    get_request_id,
    get_session_signer,
    get_settings,
    get_spend_ledger,
    get_telemetry_tracer,
    get_workflow,
)
from commerce_ai.api.errors import _resolve_error_language, scrub_error_text
from commerce_ai.api.feedback import (
    hash_session_id,
    record_session_feedback_with_status,
    safe_bind_request_to_session,
)
from commerce_ai.api.middleware import extract_client_ip
from commerce_ai.api.schemas import (
    ChatRequest,
    ChatResponse,
    ErrorResponse,
    FeedbackRequest,
    FeedbackResponse,
    HealthResponse,
    MarketInfoSchema,
    MarketsResponse,
    MarketStoreSchema,
    SearchRequest,
    SearchResponse,
)
from commerce_ai.api.session_tokens import SessionTokenSigner
from commerce_ai.api.sse import (
    _BACKGROUND_STREAM_TASKS,
    DEFAULT_SSE_HEARTBEAT_INTERVAL_SECONDS,
    stream_chat_turn_sse,
)
from commerce_ai.api.turn_logging import (
    emit_chat_turn_completed_log,
    emit_direct_search_completed_log,
    emit_feedback_recorded_log,
    emit_spend_recorded_log,
)
from commerce_ai.config.markets import MARKET_REGISTRY
from commerce_ai.config.scoring import SCORING_VERSION
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.errors import (
    CacheStoreError,
    CatalogProviderError,
    LLMProviderError,
    SessionStoreError,
)
from commerce_ai.domain.models import (
    CatalogSearchResult,
    CatalogSourceMode,
    ChatTurnResult,
    CostBreakdown,
    CountryCode,
    FeedbackRecord,
    SearchIntent,
    SearchTraceRecord,
    StoreId,
)
from commerce_ai.domain.ports import (
    CacheOnlyCatalogProvider,
    CacheStore,
    CatalogProvider,
    DailyQuotaStore,
    SessionRepository,
    SpendLedger,
    TelemetryTracer,
)
from commerce_ai.domain.pricing import calculate_search_cost, calculate_turn_cost
from commerce_ai.domain.ranking import rank_top_offers
from commerce_ai.domain.resilience import (
    CircuitBreakerRegistry,
    DeadlineBudget,
    bind_deadline_budget,
    reset_deadline_budget,
)
from commerce_ai.domain.telemetry import (
    hash_client_ip_for_settings,
    hash_quota_session_id_for_settings,
    tag_hmac_digest,
)

logger = logging.getLogger(__name__)
router = APIRouter()
_SPEND_RECORD_SHIELD_TIMEOUT_SECONDS = 1.5

_MARKET_DISPLAY_METADATA: dict[CountryCode, dict[str, str]] = {
    CountryCode.EG: {
        "name_en": "Egypt",
        "name_ar": "مصر",
        "currency_label_en": "EGP",
        "currency_label_ar": "جنيه مصري",
    },
    CountryCode.SA: {
        "name_en": "Saudi Arabia",
        "name_ar": "السعودية",
        "currency_label_en": "SAR",
        "currency_label_ar": "ريال سعودي",
    },
    CountryCode.AE: {
        "name_en": "United Arab Emirates",
        "name_ar": "الإمارات",
        "currency_label_en": "AED",
        "currency_label_ar": "درهم إماراتي",
    },
}

_CHAT_RESPONSES: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorResponse, "description": "Invalid or malformed X-Session-Token"},
    422: {"model": ErrorResponse, "description": "Invalid request structure"},
    429: {"model": ErrorResponse, "description": "Per-client rate limit or daily quota exceeded"},
    500: {"model": ErrorResponse, "description": "Unexpected internal error"},
}

_SEARCH_RESPONSES: dict[int | str, dict[str, Any]] = {
    422: {"model": ErrorResponse, "description": "Invalid search parameters"},
    429: {"model": ErrorResponse, "description": "Per-client rate limit or daily quota exceeded"},
    503: {"model": ErrorResponse, "description": "Upstream catalog provider unavailable"},
    500: {"model": ErrorResponse, "description": "Unexpected internal error"},
}

_FEEDBACK_RESPONSES: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorResponse, "description": "Missing, invalid, or expired X-Session-Token"},
    404: {
        "model": ErrorResponse,
        "description": "Feedback target request_id not found for session",
    },
    422: {"model": ErrorResponse, "description": "Invalid feedback request payload"},
    429: {"model": ErrorResponse, "description": "Per-client rate limit exceeded"},
    503: {"model": ErrorResponse, "description": "Feedback binding store unavailable"},
    500: {"model": ErrorResponse, "description": "Unexpected internal error"},
}

_SESSION_DELETE_RESPONSES: dict[int | str, dict[str, Any]] = {
    204: {"description": "Session erased (idempotent)"},
    401: {"model": ErrorResponse, "description": "Missing, invalid, or forged X-Session-Token"},
    429: {"model": ErrorResponse, "description": "Per-client rate limit exceeded"},
    503: {"model": ErrorResponse, "description": "Session storage temporarily unavailable"},
    500: {"model": ErrorResponse, "description": "Unexpected internal error"},
}

_DEFAULT_RESPONSES: dict[int | str, dict[str, Any]] = {
    500: {"model": ErrorResponse, "description": "Unexpected internal error"},
}


def _get_session_repository(request: Request) -> SessionRepository:
    """Return the SessionRepository attached to app.state."""
    repo = getattr(request.app.state, "session_repository", None)
    if repo is None:
        raise RuntimeError("SessionRepository is not initialized on app.state")
    return cast(SessionRepository, repo)


def _error_json_response(
    *,
    status_code: int,
    error_code: str,
    message: str,
    retriable: bool,
    request_id: str,
    extra_headers: dict[str, str] | None = None,
) -> JSONResponse:
    envelope = ErrorResponse(
        error_code=error_code,
        message=message,
        retriable=retriable,
        request_id=request_id,
        details=None,
    )
    headers = {
        "X-Request-ID": request_id,
        "Cache-Control": "no-store",
    }
    if extra_headers:
        headers.update(extra_headers)
    return JSONResponse(
        status_code=status_code,
        content=envelope.model_dump(mode="json"),
        headers=headers,
    )


def _daily_quota_exceeded_response(
    *,
    scope: Literal["session", "ip"],
    language: Literal["ar", "en"],
    retry_after_seconds: int,
    request_id: str,
) -> JSONResponse:
    if scope == "session":
        error_code = "daily_session_quota_exceeded"
        message = (
            "وصلت للحد اليومي من الرسائل، جرّب تاني بكرة."
            if language == "ar"
            else "You have reached the daily message limit. Please try again tomorrow."
        )
    else:
        error_code = "daily_ip_quota_exceeded"
        message = (
            "تم تجاوز الحد اليومي للطلبات من هذا العنوان، جرّب تاني بكرة."
            if language == "ar"
            else "Daily request limit reached for this IP address. Please try again tomorrow."
        )
    return _error_json_response(
        status_code=429,
        error_code=error_code,
        message=message,
        retriable=True,
        request_id=request_id,
        extra_headers={"Retry-After": str(max(1, retry_after_seconds))},
    )


def _get_optional_session_signer(request: Request) -> SessionTokenSigner | None:
    """Return SessionTokenSigner on app.state when present without raising on stub scopes."""
    app = request.scope.get("app")
    app_state = getattr(app, "state", None)
    signer = getattr(app_state, "session_signer", None)
    return signer if isinstance(signer, SessionTokenSigner) else None


def _get_optional_feedback_store_safe(request: Request) -> CacheStore | None:
    """Safely resolve feedback store even when synthetic test Request omits app in scope."""
    if request.scope.get("app") is None:
        return None
    return get_optional_feedback_store(request)


def _get_optional_circuit_breakers_safe(request: Request) -> CircuitBreakerRegistry | None:
    """Safely resolve circuit breakers even when synthetic test Request omits app in scope."""
    if request.scope.get("app") is None:
        return None
    return get_optional_circuit_breakers(request)


def _current_utc_day_key() -> str:
    return datetime.now(UTC).strftime("%Y%m%d")


def _hashed_ip_quota_key(client_ip: str, settings: AppSettings) -> str:
    digest = hash_client_ip_for_settings(
        client_ip,
        settings,
        namespace="quota_ip",
        day_key=_current_utc_day_key(),
    )
    return tag_hmac_digest(digest)


def _hashed_session_quota_key(session_id: str, settings: AppSettings) -> str:
    digest = hash_quota_session_id_for_settings(session_id, settings)
    return tag_hmac_digest(digest)


def _consume_detached_task_exception(
    task: asyncio.Task[Any],
    *,
    label: str,
    request_id: str,
    settings: AppSettings,
) -> None:
    """Consume exceptions on detached tasks after caller disconnect to prevent warnings."""
    if task.cancelled():
        return
    try:
        exc = task.exception()
    except asyncio.CancelledError:
        return
    if exc is not None:
        logger.warning(
            "Detached %s task finished with error after disconnect (request_id=%s): %s",
            label,
            request_id,
            scrub_error_text(f"{type(exc).__name__}: {exc}", settings=settings),
        )


@dataclass(frozen=True, slots=True)
class _AuthorizedChatGate:
    session_id: str
    signed_token: str
    spend_cap_mode: bool
    spend_cap_reason: str | None


async def _authorize_chat_turn(
    *,
    request: Request,
    payload: ChatRequest,
    settings: AppSettings,
    session_signer: SessionTokenSigner,
    daily_quota_store: DailyQuotaStore,
    spend_ledger: SpendLedger,
    request_id: str,
) -> _AuthorizedChatGate | JSONResponse:
    error_language = _resolve_error_language(payload.language, payload.message)
    raw_token = request.headers.get("x-session-token")
    if raw_token is not None:
        verified_sid = session_signer.verify(raw_token)
        if verified_sid is None:
            msg = (
                "جلسة غير صالحة أو منتهية. يرجى بدء محادثة جديدة."
                if error_language == "ar"
                else "Invalid or expired session token. Please start a new session."
            )
            return _error_json_response(
                status_code=401,
                error_code="invalid_session_token",
                message=msg,
                retriable=False,
                request_id=request_id,
            )
        session_id = verified_sid
        signed_token = raw_token
    else:
        session_id, signed_token = session_signer.mint()

    # F-24 & F-85: Check daily session quota BEFORE incrementing IP quota using keyed HMAC keys.
    session_quota = await daily_quota_store.check_and_increment(
        "session",
        _hashed_session_quota_key(session_id, settings),
        limit=settings.daily_session_quota,
    )
    if not session_quota.allowed:
        return _daily_quota_exceeded_response(
            scope="session",
            language=error_language,
            retry_after_seconds=session_quota.retry_after_seconds,
            request_id=request_id,
        )

    client_ip = extract_client_ip(request.scope, trusted_proxies=settings.trusted_proxy_cidrs)
    ip_quota = await daily_quota_store.check_and_increment(
        "ip",
        _hashed_ip_quota_key(client_ip, settings),
        limit=settings.daily_ip_quota,
    )
    if not ip_quota.allowed:
        return _daily_quota_exceeded_response(
            scope="ip",
            language=error_language,
            retry_after_seconds=ip_quota.retry_after_seconds,
            request_id=request_id,
        )

    spend_cap_mode = False
    spend_cap_reason: str | None = None
    if settings.spend_cap_enabled:
        try:
            spend_check = await spend_ledger.check_spend_cap(cap_usd=settings.daily_spend_cap_usd)
        except Exception as exc:
            logger.warning(
                "Spend ledger check_spend_cap failed cleanly (request_id=%s); failing closed: %s",
                request_id,
                scrub_error_text(f"{type(exc).__name__}: {exc}", settings=settings),
            )
            spend_cap_mode = True
            spend_cap_reason = "spend_ledger_unavailable"
        else:
            if spend_check.spend_cap_active:
                spend_cap_mode = True
                spend_cap_reason = spend_check.reason or "spend_cap_exceeded"

    return _AuthorizedChatGate(
        session_id=session_id,
        signed_token=signed_token,
        spend_cap_mode=spend_cap_mode,
        spend_cap_reason=spend_cap_reason,
    )


async def _safe_record_spend(
    *,
    spend_ledger: SpendLedger,
    amount_usd: Decimal,
    request_id: str,
    source: Literal["chat", "chat_stream", "search"],
    settings: AppSettings,
    llm_model: str | None = None,
    cached_input_tokens: int = 0,
    reasoning_tokens: int = 0,
) -> None:
    """Record positive USD spend shielded against cancellation with a short timeout (F-104)."""
    if amount_usd <= Decimal("0"):
        return

    async def _write_spend() -> None:
        await asyncio.wait_for(
            spend_ledger.record_spend(amount_usd),
            timeout=_SPEND_RECORD_SHIELD_TIMEOUT_SECONDS,
        )
        emit_spend_recorded_log(
            request_id=request_id,
            cost_usd=amount_usd,
            source=source,
            llm_model=llm_model,
            cached_input_tokens=cached_input_tokens,
            reasoning_tokens=reasoning_tokens,
            scoring_version=SCORING_VERSION,
            catalog_version=settings.catalog_version,
            settings=settings,
            app_env=settings.app_env,
            release=settings.app_release,
        )

    write_task = asyncio.create_task(_write_spend())
    _BACKGROUND_STREAM_TASKS.add(write_task)
    write_task.add_done_callback(_BACKGROUND_STREAM_TASKS.discard)
    try:
        await asyncio.shield(write_task)
    except asyncio.CancelledError:
        write_task.add_done_callback(
            lambda t: _consume_detached_task_exception(
                t,
                label=f"{source}_spend",
                request_id=request_id,
                settings=settings,
            )
        )
        raise
    except Exception as exc:
        logger.warning(
            "Spend ledger record_spend failed cleanly (source=%s, request_id=%s): %s",
            source,
            request_id,
            scrub_error_text(f"{type(exc).__name__}: {exc}", settings=settings),
        )


async def _record_error_spend_from_exception(
    exc: BaseException,
    *,
    settings: AppSettings,
    spend_ledger: SpendLedger,
    request_id: str,
    source: Literal["chat", "chat_stream", "search"],
) -> None:
    """Meter partial LLM/Serper spend carried by provider exceptions on aborted turns (F-104)."""
    if isinstance(exc, LLMProviderError):
        usages = exc.all_usages()
        if usages:
            cost = calculate_turn_cost(
                usages,
                catalog_called=False,
                catalog_source_mode=None,
                catalog_cache_hit=False,
                serper_cost_per_call_usd=settings.serper_cost_per_call_usd,
            )
            distinct_models = list(
                dict.fromkeys(
                    (usage.model if "/" in usage.model else f"{usage.provider}/{usage.model}")
                    for usage in usages
                    if usage.model
                )
            )
            error_llm_model = (
                distinct_models[0]
                if len(distinct_models) == 1
                else "+".join(distinct_models)
                if distinct_models
                else None
            )
            await _safe_record_spend(
                spend_ledger=spend_ledger,
                amount_usd=cost.total_cost_usd,
                request_id=request_id,
                source=source,
                settings=settings,
                llm_model=error_llm_model,
                cached_input_tokens=sum(usage.cached_input_tokens for usage in usages),
                reasoning_tokens=sum(usage.reasoning_tokens for usage in usages),
            )
    elif isinstance(exc, CatalogProviderError) and exc.billable_credits > 0:
        cost = calculate_search_cost(
            source_mode=CatalogSourceMode.LIVE,
            cache_hit=False,
            serper_cost_per_call_usd=settings.serper_cost_per_call_usd,
            catalog_credits=exc.billable_credits,
        )
        await _safe_record_spend(
            spend_ledger=spend_ledger,
            amount_usd=cost.total_cost_usd,
            request_id=request_id,
            source=source,
            settings=settings,
        )


async def _record_turn_spend(
    turn_result: ChatTurnResult,
    *,
    settings: AppSettings,
    spend_ledger: SpendLedger,
    request_id: str,
    source: Literal["chat", "chat_stream"],
) -> CostBreakdown:
    if turn_result.cost is not None:
        turn_cost = turn_result.cost
    else:
        turn_cost = calculate_turn_cost(
            (),
            catalog_called=turn_result.telemetry.catalog_called,
            catalog_source_mode=turn_result.telemetry.catalog_source_mode,
            catalog_cache_hit=turn_result.telemetry.catalog_cache_hit,
            serper_cost_per_call_usd=settings.serper_cost_per_call_usd,
        )
    await _safe_record_spend(
        spend_ledger=spend_ledger,
        amount_usd=turn_cost.total_cost_usd,
        request_id=request_id,
        source=source,
        settings=settings,
        llm_model=turn_result.llm_model,
        cached_input_tokens=turn_result.tokens_cached_in,
        reasoning_tokens=turn_result.tokens_reasoning,
    )
    return turn_cost


async def _finalize_chat_turn(
    turn_result: ChatTurnResult,
    *,
    endpoint: Literal["chat", "chat_stream"],
    session_id: str,
    request_id: str,
    default_country: CountryCode,
    settings: AppSettings,
    spend_ledger: SpendLedger,
    feedback_store: CacheStore | None,
    circuit_breakers: CircuitBreakerRegistry | None,
) -> None:
    turn_cost = await _record_turn_spend(
        turn_result,
        settings=settings,
        spend_ledger=spend_ledger,
        request_id=request_id,
        source=endpoint,
    )
    await safe_bind_request_to_session(
        store=feedback_store,
        request_id=request_id,
        session_id=session_id,
        settings=settings,
    )
    breaker_states = circuit_breakers.snapshot() if circuit_breakers is not None else {}
    resolved_tier = turn_result.tier_used or (
        "tier0" if turn_result.telemetry.llm_calls == 0 else "tier1"
    )
    resolved_country = (
        turn_result.active_intent.country.value
        if turn_result.active_intent is not None
        else default_country.value
    )
    cache_layer = turn_result.telemetry.cache_layer
    resolved_cache_hit_type: Literal["l1", "l2", "none"] = (
        "l1" if cache_layer == "l1" else "l2" if cache_layer == "l2" else "none"
    )
    emit_chat_turn_completed_log(
        endpoint=endpoint,
        cache_layer=cache_layer,
        cache_hit_type=resolved_cache_hit_type,
        prompt_version=PROMPT_VERSION,
        scoring_version=SCORING_VERSION,
        catalog_version=settings.catalog_version,
        latency_ms=turn_result.telemetry.latency_ms,
        stage_latencies_ms=turn_result.stage_latencies_ms,
        request_id=request_id,
        session_hash=hash_session_id(session_id, settings=settings),
        settings=settings,
        tier=resolved_tier,
        used_rule_intent_fallback=turn_result.telemetry.used_rule_intent_fallback,
        llm_fallback_used=turn_result.llm_fallback_used,
        status=turn_result.status.value,
        action=turn_result.action.value,
        degraded_reason=turn_result.telemetry.degraded_reason,
        scope=turn_result.scope.value if turn_result.scope is not None else None,
        top_offers_count=len(turn_result.top_offers),
        cost_usd=turn_cost.total_cost_usd,
        llm_cost_usd=turn_cost.llm_total_cost_usd,
        catalog_cost_usd=turn_cost.catalog_search_cost_usd,
        llm_calls=turn_result.telemetry.llm_calls,
        tokens_in=turn_result.tokens_in,
        cached_input_tokens=turn_result.tokens_cached_in,
        tokens_out=turn_result.tokens_out,
        reasoning_tokens=turn_result.tokens_reasoning,
        llm_provider=turn_result.llm_provider,
        llm_model=turn_result.llm_model,
        breaker_states=breaker_states,
        country=resolved_country,
        app_env=settings.app_env,
        release=settings.app_release,
    )


@router.post(
    "/api/v1/chat",
    response_model=ChatResponse,
    tags=["chat"],
    summary="Execute one bounded conversational shopping turn",
    responses=_CHAT_RESPONSES,
)
async def chat_turn(
    request: Request,
    response: Response,
    payload: ChatRequest,
    settings: Annotated[AppSettings, Depends(get_settings)],
    workflow: Annotated[ShoppingAssistantWorkflow, Depends(get_workflow)],
    session_signer: Annotated[SessionTokenSigner, Depends(get_session_signer)],
    daily_quota_store: Annotated[DailyQuotaStore, Depends(get_daily_quota_store)],
    spend_ledger: Annotated[SpendLedger, Depends(get_spend_ledger)],
    request_id: Annotated[str, Depends(get_request_id)],
) -> ChatResponse | JSONResponse:
    """Authenticate signed X-Session-Token, enforce quotas/spend cap, and run turn workflow."""
    gate = await _authorize_chat_turn(
        request=request,
        payload=payload,
        settings=settings,
        session_signer=session_signer,
        daily_quota_store=daily_quota_store,
        spend_ledger=spend_ledger,
        request_id=request_id,
    )
    if isinstance(gate, JSONResponse):
        return gate

    feedback_store = get_optional_feedback_store(request)
    circuit_breakers = get_optional_circuit_breakers(request)

    async def _run_and_finalize_chat() -> ChatTurnResult:
        turn_res: ChatTurnResult | None = None
        finalized = False
        try:
            turn_res = await workflow.run_turn(
                message=payload.message,
                session_id=gate.session_id,
                default_country=payload.country,
                store_override=payload.store,
                max_budget_override=payload.max_budget,
                language_hint=payload.language,
                request_id=request_id,
                spend_cap_mode=gate.spend_cap_mode,
                spend_cap_reason=gate.spend_cap_reason,
            )
            await _finalize_chat_turn(
                turn_res,
                endpoint="chat",
                session_id=gate.session_id,
                request_id=request_id,
                default_country=payload.country,
                settings=settings,
                spend_ledger=spend_ledger,
                feedback_store=feedback_store,
                circuit_breakers=circuit_breakers,
            )
            finalized = True
            return turn_res
        except Exception as exc:
            if not finalized:
                await _record_error_spend_from_exception(
                    exc,
                    settings=settings,
                    spend_ledger=spend_ledger,
                    request_id=request_id,
                    source="chat",
                )
            raise
        finally:
            if turn_res is not None and not finalized:
                try:
                    await asyncio.shield(
                        asyncio.wait_for(
                            _finalize_chat_turn(
                                turn_res,
                                endpoint="chat",
                                session_id=gate.session_id,
                                request_id=request_id,
                                default_country=payload.country,
                                settings=settings,
                                spend_ledger=spend_ledger,
                                feedback_store=feedback_store,
                                circuit_breakers=circuit_breakers,
                            ),
                            timeout=_SPEND_RECORD_SHIELD_TIMEOUT_SECONDS + 0.5,
                        )
                    )
                except Exception as fin_exc:
                    logger.warning(
                        "Shielded REST chat finalize failed cleanly (request_id=%s): %s",
                        request_id,
                        scrub_error_text(f"{type(fin_exc).__name__}: {fin_exc}", settings=settings),
                    )

    # F-104: Shield bounded turn execution so client disconnect never drops LLM/Serper spend.
    turn_task = asyncio.create_task(_run_and_finalize_chat())
    _BACKGROUND_STREAM_TASKS.add(turn_task)
    turn_task.add_done_callback(_BACKGROUND_STREAM_TASKS.discard)
    try:
        turn_result = await asyncio.shield(turn_task)
    except asyncio.CancelledError:
        turn_task.add_done_callback(
            lambda t: _consume_detached_task_exception(
                t,
                label="chat_turn",
                request_id=request_id,
                settings=settings,
            )
        )
        raise

    response.headers["X-Session-Token"] = gate.signed_token
    response.headers["Cache-Control"] = "no-store"
    if gate.spend_cap_mode:
        response.headers["X-Degraded-Mode"] = "spend_cap"

    return ChatResponse(
        status=turn_result.status,
        reply=turn_result.reply,
        action=turn_result.action,
        active_intent=turn_result.active_intent,
        top_offers=turn_result.top_offers,
        ranking_result=turn_result.ranking_result,
        telemetry=turn_result.telemetry,
        request_id=request_id,
    )


@router.post(
    "/api/v1/chat/stream",
    tags=["chat"],
    summary="Execute one bounded conversational shopping turn over Server-Sent Events",
    responses={
        **_CHAT_RESPONSES,
        200: {"content": {"text/event-stream": {}}, "description": "UTF-8 SSE stream"},
    },
)
async def chat_turn_stream(
    request: Request,
    payload: ChatRequest,
    settings: Annotated[AppSettings, Depends(get_settings)],
    workflow: Annotated[ShoppingAssistantWorkflow, Depends(get_workflow)],
    session_signer: Annotated[SessionTokenSigner, Depends(get_session_signer)],
    daily_quota_store: Annotated[DailyQuotaStore, Depends(get_daily_quota_store)],
    spend_ledger: Annotated[SpendLedger, Depends(get_spend_ledger)],
    request_id: Annotated[str, Depends(get_request_id)],
) -> Response:
    """Apply the identical chat gate, then stream intent -> offers -> summary -> done SSE."""
    gate = await _authorize_chat_turn(
        request=request,
        payload=payload,
        settings=settings,
        session_signer=session_signer,
        daily_quota_store=daily_quota_store,
        spend_ledger=spend_ledger,
        request_id=request_id,
    )
    if isinstance(gate, JSONResponse):
        return gate

    headers: dict[str, str] = {
        "X-Session-Token": gate.signed_token,
        "X-Request-ID": request_id,
        "Cache-Control": "no-cache, no-store, no-transform",
        "X-Accel-Buffering": "no",
    }
    if gate.spend_cap_mode:
        headers["X-Degraded-Mode"] = "spend_cap"

    feedback_store = get_optional_feedback_store(request)
    circuit_breakers = get_optional_circuit_breakers(request)

    async def _finalize_once(turn_result: ChatTurnResult) -> None:
        await _finalize_chat_turn(
            turn_result,
            endpoint="chat_stream",
            session_id=gate.session_id,
            request_id=request_id,
            default_country=payload.country,
            settings=settings,
            spend_ledger=spend_ledger,
            feedback_store=feedback_store,
            circuit_breakers=circuit_breakers,
        )

    async def _record_stream_error_spend(exc: BaseException) -> None:
        await _record_error_spend_from_exception(
            exc,
            settings=settings,
            spend_ledger=spend_ledger,
            request_id=request_id,
            source="chat_stream",
        )

    heartbeat_interval = getattr(
        request.app.state,
        "_sse_heartbeat_interval_seconds",
        DEFAULT_SSE_HEARTBEAT_INTERVAL_SECONDS,
    )
    stream_iter = stream_chat_turn_sse(
        payload=payload,
        session_id=gate.session_id,
        request_id=request_id,
        spend_cap_mode=gate.spend_cap_mode,
        spend_cap_reason=gate.spend_cap_reason,
        settings=settings,
        workflow=workflow,
        finalize_turn_fn=_finalize_once,
        record_error_spend_fn=_record_stream_error_spend,
        heartbeat_interval_seconds=heartbeat_interval,
    )
    return StreamingResponse(
        stream_iter,
        media_type="text/event-stream; charset=utf-8",
        headers=headers,
    )


@router.post(
    "/api/v1/search",
    response_model=SearchResponse,
    tags=["search"],
    summary="Execute direct zero-LLM deterministic Top-3 catalog search",
    responses=_SEARCH_RESPONSES,
)
async def direct_search(
    request: Request,
    response: Response,
    payload: SearchRequest,
    settings: Annotated[AppSettings, Depends(get_settings)],
    catalog_provider: Annotated[CatalogProvider, Depends(get_catalog_provider)],
    telemetry_tracer: Annotated[TelemetryTracer, Depends(get_telemetry_tracer)],
    daily_quota_store: Annotated[DailyQuotaStore, Depends(get_daily_quota_store)],
    spend_ledger: Annotated[SpendLedger, Depends(get_spend_ledger)],
    request_id: Annotated[str, Depends(get_request_id)],
) -> SearchResponse | JSONResponse:
    """Search regional Noon/Amazon offers and rank Top-3 deterministically with 0 LLM calls."""
    started = time.perf_counter()
    budget_token = bind_deadline_budget(DeadlineBudget(settings.request_deadline_seconds))
    try:
        # F-03: Enforce input guardrails on query & exclude_keywords BEFORE quota/cache/Serper/logs.
        guard_max_chars = min(500, settings.guardrail_max_chars)
        query_guard = check_input_guardrails(payload.query, max_chars=guard_max_chars)
        if not query_guard.allowed:
            return _error_json_response(
                status_code=422,
                error_code="guardrail_blocked",
                message=render_refused_message(
                    language=payload.language,
                    reason_code=query_guard.reason_code,
                ),
                retriable=False,
                request_id=request_id,
            )

        raw_exclude_keywords = getattr(payload, "exclude_keywords", ()) or ()
        sanitized_exclude_keywords: list[str] = []
        for raw_kw in raw_exclude_keywords:
            kw_guard = check_input_guardrails(str(raw_kw), max_chars=guard_max_chars)
            if not kw_guard.allowed:
                return _error_json_response(
                    status_code=422,
                    error_code="guardrail_blocked",
                    message=render_refused_message(
                        language=payload.language,
                        reason_code=kw_guard.reason_code,
                    ),
                    retriable=False,
                    request_id=request_id,
                )
            sanitized_exclude_keywords.append(kw_guard.sanitized_message)

        # F-44: Reject store-support and out-of-scope queries BEFORE spending IP/Serper quota.
        folded_query = normalize_digits_and_arabic(query_guard.sanitized_message).strip()
        if is_store_support_message(folded_query):
            return _error_json_response(
                status_code=422,
                error_code="store_support_redirect",
                message=render_store_support_message(language=payload.language),
                retriable=False,
                request_id=request_id,
            )
        if is_off_topic_message(folded_query):
            return _error_json_response(
                status_code=422,
                error_code="out_of_scope",
                message=render_off_topic_message(language=payload.language),
                retriable=False,
                request_id=request_id,
            )

        client_ip = extract_client_ip(request.scope, trusted_proxies=settings.trusted_proxy_cidrs)
        ip_quota = await daily_quota_store.check_and_increment(
            "ip",
            _hashed_ip_quota_key(client_ip, settings),
            limit=settings.daily_ip_quota,
        )
        if not ip_quota.allowed:
            return _daily_quota_exceeded_response(
                scope="ip",
                language=payload.language,
                retry_after_seconds=ip_quota.retry_after_seconds,
                request_id=request_id,
            )

        intent = SearchIntent(
            query=query_guard.sanitized_message,
            country=payload.country,
            store=payload.store,
            max_budget=payload.max_budget,
            min_rating=payload.min_rating,
            exclude_keywords=tuple(sanitized_exclude_keywords),
            include_accessories=payload.include_accessories,
            language=payload.language,
        )

        spend_cap_mode = False
        if settings.spend_cap_enabled:
            try:
                spend_check = await spend_ledger.check_spend_cap(
                    cap_usd=settings.daily_spend_cap_usd
                )
            except Exception as exc:
                logger.warning(
                    "Spend ledger check_spend_cap failed cleanly on search (request_id=%s); "
                    "failing closed: %s",
                    request_id,
                    scrub_error_text(f"{type(exc).__name__}: {exc}", settings=settings),
                )
                spend_cap_mode = True
            else:
                spend_cap_mode = spend_check.spend_cap_active

        search_cost: CostBreakdown
        catalog_started = time.perf_counter()
        if spend_cap_mode:
            cached_result = (
                await catalog_provider.get_cached_offers(intent)
                if isinstance(catalog_provider, CacheOnlyCatalogProvider)
                else None
            )
            if cached_result is None:
                miss_msg = (
                    "تم الوصول إلى الحد اليومي للبحث المباشر حالياً ولا تتوفر نتائج مخزنة مطابقة."
                    if payload.language == "ar"
                    else "Daily live-search budget cap reached and no cached results are available."
                )
                return _error_json_response(
                    status_code=503,
                    error_code="spend_cap_cache_miss",
                    message=miss_msg,
                    retriable=True,
                    request_id=request_id,
                    extra_headers={"X-Degraded-Mode": "spend_cap"},
                )
            catalog_result = cached_result
            search_cost = calculate_search_cost(
                source_mode=catalog_result.source_mode,
                cache_hit=catalog_result.cache_hit,
                serper_cost_per_call_usd=settings.serper_cost_per_call_usd,
                catalog_credits=catalog_result.billable_credits,
            )
            response.headers["X-Degraded-Mode"] = "spend_cap"
        else:
            # F-104: Shield in-flight catalog fetch & spend metering so client disconnect never
            # discards Serper credits.
            async def _fetch_and_meter_search() -> tuple[CatalogSearchResult, CostBreakdown]:
                try:
                    fetched = await catalog_provider.search_offers(intent)
                except CatalogProviderError as exc:
                    if exc.billable_credits > 0:
                        failed_search_cost = calculate_search_cost(
                            source_mode=CatalogSourceMode.LIVE,
                            cache_hit=False,
                            serper_cost_per_call_usd=settings.serper_cost_per_call_usd,
                            catalog_credits=exc.billable_credits,
                        )
                        await _safe_record_spend(
                            spend_ledger=spend_ledger,
                            amount_usd=failed_search_cost.total_cost_usd,
                            request_id=request_id,
                            source="search",
                            settings=settings,
                        )
                    raise
                computed_cost = calculate_search_cost(
                    source_mode=fetched.source_mode,
                    cache_hit=fetched.cache_hit,
                    serper_cost_per_call_usd=settings.serper_cost_per_call_usd,
                    catalog_credits=fetched.billable_credits,
                )
                await _safe_record_spend(
                    spend_ledger=spend_ledger,
                    amount_usd=computed_cost.total_cost_usd,
                    request_id=request_id,
                    source="search",
                    settings=settings,
                )
                return fetched, computed_cost

            search_task = asyncio.create_task(_fetch_and_meter_search())
            _BACKGROUND_STREAM_TASKS.add(search_task)
            search_task.add_done_callback(_BACKGROUND_STREAM_TASKS.discard)
            try:
                catalog_result, search_cost = await asyncio.shield(search_task)
            except asyncio.CancelledError:
                search_task.add_done_callback(
                    lambda t: _consume_detached_task_exception(
                        t,
                        label="direct_search",
                        request_id=request_id,
                        settings=settings,
                    )
                )
                raise
            except CatalogProviderError as exc:
                safe_reason = scrub_error_text(exc.reason or str(exc), settings=settings)
                logger.warning(
                    "Direct search catalog provider unavailable (provider=%s, request_id=%s): %s",
                    exc.provider,
                    request_id,
                    safe_reason,
                )
                return _error_json_response(
                    status_code=503,
                    error_code="catalog_unavailable",
                    message=render_degraded_catalog_message(
                        language=payload.language,
                        retriable=exc.retriable,
                    ),
                    retriable=exc.retriable,
                    request_id=request_id,
                )

        catalog_ms = round(max(0.0, (time.perf_counter() - catalog_started) * 1000.0), 3)
        ranking_started = time.perf_counter()
        ranking_result = rank_top_offers(
            catalog_result.offers,
            intent,
            config=settings.scoring,
        )
        ranking_ms = round(max(0.0, (time.perf_counter() - ranking_started) * 1000.0), 3)
        search_stage_latencies_ms = {
            "catalog": catalog_ms,
            "ranking": ranking_ms,
        }
        latency_ms = round(max(0.0, (time.perf_counter() - started) * 1000.0), 3)

        # F-89: Bind Direct Search request_id to authenticated session for thumbs feedback parity.
        raw_session_token = request.headers.get("x-session-token")
        if raw_session_token is not None:
            signer = _get_optional_session_signer(request)
            verified_search_sid = signer.verify(raw_session_token) if signer is not None else None
            if verified_search_sid is not None:
                await safe_bind_request_to_session(
                    store=_get_optional_feedback_store_safe(request),
                    request_id=request_id,
                    session_id=verified_search_sid,
                    settings=settings,
                )

        circuit_breakers = _get_optional_circuit_breakers_safe(request)
        breaker_states: dict[str, str] = (
            {str(name): str(state) for name, state in circuit_breakers.snapshot().items()}
            if circuit_breakers is not None
            else {}
        )
        search_trace = SearchTraceRecord(
            request_id=request_id,
            intent=intent,
            source_mode=catalog_result.source_mode,
            cache_hit=catalog_result.cache_hit,
            total_candidates=ranking_result.total_candidates,
            returned_offers_count=len(ranking_result.ranked_offers),
            filtered_accessories_count=ranking_result.filtered_accessories_count,
            filtered_outliers_count=ranking_result.filtered_outliers_count,
            degraded_fewer_than_k=ranking_result.degraded_fewer_than_k,
            scoring_version=SCORING_VERSION,
            catalog_version=settings.catalog_version,
            breaker_states=breaker_states,
            stage_latencies_ms=search_stage_latencies_ms,
            app_env=settings.app_env,
            app_release=settings.app_release,
            latency_ms=latency_ms,
            cost=search_cost,
        )
        try:
            await telemetry_tracer.record_direct_search(search_trace)
        except Exception as exc:
            logger.warning(
                "Telemetry tracer failed cleanly during direct search: %s",
                scrub_error_text(f"{type(exc).__name__}: {exc}", settings=settings),
            )
        emit_direct_search_completed_log(
            request_id=request_id,
            country=intent.country.value,
            store=intent.store.value,
            language=intent.language,
            source_mode=catalog_result.source_mode.value,
            cache_hit=catalog_result.cache_hit,
            total_candidates=ranking_result.total_candidates,
            returned_offers_count=len(ranking_result.ranked_offers),
            filtered_accessories_count=ranking_result.filtered_accessories_count,
            filtered_outliers_count=ranking_result.filtered_outliers_count,
            degraded_fewer_than_k=ranking_result.degraded_fewer_than_k,
            latency_ms=latency_ms,
            cost_usd=search_cost.total_cost_usd,
            scoring_version=SCORING_VERSION,
            catalog_version=settings.catalog_version,
            stage_latencies_ms=search_stage_latencies_ms,
            breaker_states=breaker_states,
            settings=settings,
            app_env=settings.app_env,
            release=settings.app_release,
        )
        response.headers["Cache-Control"] = "no-store"
        return SearchResponse(
            intent=intent,
            ranking_result=ranking_result,
            source_mode=catalog_result.source_mode,
            cache_hit=catalog_result.cache_hit,
            latency_ms=latency_ms,
            request_id=request_id,
        )
    finally:
        reset_deadline_budget(budget_token)


@router.post(
    "/api/v1/feedback",
    response_model=FeedbackResponse,
    tags=["feedback"],
    summary="Record thumbs-up or thumbs-down feedback for a session-owned turn",
    responses=_FEEDBACK_RESPONSES,
)
async def submit_feedback(
    request: Request,
    payload: FeedbackRequest,
    settings: Annotated[AppSettings, Depends(get_settings)],
    session_signer: Annotated[SessionTokenSigner, Depends(get_session_signer)],
    feedback_store: Annotated[CacheStore, Depends(get_feedback_store)],
    telemetry_tracer: Annotated[TelemetryTracer, Depends(get_telemetry_tracer)],
    request_id: Annotated[str, Depends(get_request_id)],
) -> FeedbackResponse | JSONResponse:
    """Authenticate signed X-Session-Token, verify request ownership, and record feedback."""
    error_language = _resolve_error_language(payload.language)
    raw_token = request.headers.get("x-session-token")
    verified_sid = session_signer.verify(raw_token) if raw_token is not None else None
    if verified_sid is None:
        msg = (
            "جلسة غير صالحة أو منتهية. يرجى بدء محادثة جديدة."
            if error_language == "ar"
            else "Invalid or expired session token. Please start a new session."
        )
        return _error_json_response(
            status_code=401,
            error_code="invalid_session_token",
            message=msg,
            retriable=False,
            request_id=request_id,
        )

    try:
        outcome = await record_session_feedback_with_status(
            store=feedback_store,
            request_id=payload.request_id,
            session_id=verified_sid,
            rating=payload.rating,
            ttl_seconds=settings.feedback_binding_ttl_seconds,
            key_prefix=settings.feedback_key_prefix,
            settings=settings,
        )
    except CacheStoreError as exc:
        logger.warning(
            "Feedback binding store unavailable: %s",
            scrub_error_text(f"{type(exc).__name__}: {exc}", settings=settings),
        )
        unavailable_msg = (
            "خدمة تسجيل التقييم غير متاحة مؤقتاً. يرجى المحاولة لاحقاً."
            if error_language == "ar"
            else "Feedback service is temporarily unavailable. Please try again shortly."
        )
        return _error_json_response(
            status_code=503,
            error_code="feedback_unavailable",
            message=unavailable_msg,
            retriable=True,
            request_id=request_id,
        )

    if outcome == "not_found":
        not_found_msg = (
            "تعذّر العثور على الرد المطلوب لتقييمه."
            if error_language == "ar"
            else "Feedback target request was not found for this session."
        )
        return _error_json_response(
            status_code=404,
            error_code="feedback_target_not_found",
            message=not_found_msg,
            retriable=False,
            request_id=request_id,
        )

    # F-20: Deduplicate repeated identical votes without re-emitting Langfuse/CloudWatch counters.
    if outcome == "unchanged":
        return FeedbackResponse(
            request_id=payload.request_id,
            rating=payload.rating,
            status="recorded",
        )

    session_hash = hash_session_id(verified_sid, settings=settings)
    record = FeedbackRecord(
        request_id=payload.request_id,
        session_hash=session_hash,
        rating=payload.rating,
    )
    try:
        await telemetry_tracer.record_feedback(record)
    except Exception as exc:
        logger.warning(
            "Telemetry tracer failed cleanly during feedback submission: %s",
            scrub_error_text(f"{type(exc).__name__}: {exc}", settings=settings),
        )

    emit_feedback_recorded_log(
        request_id=payload.request_id,
        session_hash=session_hash,
        rating=payload.rating.value,
        settings=settings,
        app_env=settings.app_env,
        release=settings.app_release,
    )
    return FeedbackResponse(
        request_id=payload.request_id,
        rating=payload.rating,
        status="recorded",
    )


@router.delete(
    "/api/v1/session",
    status_code=204,
    tags=["chat"],
    summary="Delete persisted session state for the authenticated session",
    responses=_SESSION_DELETE_RESPONSES,
)
async def delete_session(
    request: Request,
    settings: Annotated[AppSettings, Depends(get_settings)],
    session_signer: Annotated[SessionTokenSigner, Depends(get_session_signer)],
    session_repository: Annotated[SessionRepository, Depends(_get_session_repository)],
    request_id: Annotated[str, Depends(get_request_id)],
) -> Response:
    """Authenticate X-Session-Token and idempotently delete persisted session state."""
    accept_lang = (request.headers.get("accept-language") or "").strip().lower()
    error_language: Literal["ar", "en"] = "en" if accept_lang.startswith("en") else "ar"

    raw_token = request.headers.get("x-session-token")
    verified_sid = session_signer.verify(raw_token) if raw_token is not None else None
    if verified_sid is None:
        msg = (
            "جلسة غير صالحة أو منتهية. يرجى بدء محادثة جديدة."
            if error_language == "ar"
            else "Invalid or expired session token. Please start a new session."
        )
        return _error_json_response(
            status_code=401,
            error_code="invalid_session_token",
            message=msg,
            retriable=False,
            request_id=request_id,
        )

    try:
        await session_repository.delete_session(verified_sid)
    except SessionStoreError as exc:
        safe_exc = scrub_error_text(f"{type(exc).__name__}: {exc}", settings=settings)
        if verified_sid in safe_exc:
            safe_exc = safe_exc.replace(
                verified_sid,
                f"session_hash={hash_session_id(verified_sid, settings=settings)}",
            )
        logger.warning(
            "Session deletion failed cleanly (request_id=%s): %s",
            request_id,
            safe_exc,
        )
        unavailable_msg = (
            "تعذّر مسح بيانات الجلسة مؤقتاً. يرجى المحاولة لاحقاً."
            if error_language == "ar"
            else "Session storage is temporarily unavailable. Please try again shortly."
        )
        return _error_json_response(
            status_code=503,
            error_code="session_store_unavailable",
            message=unavailable_msg,
            retriable=True,
            request_id=request_id,
        )

    return Response(
        status_code=204,
        headers={
            "X-Request-ID": request_id,
            "Cache-Control": "no-store",
        },
    )


@router.get(
    "/api/v1/markets",
    response_model=MarketsResponse,
    tags=["markets"],
    summary="List supported regional markets, currencies, and stores",
    responses=_DEFAULT_RESPONSES,
)
async def list_markets(
    request_id: Annotated[str, Depends(get_request_id)],
) -> MarketsResponse:
    """Return bilingual market metadata dynamically populated from MARKET_REGISTRY."""
    markets: list[MarketInfoSchema] = []
    for country in CountryCode:
        config = MARKET_REGISTRY[country]
        labels = _MARKET_DISPLAY_METADATA[country]
        stores = [
            MarketStoreSchema(
                store_id=StoreId.NOON,
                label_en="Noon",
                label_ar="نون",
                primary_domain=config.noon_host,
            ),
            MarketStoreSchema(
                store_id=StoreId.AMAZON,
                label_en="Amazon",
                label_ar="أمازون",
                primary_domain=config.amazon_domains[0],
            ),
        ]
        markets.append(
            MarketInfoSchema(
                country=config.country,
                currency=config.currency,
                name_en=labels["name_en"],
                name_ar=labels["name_ar"],
                currency_label_en=labels["currency_label_en"],
                currency_label_ar=labels["currency_label_ar"],
                serper_gl=config.serper_gl,
                stores=stores,
            )
        )
    return MarketsResponse(markets=markets, request_id=request_id)


@dataclass(frozen=True, slots=True)
class _ReadinessSnapshot:
    fatal: bool
    status: Literal["ok", "degraded", "unready"]
    version: str
    app_env: str
    catalog_mode: str
    llm_mode: str
    cache_backend: str
    session_backend: str
    components: dict[str, Literal["ok", "degraded"]]
    circuit_breakers: dict[str, str]


def _resolve_release_version(request: Request) -> str:
    raw_settings = getattr(request.app.state, "settings", None)
    if isinstance(raw_settings, AppSettings):
        return raw_settings.app_release
    return "0.1.0-rc3"


def _collect_readiness_snapshot(request: Request) -> _ReadinessSnapshot:
    """Inspect runtime dependency states without performing external network I/O."""
    raw_settings = getattr(request.app.state, "settings", None)
    if not isinstance(raw_settings, AppSettings):
        return _ReadinessSnapshot(
            fatal=True,
            status="unready",
            version="0.1.0-rc3",
            app_env="unknown",
            catalog_mode="unknown",
            llm_mode="unknown",
            cache_backend="unknown",
            session_backend="unknown",
            components={},
            circuit_breakers={},
        )

    startup_failed = bool(getattr(request.app.state, "startup_failed", False))
    repo = getattr(request.app.state, "session_repository", None)
    session_signer = getattr(request.app.state, "session_signer", None)
    quota_store = getattr(request.app.state, "daily_quota_store", None)
    spend_ledger = getattr(request.app.state, "spend_ledger", None)
    if (
        startup_failed
        or repo is None
        or session_signer is None
        or quota_store is None
        or spend_ledger is None
    ):
        return _ReadinessSnapshot(
            fatal=True,
            status="unready",
            version=raw_settings.app_release,
            app_env=raw_settings.app_env,
            catalog_mode=raw_settings.catalog_mode,
            llm_mode=raw_settings.llm_mode,
            cache_backend=str(getattr(request.app.state, "cache_backend", "unknown")),
            session_backend=str(getattr(request.app.state, "session_backend", "unknown")),
            components={},
            circuit_breakers={},
        )

    cache_backend = str(getattr(request.app.state, "cache_backend", "custom"))
    cache_store = getattr(request.app.state, "cache_store", None)
    cache_store_is_redis = type(cache_store).__name__ == "RedisCacheStore"
    if cache_store is not None and hasattr(cache_store, "is_degraded"):
        cache_degraded = bool(getattr(cache_store, "is_degraded", False)) or bool(
            getattr(cache_store, "is_circuit_open", False)
        )
    else:
        cache_degraded = bool(getattr(request.app.state, "cache_degraded", False)) or bool(
            getattr(cache_store, "is_circuit_open", False)
        )
    if cache_store_is_redis:
        cache_backend = "memory" if cache_degraded else "redis"

    if hasattr(repo, "backend_name") and hasattr(repo, "is_degraded"):
        session_backend = str(repo.backend_name)
        session_degraded = bool(repo.is_degraded)
    else:
        session_backend = str(getattr(request.app.state, "session_backend", "custom"))
        session_degraded = bool(getattr(request.app.state, "session_degraded", False))

    limiter = getattr(request.app.state, "rate_limiter", None)
    if limiter is not None and hasattr(limiter, "is_degraded"):
        rate_limiter_degraded = bool(getattr(limiter, "is_degraded", False)) or bool(
            getattr(limiter, "is_circuit_open", False)
        )
    else:
        rate_limiter_degraded = bool(
            getattr(request.app.state, "rate_limiter_degraded", False)
        ) or bool(getattr(limiter, "is_circuit_open", False))

    quota_degraded = bool(getattr(quota_store, "is_degraded", False)) or bool(
        getattr(quota_store, "is_circuit_open", False)
    )

    spend_ledger_degraded = (
        type(spend_ledger).__name__ == "FailClosedSpendLedger"
        or bool(getattr(spend_ledger, "is_degraded", False))
        or bool(getattr(spend_ledger, "is_circuit_open", False))
        or bool(getattr(spend_ledger, "is_fail_closed", False))
        or bool(getattr(spend_ledger, "_pending_unrecorded_micro_by_day", None))
    )

    breakers = get_optional_circuit_breakers(request)
    breaker_states = (
        {str(name): str(state) for name, state in breakers.snapshot().items()}
        if breakers is not None
        else {}
    )
    breakers_degraded = any(state != "closed" for state in breaker_states.values())

    components: dict[str, Literal["ok", "degraded"]] = {
        "cache": "degraded" if cache_degraded else "ok",
        "session": "degraded" if session_degraded else "ok",
        "rate_limiter": "degraded" if rate_limiter_degraded else "ok",
        "daily_quota": "degraded" if quota_degraded else "ok",
        "spend_ledger": "degraded" if spend_ledger_degraded else "ok",
        "circuit_breakers": "degraded" if breakers_degraded else "ok",
    }
    any_degraded = any(value == "degraded" for value in components.values())
    status: Literal["ok", "degraded"] = "degraded" if any_degraded else "ok"
    return _ReadinessSnapshot(
        fatal=False,
        status=status,
        version=raw_settings.app_release,
        app_env=raw_settings.app_env,
        catalog_mode=raw_settings.catalog_mode,
        llm_mode=raw_settings.llm_mode,
        cache_backend=cache_backend,
        session_backend=session_backend,
        components=components,
        circuit_breakers=breaker_states,
    )


@router.get(
    "/livez",
    tags=["system"],
    summary="Process liveness probe with zero external dependencies",
    responses=_DEFAULT_RESPONSES,
)
async def liveness_probe(request: Request, response: Response) -> dict[str, str]:
    """Always return HTTP 200 when the event loop is alive without inspecting external deps."""
    response.headers["Cache-Control"] = "no-store"
    return {"status": "ok", "version": _resolve_release_version(request)}


@router.head(
    "/livez",
    tags=["system"],
    summary="HEAD process liveness probe with zero external dependencies",
    responses=_DEFAULT_RESPONSES,
)
async def liveness_probe_head() -> Response:
    """Return HTTP 200 with empty body and no-store caching for container liveness probes."""
    return Response(status_code=200, headers={"Cache-Control": "no-store"})


@router.get(
    "/readyz",
    tags=["system"],
    summary="Operational readiness probe reporting graceful degradation without crash-looping",
    responses={
        **_DEFAULT_RESPONSES,
        503: {"description": "Fatal startup or configuration failure"},
    },
)
async def readiness_probe(request: Request) -> JSONResponse:
    """Return 200 (ok/degraded) preserving INV-08, or 503 strictly on fatal startup failure."""
    snap = _collect_readiness_snapshot(request)
    headers = {"Cache-Control": "no-store"}
    if snap.fatal:
        return JSONResponse(
            status_code=503,
            content={"status": "unready", "version": snap.version},
            headers=headers,
        )
    if snap.app_env == "production":
        payload: dict[str, Any] = {
            "status": snap.status,
            "version": snap.version,
            "components": snap.components,
        }
    else:
        payload = {
            "status": snap.status,
            "version": snap.version,
            "app_env": snap.app_env,
            "catalog_mode": snap.catalog_mode,
            "llm_mode": snap.llm_mode,
            "cache_backend": snap.cache_backend,
            "session_backend": snap.session_backend,
            "components": snap.components,
            "circuit_breakers": snap.circuit_breakers,
        }
    return JSONResponse(status_code=200, content=payload, headers=headers)


@router.head(
    "/readyz",
    tags=["system"],
    summary="HEAD operational readiness probe",
    responses={
        **_DEFAULT_RESPONSES,
        503: {"description": "Fatal startup or configuration failure"},
    },
)
async def readiness_probe_head(request: Request) -> Response:
    """Return 200 (ok/degraded) or 503 (fatal startup failure) with empty body and no-store."""
    snap = _collect_readiness_snapshot(request)
    return Response(
        status_code=503 if snap.fatal else 200,
        headers={"Cache-Control": "no-store"},
    )


@router.get(
    "/health",
    response_model=HealthResponse,
    tags=["system"],
    summary="Report non-sensitive service health and backend degradation status",
    responses=_DEFAULT_RESPONSES,
)
async def health_check(
    request: Request,
    response: Response,
    settings: Annotated[AppSettings, Depends(get_settings)],
) -> HealthResponse | JSONResponse:
    """Expose secret-free operational modes in dev/staging and redacted status in production."""
    snap = _collect_readiness_snapshot(request)
    status: Literal["ok", "degraded"] = "ok" if snap.status == "ok" else "degraded"
    response.headers["Cache-Control"] = "no-store"
    if settings.app_env == "production":
        return JSONResponse(
            status_code=200,
            content={"status": status, "version": settings.app_release},
            headers={"Cache-Control": "no-store"},
        )
    return HealthResponse(
        status=status,
        app_env=settings.app_env,
        catalog_mode=settings.catalog_mode,
        llm_mode=settings.llm_mode,
        cache_backend=snap.cache_backend,
        session_backend=snap.session_backend,
        version=settings.app_release,
    )


@router.head(
    "/health",
    tags=["system"],
    summary="HEAD backward-compatible health probe",
    responses=_DEFAULT_RESPONSES,
)
async def health_check_head() -> Response:
    """Return HTTP 200 with empty body and no-store caching for backward-compatible probes."""
    return Response(status_code=200, headers={"Cache-Control": "no-store"})
