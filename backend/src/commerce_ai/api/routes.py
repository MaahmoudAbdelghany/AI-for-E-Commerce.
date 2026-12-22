"""Versioned FastAPI REST routes for chat, zero-LLM search, markets, and health."""

import logging
import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Any, Literal, cast

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from commerce_ai.agent.graph import ShoppingAssistantWorkflow
from commerce_ai.agent.prompts import PROMPT_VERSION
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
from commerce_ai.api.errors import scrub_error_text
from commerce_ai.api.feedback import (
    hash_session_id,
    record_session_feedback,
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
from commerce_ai.api.sse import stream_chat_turn_sse
from commerce_ai.api.turn_logging import (
    emit_chat_turn_completed_log,
    emit_feedback_recorded_log,
    emit_spend_recorded_log,
)
from commerce_ai.config.markets import MARKET_REGISTRY
from commerce_ai.config.scoring import SCORING_VERSION
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.errors import CacheStoreError, CatalogProviderError, SessionStoreError
from commerce_ai.domain.models import (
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
from commerce_ai.domain.resilience import CircuitBreakerRegistry

logger = logging.getLogger(__name__)
router = APIRouter()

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


def _resolve_error_language(
    explicit: Literal["ar", "en"] | None,
    text: str = "",
) -> Literal["ar", "en"]:
    if explicit is not None:
        return explicit
    if any("\u0600" <= ch <= "\u06ff" for ch in text):
        return "ar"
    if text.strip() and text.isascii():
        return "en"
    return "ar"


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
    headers = {"X-Request-ID": request_id}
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

    client_ip = extract_client_ip(request.scope, trusted_proxies=settings.trusted_proxy_cidrs)
    ip_quota = await daily_quota_store.check_and_increment(
        "ip",
        client_ip,
        limit=settings.daily_ip_quota,
    )
    if not ip_quota.allowed:
        return _daily_quota_exceeded_response(
            scope="ip",
            language=error_language,
            retry_after_seconds=ip_quota.retry_after_seconds,
            request_id=request_id,
        )

    session_quota = await daily_quota_store.check_and_increment(
        "session",
        session_id,
        limit=settings.daily_session_quota,
    )
    if not session_quota.allowed:
        return _daily_quota_exceeded_response(
            scope="session",
            language=error_language,
            retry_after_seconds=session_quota.retry_after_seconds,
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
) -> None:
    """Record positive USD spend best-effort; never raise HTTP 500 on metering errors (INV-08)."""
    if amount_usd <= Decimal("0"):
        return
    try:
        await spend_ledger.record_spend(amount_usd)
        emit_spend_recorded_log(
            request_id=request_id,
            cost_usd=amount_usd,
            source=source,
        )
    except Exception as exc:
        logger.warning(
            "Spend ledger record_spend failed cleanly (source=%s, request_id=%s): %s",
            source,
            request_id,
            scrub_error_text(f"{type(exc).__name__}: {exc}", settings=settings),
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
    emit_chat_turn_completed_log(
        endpoint=endpoint,
        cache_layer=turn_result.telemetry.cache_layer,
        prompt_version=PROMPT_VERSION,
        scoring_version=SCORING_VERSION,
        catalog_version=settings.catalog_version,
        latency_ms=turn_result.telemetry.latency_ms,
        request_id=request_id,
        session_hash=hash_session_id(session_id, settings=settings),
        tier=resolved_tier,
        llm_fallback_used=turn_result.llm_fallback_used,
        status=turn_result.status.value,
        degraded_reason=turn_result.telemetry.degraded_reason,
        scope=turn_result.scope.value if turn_result.scope is not None else None,
        cost_usd=turn_cost.total_cost_usd,
        llm_cost_usd=turn_cost.llm_total_cost_usd,
        catalog_cost_usd=turn_cost.catalog_search_cost_usd,
        llm_calls=turn_result.telemetry.llm_calls,
        tokens_in=turn_result.tokens_in,
        tokens_out=turn_result.tokens_out,
        llm_provider=turn_result.llm_provider,
        breaker_states=breaker_states,
        country=resolved_country,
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

    turn_result = await workflow.run_turn(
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
        turn_result,
        endpoint="chat",
        session_id=gate.session_id,
        request_id=request_id,
        default_country=payload.country,
        settings=settings,
        spend_ledger=spend_ledger,
        feedback_store=get_optional_feedback_store(request),
        circuit_breakers=get_optional_circuit_breakers(request),
    )

    response.headers["X-Session-Token"] = gate.signed_token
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
        "Cache-Control": "no-cache, no-transform",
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

    stream_iter = stream_chat_turn_sse(
        payload=payload,
        session_id=gate.session_id,
        request_id=request_id,
        spend_cap_mode=gate.spend_cap_mode,
        spend_cap_reason=gate.spend_cap_reason,
        settings=settings,
        workflow=workflow,
        finalize_turn_fn=_finalize_once,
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
    client_ip = extract_client_ip(request.scope, trusted_proxies=settings.trusted_proxy_cidrs)
    ip_quota = await daily_quota_store.check_and_increment(
        "ip",
        client_ip,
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
        query=payload.query,
        country=payload.country,
        store=payload.store,
        max_budget=payload.max_budget,
        min_rating=payload.min_rating,
        include_accessories=payload.include_accessories,
        language=payload.language,
    )

    spend_cap_mode = False
    if settings.spend_cap_enabled:
        try:
            spend_check = await spend_ledger.check_spend_cap(cap_usd=settings.daily_spend_cap_usd)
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
        response.headers["X-Degraded-Mode"] = "spend_cap"
    else:
        try:
            catalog_result = await catalog_provider.search_offers(intent)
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

    ranking_result = rank_top_offers(
        catalog_result.offers,
        intent,
        config=settings.scoring,
    )
    latency_ms = round(max(0.0, (time.perf_counter() - started) * 1000.0), 3)
    search_cost = calculate_search_cost(
        source_mode=catalog_result.source_mode,
        cache_hit=catalog_result.cache_hit,
        serper_cost_per_call_usd=settings.serper_cost_per_call_usd,
        catalog_credits=catalog_result.billable_credits,
    )
    await _safe_record_spend(
        spend_ledger=spend_ledger,
        amount_usd=search_cost.total_cost_usd,
        request_id=request_id,
        source="search",
        settings=settings,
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
    return SearchResponse(
        intent=intent,
        ranking_result=ranking_result,
        source_mode=catalog_result.source_mode,
        cache_hit=catalog_result.cache_hit,
        latency_ms=latency_ms,
        request_id=request_id,
    )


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
        recorded = await record_session_feedback(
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

    if not recorded:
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


@router.get(
    "/health",
    response_model=HealthResponse,
    tags=["system"],
    summary="Report non-sensitive service health and backend degradation status",
    responses=_DEFAULT_RESPONSES,
)
async def health_check(
    request: Request,
    settings: Annotated[AppSettings, Depends(get_settings)],
) -> HealthResponse:
    """Expose secret-free operational modes and active cache/session backends."""
    cache_backend = str(getattr(request.app.state, "cache_backend", "custom"))
    cache_degraded = bool(getattr(request.app.state, "cache_degraded", False))

    repo = getattr(request.app.state, "session_repository", None)
    if repo is not None and hasattr(repo, "backend_name") and hasattr(repo, "is_degraded"):
        session_backend = str(repo.backend_name)
        session_degraded = bool(repo.is_degraded)
    else:
        session_backend = str(getattr(request.app.state, "session_backend", "custom"))
        session_degraded = bool(getattr(request.app.state, "session_degraded", False))

    status: Literal["ok", "degraded"] = "degraded" if (cache_degraded or session_degraded) else "ok"
    return HealthResponse(
        status=status,
        app_env=settings.app_env,
        catalog_mode=settings.catalog_mode,
        llm_mode=settings.llm_mode,
        cache_backend=cache_backend,
        session_backend=session_backend,
        version="0.1.0",
    )
