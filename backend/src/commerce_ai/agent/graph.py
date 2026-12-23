"""Bounded LangGraph multi-turn shopping workflow orchestrating guardrails, memory, and ranking."""

import asyncio
import inspect
import logging
import time
import uuid
import weakref
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal, TypedDict, cast

from langgraph.graph import END, START, StateGraph
from pydantic import ValidationError

from commerce_ai.agent.guardrails import check_input_guardrails, validate_llm_output_prose
from commerce_ai.agent.intent import extract_turn_intent
from commerce_ai.agent.prompts import PROMPT_VERSION, build_explanation_request
from commerce_ai.agent.response_cache import (
    CachedChatPayload,
    CacheLayer,
    build_cached_chat_payload,
    build_l2_response_cache_key,
    compute_remaining_l2_ttl_seconds,
    is_l2_cacheable,
    is_l2_payload_fresh,
    resolve_cache_layer,
)
from commerce_ai.agent.templates import (
    render_clarification_message,
    render_comparison_summary,
    render_degraded_catalog_message,
    render_off_topic_message,
    render_offers_summary,
    render_refused_message,
    render_spend_cap_cache_miss_message,
    render_store_support_message,
)
from commerce_ai.config.scoring import SCORING_VERSION, ScoringConfig
from commerce_ai.config.settings import AppSettings, scrub_sensitive_text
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
    CountryCode,
    IntentScope,
    LLMCallUsage,
    ProductOffer,
    RankedOffer,
    RankingResult,
    SearchIntent,
    SessionState,
    SessionTurn,
    StoreFilter,
    TurnAction,
    TurnStatus,
    TurnStreamEvent,
    TurnTelemetry,
    TurnTraceRecord,
)
from commerce_ai.domain.ports import (
    CacheOnlyCatalogProvider,
    CacheStore,
    CatalogProvider,
    LLMClient,
    SessionRepository,
    TelemetryTracer,
)
from commerce_ai.domain.pricing import calculate_turn_cost
from commerce_ai.domain.ranking import rank_top_offers
from commerce_ai.domain.resilience import (
    DeadlineBudget,
    bind_deadline_budget,
    get_current_deadline_budget,
    reset_deadline_budget,
)
from commerce_ai.domain.telemetry import (
    mask_telemetry_pii,
    pseudonymize_session_id_for_settings,
    pseudonymize_session_id_with_secrets,
)

logger = logging.getLogger(__name__)
_OBSERVED_PROVIDER_MODES: weakref.WeakKeyDictionary[Any, CatalogSourceMode] = (
    weakref.WeakKeyDictionary()
)
_BACKGROUND_TRACE_TASKS: set[asyncio.Task[None]] = set()
_NON_BLOCKING_TRACE_GRACE_SECONDS = 0.015
_MIN_STAGE_SPAN_US = 100


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _collect_breaker_states(
    *,
    circuit_breakers: Any = None,
    llm_client: Any = None,
    catalog_provider: Any = None,
) -> dict[str, str]:
    """Snapshot active CircuitBreaker states via duck typing without adapter imports (INV-02)."""
    states: dict[str, str] = {}
    if circuit_breakers is not None and callable(getattr(circuit_breakers, "snapshot", None)):
        raw_snap = circuit_breakers.snapshot()
        if isinstance(raw_snap, Mapping):
            for name, state in raw_snap.items():
                states[str(name)] = str(state)

    def _inspect_breaker_holder(obj: Any, visited: set[int]) -> None:
        if obj is None or id(obj) in visited:
            return
        visited.add(id(obj))
        breaker = getattr(obj, "_circuit_breaker", None)
        if breaker is not None and callable(getattr(breaker, "snapshot", None)):
            breaker_name = getattr(breaker, "name", None)
            if isinstance(breaker_name, str) and breaker_name:
                states[breaker_name] = str(breaker.snapshot())
        for attr in ("_primary", "_fallback", "_provider", "_inner"):
            child = getattr(obj, attr, None)
            if child is not None:
                _inspect_breaker_holder(child, visited)

    visited_ids: set[int] = set()
    _inspect_breaker_holder(llm_client, visited_ids)
    for node in _iter_catalog_provider_chain(catalog_provider):
        _inspect_breaker_holder(node, visited_ids)
    return states


def _iter_catalog_provider_chain(provider: Any) -> list[Any]:
    """Walk wrapper chain (_provider/_inner) without importing adapter classes (INV-02)."""
    chain: list[Any] = []
    seen: set[int] = set()
    current = provider
    for _ in range(8):
        if current is None or id(current) in seen:
            break
        seen.add(id(current))
        chain.append(current)
        next_inner = getattr(current, "_provider", None)
        if next_inner is None:
            next_inner = getattr(current, "_inner", None)
        current = next_inner
    return chain


def _extract_provider_source_mode(node: Any) -> CatalogSourceMode | None:
    """Return explicit CatalogSourceMode declared on a provider node, if any."""
    for attr in ("source_mode", "_source_mode"):
        candidate = getattr(node, attr, None)
        if isinstance(candidate, CatalogSourceMode):
            return candidate
        if isinstance(candidate, str) and candidate in {
            CatalogSourceMode.SEED.value,
            CatalogSourceMode.LIVE.value,
        }:
            return CatalogSourceMode(candidate)
    return None


def _is_cache_wrapper_provider(node: Any) -> bool:
    """Detect caching decorator wrappers via duck typing without adapter imports (INV-02)."""
    return callable(getattr(node, "get_cached_offers", None)) and (
        getattr(node, "_provider", None) is not None or getattr(node, "_inner", None) is not None
    )


def _record_observed_provider_mode(provider: Any, mode: CatalogSourceMode) -> None:
    chain = _iter_catalog_provider_chain(provider)
    if not chain:
        return
    leaf = chain[-1]
    try:
        _OBSERVED_PROVIDER_MODES[leaf] = mode
    except TypeError:
        return


def _scrub_log_text(
    text: str,
    *,
    settings: AppSettings | None = None,
    session_id: str | None = None,
) -> str:
    """Mask connection-string passwords, API keys, secret tokens, and raw session IDs."""
    scrubbed = scrub_sensitive_text(text, settings=settings)
    if session_id and len(session_id.strip()) >= 4 and session_id in scrubbed:
        if settings is not None:
            session_hash = pseudonymize_session_id_with_secrets(
                session_id,
                telemetry_hmac_key=settings.telemetry_hmac_key,
                session_signing_secret=settings.session_signing_secret,
            )
        else:
            session_hash = pseudonymize_session_id_for_settings(session_id, None)
        scrubbed = scrubbed.replace(session_id, f"session_hash={session_hash}")
    return scrubbed


def _append_reason(reasons: list[str], reason: str | None) -> list[str]:
    if reason and reason not in reasons:
        reasons.append(reason)
    return reasons


StreamEventSink = Callable[[TurnStreamEvent], Awaitable[None] | None]


def _merge_graph_update(state: dict[str, Any], node_output: Mapping[str, Any]) -> None:
    state.update(node_output)


def _format_degraded_reason(state: Mapping[str, Any]) -> str | None:
    reasons = list(state.get("degraded_reasons", []))
    return "; ".join(reasons) if reasons else None


def _build_events_for_node_update(
    node_name: str,
    state: Mapping[str, Any],
) -> tuple[TurnStreamEvent, ...]:
    if node_name == "route":
        action = cast(TurnAction, state["action"])
        active_intent = cast(SearchIntent | None, state.get("active_intent"))
        return (
            TurnStreamEvent(
                event="intent",
                data={
                    "action": action.value,
                    "status": None,
                    "intent": (
                        active_intent.model_dump(mode="json") if active_intent is not None else None
                    ),
                    "language": state["language"],
                    "tier_used": state.get("tier_used"),
                },
            ),
        )

    if node_name == "respond_guard_or_clarify":
        action = cast(TurnAction, state["action"])
        status = cast(TurnStatus, state["status"])
        events: list[TurnStreamEvent] = []
        if not bool(state.get("guard_allowed", True)):
            events.append(
                TurnStreamEvent(
                    event="intent",
                    data={
                        "action": action.value,
                        "status": status.value,
                        "intent": None,
                        "language": state["language"],
                        "tier_used": None,
                    },
                )
            )
        events.append(
            TurnStreamEvent(
                event="offers",
                data={
                    "top_offers": [],
                    "ranking_result": None,
                    "catalog_called": False,
                    "catalog_cache_hit": False,
                    "catalog_source_mode": None,
                    "cache_layer": None,
                },
            )
        )
        events.append(
            TurnStreamEvent(
                event="summary",
                data={
                    "reply": str(state["reply"]),
                    "action": action.value,
                    "status": status.value,
                    "used_template_summary": bool(state.get("used_template_summary", True)),
                    "degraded_reason": _format_degraded_reason(state),
                },
            )
        )
        return tuple(events)

    if node_name == "l2_lookup":
        if not bool(state.get("l2_cache_hit", False)):
            return ()
        top_offers = [
            item.model_dump(mode="json")
            for item in cast(list[RankedOffer], state.get("top_offers", []))
        ]
        ranking_result = cast(RankingResult | None, state.get("ranking_result"))
        src_mode = cast(CatalogSourceMode | None, state.get("catalog_source_mode"))
        return (
            TurnStreamEvent(
                event="offers",
                data={
                    "top_offers": top_offers,
                    "ranking_result": (
                        ranking_result.model_dump(mode="json")
                        if ranking_result is not None
                        else None
                    ),
                    "catalog_called": False,
                    "catalog_cache_hit": True,
                    "catalog_source_mode": src_mode.value if src_mode is not None else None,
                    "cache_layer": "l2",
                },
            ),
            TurnStreamEvent(
                event="summary",
                data={
                    "reply": str(state["reply"]),
                    "action": cast(TurnAction, state["action"]).value,
                    "status": cast(TurnStatus, state["status"]).value,
                    "used_template_summary": bool(state.get("used_template_summary", True)),
                    "degraded_reason": _format_degraded_reason(state),
                },
            ),
        )

    if node_name == "fetch_catalog":
        if not bool(state.get("catalog_degraded", False)):
            return ()
        src_mode = cast(CatalogSourceMode | None, state.get("catalog_source_mode"))
        cache_layer = resolve_cache_layer(
            l2_hit=False,
            catalog_called=bool(state.get("catalog_called", False)),
            catalog_cache_hit=False,
            explicit_cache_layer=cast(CacheLayer | None, state.get("cache_layer")),
        )
        return (
            TurnStreamEvent(
                event="offers",
                data={
                    "top_offers": [],
                    "ranking_result": None,
                    "catalog_called": bool(state.get("catalog_called", False)),
                    "catalog_cache_hit": False,
                    "catalog_source_mode": src_mode.value if src_mode is not None else None,
                    "cache_layer": cache_layer,
                },
            ),
            TurnStreamEvent(
                event="summary",
                data={
                    "reply": str(state["reply"]),
                    "action": cast(TurnAction, state["action"]).value,
                    "status": cast(TurnStatus, state["status"]).value,
                    "used_template_summary": bool(state.get("used_template_summary", True)),
                    "degraded_reason": _format_degraded_reason(state),
                },
            ),
        )

    if node_name == "rank_offers":
        top_offers = [
            item.model_dump(mode="json")
            for item in cast(list[RankedOffer], state.get("top_offers", []))
        ]
        ranking_result = cast(RankingResult | None, state.get("ranking_result"))
        src_mode = cast(CatalogSourceMode | None, state.get("catalog_source_mode"))
        cache_layer = resolve_cache_layer(
            l2_hit=False,
            catalog_called=bool(state.get("catalog_called", False)),
            catalog_cache_hit=bool(state.get("catalog_cache_hit", False)),
            explicit_cache_layer=cast(CacheLayer | None, state.get("cache_layer")),
        )
        return (
            TurnStreamEvent(
                event="offers",
                data={
                    "top_offers": top_offers,
                    "ranking_result": (
                        ranking_result.model_dump(mode="json")
                        if ranking_result is not None
                        else None
                    ),
                    "catalog_called": bool(state.get("catalog_called", False)),
                    "catalog_cache_hit": bool(state.get("catalog_cache_hit", False)),
                    "catalog_source_mode": src_mode.value if src_mode is not None else None,
                    "cache_layer": cache_layer,
                },
            ),
        )

    if node_name == "compare_saved":
        top_offers = [
            item.model_dump(mode="json")
            for item in cast(list[RankedOffer], state.get("top_offers", []))
        ]
        return (
            TurnStreamEvent(
                event="offers",
                data={
                    "top_offers": top_offers,
                    "ranking_result": None,
                    "catalog_called": False,
                    "catalog_cache_hit": False,
                    "catalog_source_mode": None,
                    "cache_layer": None,
                },
            ),
        )

    if node_name == "explain":
        return (
            TurnStreamEvent(
                event="summary",
                data={
                    "reply": str(state["reply"]),
                    "action": cast(TurnAction, state["action"]).value,
                    "status": cast(TurnStatus, state["status"]).value,
                    "used_template_summary": bool(state.get("used_template_summary", False)),
                    "degraded_reason": _format_degraded_reason(state),
                },
            ),
        )

    return ()


async def _dispatch_stream_event(
    sink: StreamEventSink | None,
    event: TurnStreamEvent,
    *,
    settings: AppSettings,
) -> None:
    if sink is None:
        return
    try:
        maybe_coro = sink(event)
        if inspect.isawaitable(maybe_coro):
            await maybe_coro
    except Exception as exc:
        logger.warning(
            "Workflow event_sink failed (%s); continuing turn cleanly",
            _scrub_log_text(f"{type(exc).__name__}: {exc}", settings=settings),
        )


class _WorkflowState(TypedDict, total=False):
    request_id: str
    raw_message: str
    session_id: str
    default_country: CountryCode
    store_override: StoreFilter | None
    max_budget_override: Decimal | None
    language_hint: Literal["ar", "en"] | None
    spend_cap_mode: bool
    spend_cap_reason: str | None

    guard_allowed: bool
    guard_reason_code: str | None
    sanitized_message: str
    language: Literal["ar", "en"]

    loaded_session: SessionState | None

    action: TurnAction
    intent_scope: IntentScope
    tier_used: str
    active_intent: SearchIntent | None
    clarification_question: str | None
    used_rule_intent_fallback: bool
    llm_calls: int
    llm_call_usages: list[LLMCallUsage]
    degraded_reasons: list[str]

    missing_saved_offers_for_compare: bool
    route_target: Literal["respond_guard_or_clarify", "l2_lookup", "compare_saved"]

    l2_cache_hit: bool
    cache_layer: CacheLayer | None
    catalog_called: bool
    catalog_cache_hit: bool
    catalog_source_mode: CatalogSourceMode | None
    catalog_billable_credits: int
    catalog_candidates_count: int
    catalog_offers: tuple[ProductOffer, ...]
    catalog_degraded: bool

    ranking_result: RankingResult | None
    top_offers: list[RankedOffer]
    degraded_fewer_than_k: bool

    status: TurnStatus
    reply: str
    used_template_summary: bool
    stage_latencies_ms: dict[str, float]
    stage_spans: dict[str, tuple[str, str]]


class ShoppingAssistantWorkflow:
    """Bounded LangGraph agent executing guard -> session -> parse -> route -> respond/explain."""

    def __init__(
        self,
        settings: AppSettings,
        catalog_provider: CatalogProvider,
        session_repository: SessionRepository,
        llm_client: LLMClient | None = None,
        scoring_config: ScoringConfig | None = None,
        telemetry_tracer: TelemetryTracer | None = None,
        *,
        response_cache: CacheStore | None = None,
        catalog_source_mode: CatalogSourceMode | None = None,
        circuit_breakers: Any = None,
        clock: Callable[[], float] = time.monotonic,
        utc_clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._settings = settings
        self._catalog_provider = catalog_provider
        self._session_repository = session_repository
        self._llm_client = llm_client
        self._scoring_config = scoring_config or settings.scoring
        self._telemetry_tracer = telemetry_tracer
        self._response_cache = response_cache
        self._catalog_source_mode = catalog_source_mode
        self._circuit_breakers = circuit_breakers
        self._clock = clock
        self._utc_clock = utc_clock or (lambda: datetime.now(UTC))
        self._compiled_graph = self._build_graph()

    def _with_stage_timing(
        self,
        state: _WorkflowState,
        stage_name: str,
        started_perf: float,
        started_utc: datetime,
        result: dict[str, Any],
    ) -> dict[str, Any]:
        elapsed_ms = round(max(0.0, (time.perf_counter() - started_perf) * 1000.0), 3)
        ended_utc = self._now_utc()
        if ended_utc <= started_utc:
            ended_utc = started_utc + timedelta(
                microseconds=max(_MIN_STAGE_SPAN_US, int(elapsed_ms * 1000.0))
            )
        latencies = dict(state.get("stage_latencies_ms", {}))
        latencies[stage_name] = elapsed_ms
        spans = dict(state.get("stage_spans", {}))
        spans[stage_name] = (_iso_utc(started_utc), _iso_utc(ended_utc))
        updated = dict(result)
        updated["stage_latencies_ms"] = latencies
        updated["stage_spans"] = spans
        return updated

    def _now_utc(self) -> datetime:
        now = self._utc_clock()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("utc_clock must return a timezone-aware datetime")
        return now.astimezone(UTC)

    @property
    def compiled_graph(self) -> Any:
        """Expose compiled LangGraph graph for inspection and diagnostics."""
        return self._compiled_graph

    def _build_graph(self) -> Any:
        graph = StateGraph(_WorkflowState)
        graph.add_node("guard", self._node_guard)
        graph.add_node("load_session", self._node_load_session)
        graph.add_node("parse", self._node_parse)
        graph.add_node("route", self._node_route)
        graph.add_node("respond_guard_or_clarify", self._node_respond_guard_or_clarify)
        graph.add_node("l2_lookup", self._node_l2_lookup)
        graph.add_node("fetch_catalog", self._node_fetch_catalog)
        graph.add_node("rank_offers", self._node_rank_offers)
        graph.add_node("compare_saved", self._node_compare_saved)
        graph.add_node("explain", self._node_explain)
        graph.add_node("save_session", self._node_save_session)

        graph.add_edge(START, "guard")
        graph.add_conditional_edges(
            "guard",
            self._edge_after_guard,
            {
                "respond_guard_or_clarify": "respond_guard_or_clarify",
                "load_session": "load_session",
            },
        )
        graph.add_edge("load_session", "parse")
        graph.add_edge("parse", "route")
        graph.add_conditional_edges(
            "route",
            self._edge_after_route,
            {
                "respond_guard_or_clarify": "respond_guard_or_clarify",
                "l2_lookup": "l2_lookup",
                "compare_saved": "compare_saved",
            },
        )
        graph.add_conditional_edges(
            "l2_lookup",
            self._edge_after_l2_lookup,
            {
                "save_session": "save_session",
                "fetch_catalog": "fetch_catalog",
            },
        )
        graph.add_conditional_edges(
            "respond_guard_or_clarify",
            self._edge_after_respond_guard_or_clarify,
            {
                "end": END,
                "save_session": "save_session",
            },
        )
        graph.add_conditional_edges(
            "fetch_catalog",
            self._edge_after_fetch_catalog,
            {
                "save_session": "save_session",
                "rank_offers": "rank_offers",
            },
        )
        graph.add_edge("rank_offers", "explain")
        graph.add_edge("compare_saved", "explain")
        graph.add_edge("explain", "save_session")
        graph.add_edge("save_session", END)

        return graph.compile()

    async def _node_guard(self, state: _WorkflowState) -> dict[str, Any]:
        guard_res = check_input_guardrails(
            state["raw_message"],
            max_chars=self._settings.guardrail_max_chars,
        )
        hint = state.get("language_hint")
        language: Literal["ar", "en"] = hint if hint is not None else guard_res.language
        if not guard_res.allowed:
            return {
                "guard_allowed": False,
                "guard_reason_code": guard_res.reason_code,
                "sanitized_message": "",
                "language": language,
                "action": TurnAction.REFUSE,
                "status": TurnStatus.REFUSED,
                "tier_used": "guardrail",
            }
        return {
            "guard_allowed": True,
            "guard_reason_code": None,
            "sanitized_message": guard_res.sanitized_message,
            "language": language,
        }

    def _edge_after_guard(self, state: _WorkflowState) -> str:
        if state.get("guard_allowed", False):
            return "load_session"
        return "respond_guard_or_clarify"

    async def _node_load_session(self, state: _WorkflowState) -> dict[str, Any]:
        t0 = time.perf_counter()
        ts_start = self._now_utc()
        session_id = state["session_id"]
        reasons = list(state.get("degraded_reasons", []))
        loaded: SessionState | None = None
        try:
            loaded = await self._session_repository.get_session(session_id)
        except SessionStoreError as exc:
            logger.warning(
                "Session load failed cleanly: %s",
                _scrub_log_text(str(exc), settings=self._settings, session_id=session_id),
            )
            _append_reason(reasons, "session_load_error")

        if loaded is None:
            loaded = SessionState(session_id=session_id, market=state["default_country"])
        return self._with_stage_timing(
            state,
            "session_load",
            t0,
            ts_start,
            {
                "loaded_session": loaded,
                "degraded_reasons": reasons,
            },
        )

    async def _node_parse(self, state: _WorkflowState) -> dict[str, Any]:
        t0 = time.perf_counter()
        ts_start = self._now_utc()
        loaded = state.get("loaded_session") or SessionState(
            session_id=state["session_id"],
            market=state["default_country"],
        )
        recent_turns = list(loaded.turns[-6:])
        has_saved_offers = len(loaded.last_ranked_offers) > 0

        spend_cap_mode = bool(state.get("spend_cap_mode", False))
        spend_cap_reason = state.get("spend_cap_reason")
        intent_res = await extract_turn_intent(
            state["sanitized_message"],
            default_country=state["default_country"],
            store_override=state.get("store_override"),
            max_budget_override=state.get("max_budget_override"),
            language_hint=state.get("language_hint"),
            prior_intent=loaded.last_intent,
            prior_offers=loaded.last_ranked_offers,
            recent_turns=recent_turns,
            has_saved_offers=has_saved_offers,
            llm_client=self._llm_client,
            settings=self._settings,
            force_rule_fallback=spend_cap_mode,
            forced_degraded_reason=spend_cap_reason,
        )

        reasons = _append_reason(
            list(state.get("degraded_reasons", [])),
            intent_res.degraded_reason,
        )
        llm_calls = min(2, state.get("llm_calls", 0) + intent_res.llm_calls_used)
        usages = list(state.get("llm_call_usages", []))
        if intent_res.failed_attempts_usage:
            usages.extend(intent_res.failed_attempts_usage)
        if intent_res.llm_usage is not None:
            usages.append(intent_res.llm_usage)
        stage_name = "tier0" if intent_res.tier_used == "tier0" else "intent_llm"
        return self._with_stage_timing(
            state,
            stage_name,
            t0,
            ts_start,
            {
                "action": intent_res.action,
                "intent_scope": intent_res.scope,
                "tier_used": intent_res.tier_used,
                "active_intent": intent_res.intent,
                "language": intent_res.language,
                "clarification_question": intent_res.clarification_question,
                "used_rule_intent_fallback": intent_res.used_rule_fallback,
                "llm_calls": llm_calls,
                "llm_call_usages": usages,
                "degraded_reasons": reasons,
            },
        )

    async def _node_route(self, state: _WorkflowState) -> dict[str, Any]:
        action = state["action"]
        active_intent = state.get("active_intent")
        loaded = state.get("loaded_session")

        if action in {TurnAction.CLARIFY, TurnAction.OFF_TOPIC, TurnAction.REFUSE}:
            return {
                "route_target": "respond_guard_or_clarify",
                "missing_saved_offers_for_compare": False,
            }

        if action == TurnAction.COMPARE:
            if loaded is not None and len(loaded.last_ranked_offers) > 0:
                return {
                    "route_target": "compare_saved",
                    "missing_saved_offers_for_compare": False,
                }
            # Transition COMPARE with no saved offers cleanly to CLARIFY with 0 catalog calls.
            return {
                "action": TurnAction.CLARIFY,
                "route_target": "respond_guard_or_clarify",
                "missing_saved_offers_for_compare": True,
            }

        if active_intent is None:
            return {
                "action": TurnAction.CLARIFY,
                "route_target": "respond_guard_or_clarify",
                "missing_saved_offers_for_compare": False,
            }

        return {
            "route_target": "l2_lookup",
            "missing_saved_offers_for_compare": False,
        }

    def _edge_after_route(self, state: _WorkflowState) -> str:
        return state["route_target"]

    def _resolve_catalog_source_mode(self) -> CatalogSourceMode:
        if self._catalog_source_mode is not None:
            return self._catalog_source_mode

        chain = _iter_catalog_provider_chain(self._catalog_provider)
        non_cache_nodes = [node for node in chain if not _is_cache_wrapper_provider(node)]
        cache_nodes = [node for node in chain if _is_cache_wrapper_provider(node)]

        # 1. Inspect inner/non-cache providers first so a caching decorator's constructor default
        #    cannot shadow an inner provider's authoritative source_mode (F-32).
        for node in non_cache_nodes:
            mode = _extract_provider_source_mode(node)
            if mode is not None:
                return mode

        # 2. Prefer observed runtime mode from the leaf provider over a cache wrapper default.
        if chain:
            try:
                observed = _OBSERVED_PROVIDER_MODES.get(chain[-1])
            except TypeError:
                observed = None
            if observed is not None:
                return observed

        # 3. Fall back to a cache wrapper's declared mode (e.g. Serper before first fetch).
        for node in cache_nodes:
            mode = _extract_provider_source_mode(node)
            if mode is not None:
                return mode

        if self._settings.catalog_mode == "seed":
            return CatalogSourceMode.SEED
        if self._settings.catalog_mode == "serper":
            return CatalogSourceMode.LIVE
        api_key = self._settings.serper_api_key
        if api_key is not None and bool(api_key.get_secret_value().strip()):
            return CatalogSourceMode.LIVE
        return CatalogSourceMode.SEED

    def _build_l2_key(
        self,
        intent: SearchIntent,
        language: Literal["ar", "en"],
        *,
        source_mode: CatalogSourceMode | None = None,
    ) -> str:
        effective_mode = source_mode or self._resolve_catalog_source_mode()
        return build_l2_response_cache_key(
            intent=intent,
            language=language,
            catalog_version=self._settings.catalog_version,
            prompt_version=PROMPT_VERSION,
            scoring_version=SCORING_VERSION,
            scoring_config=self._scoring_config,
            source_mode=effective_mode,
            explain_mode=self._settings.explain_mode,
        )

    async def _node_l2_lookup(self, state: _WorkflowState) -> dict[str, Any]:
        t0 = time.perf_counter()
        ts_start = self._now_utc()
        result = await self._exec_l2_lookup(state)
        return self._with_stage_timing(state, "l2_lookup", t0, ts_start, result)

    async def _exec_l2_lookup(self, state: _WorkflowState) -> dict[str, Any]:
        intent = state.get("active_intent")
        language = state["language"]
        if (
            self._response_cache is None
            or not self._settings.response_cache_enabled
            or self._settings.explain_mode == "llm"
            or intent is None
        ):
            return {"l2_cache_hit": False, "cache_layer": None}

        expected_source_mode = self._resolve_catalog_source_mode()
        l2_key = self._build_l2_key(intent, language, source_mode=expected_source_mode)
        try:
            cached_raw = await self._response_cache.get(l2_key)
        except CacheStoreError as exc:
            logger.warning(
                "L2 cache read failed; degrading cleanly to catalog path: %s",
                _scrub_log_text(str(exc), settings=self._settings),
            )
            return {"l2_cache_hit": False, "cache_layer": None}

        if cached_raw is None:
            return {"l2_cache_hit": False, "cache_layer": None}

        try:
            payload = CachedChatPayload.model_validate_json(
                cached_raw,
                context={"allow_verified_google_shopping_from_cache": True},
            )
        except (ValidationError, ValueError) as exc:
            logger.warning(
                "Corrupt/invalid L2 response cache entry bypassed cleanly: %s",
                _scrub_log_text(str(exc), settings=self._settings),
            )
            return {"l2_cache_hit": False, "cache_layer": None}

        if payload.catalog_source_mode != expected_source_mode:
            return {"l2_cache_hit": False, "cache_layer": None}

        if not is_l2_payload_fresh(
            payload,
            effective_ttl_seconds=self._settings.effective_cache_ttl_seconds,
            now_utc=self._now_utc(),
        ):
            return {"l2_cache_hit": False, "cache_layer": None}

        return {
            "l2_cache_hit": True,
            "cache_layer": "l2",
            "status": TurnStatus.OK,
            "reply": payload.reply,
            "action": payload.action,
            "active_intent": payload.active_intent,
            "top_offers": list(payload.top_offers),
            "ranking_result": payload.ranking_result,
            "degraded_fewer_than_k": payload.degraded_fewer_than_k,
            "catalog_called": False,
            "catalog_cache_hit": True,
            "catalog_source_mode": payload.catalog_source_mode,
            "catalog_billable_credits": 0,
            "catalog_candidates_count": payload.catalog_candidates_count,
            "used_template_summary": True,
        }

    def _edge_after_l2_lookup(self, state: _WorkflowState) -> str:
        if state.get("l2_cache_hit", False):
            return "save_session"
        return "fetch_catalog"

    async def _node_respond_guard_or_clarify(self, state: _WorkflowState) -> dict[str, Any]:
        action = state["action"]
        language = state["language"]

        if action == TurnAction.REFUSE:
            reply = render_refused_message(
                language=language,
                reason_code=state.get("guard_reason_code"),
            )
            status = TurnStatus.REFUSED
        elif action == TurnAction.OFF_TOPIC:
            scope = state.get("intent_scope", IntentScope.OUT_OF_SCOPE)
            if scope == IntentScope.STORE_SUPPORT:
                reply = render_store_support_message(language=language)
            else:
                reply = render_off_topic_message(language=language)
            status = TurnStatus.OFF_TOPIC
        else:
            reply = render_clarification_message(
                language=language,
                question=state.get("clarification_question"),
                missing_saved_offers_for_compare=bool(
                    state.get("missing_saved_offers_for_compare", False)
                ),
            )
            status = TurnStatus.CLARIFY

        return {
            "status": status,
            "reply": reply,
            "top_offers": [],
            "ranking_result": None,
            "used_template_summary": True,
        }

    def _edge_after_respond_guard_or_clarify(self, state: _WorkflowState) -> str:
        if state.get("status") == TurnStatus.REFUSED:
            return "end"
        return "save_session"

    async def _node_fetch_catalog(self, state: _WorkflowState) -> dict[str, Any]:
        t0 = time.perf_counter()
        ts_start = self._now_utc()
        result = await self._exec_fetch_catalog(state)
        return self._with_stage_timing(state, "catalog", t0, ts_start, result)

    async def _exec_fetch_catalog(self, state: _WorkflowState) -> dict[str, Any]:
        intent = state.get("active_intent")
        language = state["language"]
        if intent is None:
            return {
                "catalog_called": False,
                "catalog_cache_hit": False,
                "catalog_source_mode": None,
                "catalog_billable_credits": 0,
                "catalog_offers": (),
                "catalog_degraded": True,
                "status": TurnStatus.CLARIFY,
                "top_offers": [],
                "ranking_result": None,
                "reply": render_clarification_message(language=language),
                "used_template_summary": True,
            }

        if state.get("spend_cap_mode", False):
            cached_result: CatalogSearchResult | None = None
            if isinstance(self._catalog_provider, CacheOnlyCatalogProvider):
                cached_result = await self._catalog_provider.get_cached_offers(intent)
            if cached_result is not None:
                return {
                    "catalog_called": True,
                    "catalog_cache_hit": True,
                    "catalog_source_mode": cached_result.source_mode,
                    "catalog_billable_credits": cached_result.billable_credits,
                    "catalog_candidates_count": len(cached_result.offers),
                    "catalog_offers": tuple(cached_result.offers),
                    "catalog_degraded": False,
                }
            reasons = _append_reason(
                list(state.get("degraded_reasons", [])),
                state.get("spend_cap_reason") or "spend_cap_exceeded",
            )
            return {
                "catalog_called": False,
                "catalog_cache_hit": False,
                "cache_layer": "miss",
                "catalog_source_mode": None,
                "catalog_billable_credits": 0,
                "catalog_offers": (),
                "catalog_degraded": True,
                "status": TurnStatus.DEGRADED,
                "top_offers": [],
                "ranking_result": None,
                "reply": render_spend_cap_cache_miss_message(language=language),
                "used_template_summary": True,
                "degraded_reasons": reasons,
            }

        try:
            catalog_result: CatalogSearchResult = await self._catalog_provider.search_offers(intent)
        except CatalogProviderError as exc:
            logger.warning(
                "Catalog provider failed (%s, retriable=%s): %s",
                exc.provider,
                exc.retriable,
                _scrub_log_text(exc.reason or str(exc), settings=self._settings),
            )
            reasons = _append_reason(
                list(state.get("degraded_reasons", [])),
                f"catalog_provider_error:{exc.provider}",
            )
            return {
                "catalog_called": True,
                "catalog_cache_hit": False,
                "catalog_source_mode": None,
                "catalog_billable_credits": max(0, exc.billable_credits),
                "catalog_offers": (),
                "catalog_degraded": True,
                "status": TurnStatus.DEGRADED,
                "top_offers": [],
                "ranking_result": None,
                "reply": render_degraded_catalog_message(
                    language=language,
                    retriable=exc.retriable,
                ),
                "used_template_summary": True,
                "degraded_reasons": reasons,
            }

        _record_observed_provider_mode(self._catalog_provider, catalog_result.source_mode)
        return {
            "catalog_called": True,
            "catalog_cache_hit": catalog_result.cache_hit,
            "catalog_source_mode": catalog_result.source_mode,
            "catalog_billable_credits": catalog_result.billable_credits,
            "catalog_candidates_count": len(catalog_result.offers),
            "catalog_offers": catalog_result.offers,
            "catalog_degraded": False,
        }

    def _edge_after_fetch_catalog(self, state: _WorkflowState) -> str:
        if state.get("catalog_degraded", False):
            return "save_session"
        return "rank_offers"

    async def _node_rank_offers(self, state: _WorkflowState) -> dict[str, Any]:
        t0 = time.perf_counter()
        ts_start = self._now_utc()
        intent = state["active_intent"]
        assert intent is not None
        offers = state.get("catalog_offers", ())
        ranking_result = rank_top_offers(offers, intent, config=self._scoring_config)
        return self._with_stage_timing(
            state,
            "ranking",
            t0,
            ts_start,
            {
                "ranking_result": ranking_result,
                "top_offers": list(ranking_result.ranked_offers),
                "degraded_fewer_than_k": ranking_result.degraded_fewer_than_k,
            },
        )

    async def _node_compare_saved(self, state: _WorkflowState) -> dict[str, Any]:
        loaded = state.get("loaded_session")
        saved_offers = list(loaded.last_ranked_offers) if loaded is not None else []
        return {
            "catalog_called": False,
            "catalog_cache_hit": False,
            "catalog_source_mode": None,
            "ranking_result": None,
            "top_offers": saved_offers,
            "degraded_fewer_than_k": False,
        }

    def _should_call_explain_llm(self, state: _WorkflowState) -> bool:
        if state.get("spend_cap_mode", False):
            return False
        if self._llm_client is None:
            return False
        if len(state.get("top_offers", [])) == 0:
            return False
        if state.get("llm_calls", 0) >= 2:
            return False
        if any(
            reason.startswith("llm_provider_error:") for reason in state.get("degraded_reasons", [])
        ):
            return False
        explain_mode = self._settings.explain_mode
        if explain_mode == "template":
            return False
        if explain_mode == "llm":
            return True
        # "auto": Call #2 only on uncached searches or saved-offer comparisons.
        return state["action"] == TurnAction.COMPARE or not state.get("catalog_cache_hit", False)

    def _render_deterministic_summary(self, state: _WorkflowState) -> str:
        top_offers = state.get("top_offers", [])
        language = state["language"]
        if state["action"] == TurnAction.COMPARE:
            return render_comparison_summary(top_offers, language=language)
        return render_offers_summary(
            top_offers,
            language=language,
            degraded_fewer_than_k=bool(state.get("degraded_fewer_than_k", False)),
            intent=state.get("active_intent"),
        )

    def _render_safe_neutral_summary(self, state: _WorkflowState) -> str:
        top_offers = state.get("top_offers", [])
        language = state["language"]
        neutral_offers = [
            item.model_copy(
                update={
                    "offer": item.offer.model_copy(
                        update={
                            "title": (
                                f"العرض #{item.rank}" if language == "ar" else f"Offer #{item.rank}"
                            )
                        }
                    )
                }
            )
            for item in top_offers
        ]
        if state["action"] == TurnAction.COMPARE:
            return render_comparison_summary(neutral_offers, language=language)
        return render_offers_summary(
            neutral_offers,
            language=language,
            degraded_fewer_than_k=bool(state.get("degraded_fewer_than_k", False)),
            intent=None,
        )

    async def _node_explain(self, state: _WorkflowState) -> dict[str, Any]:
        t0 = time.perf_counter()
        ts_start = self._now_utc()
        result = await self._exec_explain(state)
        return self._with_stage_timing(state, "explain", t0, ts_start, result)

    async def _exec_explain(self, state: _WorkflowState) -> dict[str, Any]:
        top_offers = state.get("top_offers", [])
        language = state["language"]
        action = state["action"]
        reasons = list(state.get("degraded_reasons", []))
        llm_calls = state.get("llm_calls", 0)
        usages = list(state.get("llm_call_usages", []))

        if self._should_call_explain_llm(state) and self._llm_client is not None:
            budget = get_current_deadline_budget()
            if (
                budget is not None
                and budget.stage_timeout(self._settings.llm_timeout_seconds) is None
            ):
                _append_reason(reasons, "deadline_budget_exhausted")
            else:
                request = build_explanation_request(
                    top_offers,
                    intent=state.get("active_intent"),
                    action=action,
                    language=language,
                    degraded_fewer_than_k=bool(state.get("degraded_fewer_than_k", False)),
                    max_tokens=300,
                )
                llm_calls = min(2, llm_calls + 1)
                try:
                    response = await self._llm_client.complete(request)
                    if response.failed_attempts_usage:
                        usages.extend(response.failed_attempts_usage)
                    call_usage = LLMCallUsage(
                        task_name=request.task_name,
                        provider=response.provider,
                        model=response.model,
                        input_tokens=response.input_tokens,
                        cached_input_tokens=min(
                            response.input_tokens, response.cached_input_tokens
                        ),
                        output_tokens=response.output_tokens,
                        reasoning_tokens=response.reasoning_tokens,
                        latency_ms=response.latency_ms,
                        used_fallback_model=response.used_fallback_model,
                        guardrail_fallback=False,
                    )
                    cleaned_reply = response.content.strip()
                    if cleaned_reply:
                        active_intent = state.get("active_intent")
                        output_check = validate_llm_output_prose(
                            cleaned_reply,
                            mode="reply",
                            allowed_offers=top_offers,
                            max_budget=(
                                active_intent.max_budget if active_intent is not None else None
                            ),
                            settings=self._settings,
                        )
                        if output_check.allowed:
                            usages.append(call_usage)
                            return {
                                "status": TurnStatus.OK,
                                "reply": cleaned_reply,
                                "used_template_summary": False,
                                "llm_calls": llm_calls,
                                "llm_call_usages": usages,
                                "degraded_reasons": reasons,
                            }
                        usages.append(call_usage.model_copy(update={"guardrail_fallback": True}))
                        logger.warning(
                            "Call #2 prose rejected by output guardrail (%s); falling back.",
                            output_check.reason_code,
                        )
                        _append_reason(reasons, "llm_output_guardrail_fallback")
                    else:
                        usages.append(call_usage)
                        _append_reason(reasons, "llm_explain_empty")
                except LLMProviderError as exc:
                    failed_usages = exc.all_usages()
                    if failed_usages:
                        usages.extend(failed_usages)
                    logger.warning(
                        "Explain LLM call failed (%s, retriable=%s): %s",
                        exc.provider,
                        exc.retriable,
                        _scrub_log_text(exc.reason or str(exc), settings=self._settings),
                    )
                    _append_reason(reasons, f"llm_explain_error:{exc.provider}")

        reply_text = self._render_deterministic_summary(state)
        active_intent = state.get("active_intent")
        ranking_result = state.get("ranking_result")
        catalog_source_mode = state.get("catalog_source_mode")
        template_guard = validate_llm_output_prose(
            reply_text,
            mode="reply",
            allowed_offers=top_offers,
            max_budget=active_intent.max_budget if active_intent is not None else None,
            settings=self._settings,
        )
        if not template_guard.allowed:
            logger.warning(
                "Deterministic template reply rejected by output guardrail (%s); "
                "skipping L2 cache write and using neutral fallback.",
                template_guard.reason_code,
            )
            _append_reason(reasons, "template_output_guardrail_fallback")
            reply_text = self._render_safe_neutral_summary(state)

        if (
            template_guard.allowed
            and self._response_cache is not None
            and is_l2_cacheable(
                response_cache_enabled=self._settings.response_cache_enabled,
                action=action,
                status=TurnStatus.OK,
                used_template_summary=True,
                degraded_reasons=reasons,
                top_offers=top_offers,
                spend_cap_mode=bool(state.get("spend_cap_mode", False)),
                active_intent=active_intent,
                ranking_result=ranking_result,
                catalog_source_mode=catalog_source_mode,
            )
        ):
            assert active_intent is not None
            assert ranking_result is not None
            assert catalog_source_mode is not None
            resolved_source_mode = self._resolve_catalog_source_mode()
            if resolved_source_mode == catalog_source_mode:
                now_utc = self._now_utc()
                l2_key = self._build_l2_key(
                    active_intent,
                    language,
                    source_mode=resolved_source_mode,
                )
                cache_payload = build_cached_chat_payload(
                    reply=reply_text,
                    active_intent=active_intent,
                    top_offers=top_offers,
                    ranking_result=ranking_result,
                    catalog_source_mode=catalog_source_mode,
                    catalog_candidates_count=int(state.get("catalog_candidates_count", 0)),
                    degraded_fewer_than_k=bool(state.get("degraded_fewer_than_k", False)),
                    now_utc=now_utc,
                )
                write_ttl = compute_remaining_l2_ttl_seconds(
                    cache_payload,
                    effective_ttl_seconds=self._settings.effective_cache_ttl_seconds,
                    now_utc=now_utc,
                )
                if write_ttl > 0:
                    try:
                        await self._response_cache.set(
                            l2_key,
                            cache_payload.model_dump_json(),
                            write_ttl,
                        )
                    except CacheStoreError as exc:
                        logger.warning(
                            "L2 cache write failed; returning uncached turn cleanly: %s",
                            _scrub_log_text(str(exc), settings=self._settings),
                        )

        has_llm_provider_error = any(reason.startswith("llm_provider_error:") for reason in reasons)
        final_status = (
            TurnStatus.DEGRADED
            if (has_llm_provider_error and len(top_offers) == 0)
            else TurnStatus.OK
        )

        return {
            "status": final_status,
            "reply": reply_text,
            "used_template_summary": True,
            "llm_calls": llm_calls,
            "llm_call_usages": usages,
            "degraded_reasons": reasons,
        }

    async def _node_save_session(self, state: _WorkflowState) -> dict[str, Any]:
        t0 = time.perf_counter()
        ts_start = self._now_utc()
        loaded = state.get("loaded_session") or SessionState(
            session_id=state["session_id"],
            market=state["default_country"],
        )
        action = state["action"]
        status = state["status"]
        active_intent = state.get("active_intent")
        is_successful_search = (
            action == TurnAction.SEARCH and status == TurnStatus.OK and active_intent is not None
        )

        next_market = (
            active_intent.country if is_successful_search and active_intent else loaded.market
        )
        next_intent = active_intent if is_successful_search else loaded.last_intent
        next_offers = (
            list(state.get("top_offers", []))
            if is_successful_search
            else list(loaded.last_ranked_offers)
        )

        now_iso = datetime.now(UTC).isoformat()
        updated_turns = [
            *loaded.turns,
            SessionTurn(
                role="user",
                content=state["sanitized_message"],
                action=action,
                created_at_iso=now_iso,
            ),
            SessionTurn(
                role="assistant",
                content=state["reply"],
                action=action,
                created_at_iso=now_iso,
            ),
        ]
        max_turns = max(2, self._settings.session_max_turns)
        trimmed_turns = updated_turns[-max_turns:]

        next_state = SessionState(
            session_id=loaded.session_id,
            market=next_market,
            last_intent=next_intent,
            last_ranked_offers=next_offers,
            turns=trimmed_turns,
            updated_at_epoch=time.time(),
        )

        reasons = list(state.get("degraded_reasons", []))
        try:
            await self._session_repository.save_session(
                next_state,
                ttl_seconds=self._settings.session_ttl_seconds,
            )
        except SessionStoreError as exc:
            logger.warning(
                "Session save failed cleanly: %s",
                _scrub_log_text(str(exc), settings=self._settings, session_id=loaded.session_id),
            )
            _append_reason(reasons, "session_save_error")

        return self._with_stage_timing(
            state,
            "session_save",
            t0,
            ts_start,
            {"degraded_reasons": reasons},
        )

    async def _emit_trace(self, trace_record: TurnTraceRecord) -> None:
        if self._telemetry_tracer is None:
            return
        try:
            await self._telemetry_tracer.record_chat_turn(trace_record)
        except Exception as exc:
            logger.warning(
                "Telemetry tracer failed cleanly during chat turn: %s",
                _scrub_log_text(f"{type(exc).__name__}: {exc}", settings=self._settings),
            )

    async def run_turn(
        self,
        *,
        message: str,
        session_id: str | None = None,
        default_country: CountryCode = CountryCode.EG,
        store_override: StoreFilter | None = None,
        max_budget_override: Decimal | None = None,
        language_hint: Literal["ar", "en"] | None = None,
        request_id: str | None = None,
        spend_cap_mode: bool = False,
        spend_cap_reason: str | None = None,
        event_sink: StreamEventSink | None = None,
    ) -> ChatTurnResult:
        """Run one bounded conversational shopping turn and return verified ChatTurnResult."""
        started = time.perf_counter()
        effective_session_id = (
            session_id.strip()
            if session_id is not None and session_id.strip()
            else str(uuid.uuid4())
        )
        effective_request_id = (
            request_id.strip()
            if request_id is not None and request_id.strip()
            else str(uuid.uuid4())
        )
        effective_spend_cap_reason = (
            (spend_cap_reason or "spend_cap_exceeded") if spend_cap_mode else None
        )
        initial_state: _WorkflowState = {
            "request_id": effective_request_id,
            "raw_message": message,
            "session_id": effective_session_id,
            "default_country": default_country,
            "store_override": store_override,
            "max_budget_override": max_budget_override,
            "language_hint": language_hint,
            "spend_cap_mode": spend_cap_mode,
            "spend_cap_reason": effective_spend_cap_reason,
            "llm_calls": 0,
            "llm_call_usages": [],
            "degraded_reasons": (
                [effective_spend_cap_reason] if effective_spend_cap_reason else []
            ),
            "l2_cache_hit": False,
            "cache_layer": None,
            "catalog_called": False,
            "catalog_cache_hit": False,
            "catalog_source_mode": None,
            "catalog_billable_credits": 0,
            "catalog_candidates_count": 0,
            "used_rule_intent_fallback": False,
            "used_template_summary": False,
            "top_offers": [],
            "ranking_result": None,
            "stage_latencies_ms": {},
            "stage_spans": {},
        }

        budget = DeadlineBudget(self._settings.request_deadline_seconds, clock=self._clock)
        budget_token = bind_deadline_budget(budget)
        merged_state: dict[str, Any] = dict(initial_state)
        try:
            async for update in self._compiled_graph.astream(
                initial_state,
                stream_mode="updates",
            ):
                if not isinstance(update, Mapping):
                    continue
                for node_name, node_output in update.items():
                    if not isinstance(node_output, Mapping):
                        continue
                    _merge_graph_update(merged_state, node_output)
                    events = _build_events_for_node_update(str(node_name), merged_state)
                    if event_sink is not None:
                        for stream_event in events:
                            await _dispatch_stream_event(
                                event_sink,
                                stream_event,
                                settings=self._settings,
                            )
        finally:
            reset_deadline_budget(budget_token)
        final_state = cast(_WorkflowState, merged_state)
        latency_ms = max(0.0, (time.perf_counter() - started) * 1000.0)
        reasons = final_state.get("degraded_reasons", [])
        degraded_reason = "; ".join(reasons) if reasons else None
        status = final_state["status"]
        action = final_state["action"]
        active_intent = final_state.get("active_intent")
        top_offers = list(final_state.get("top_offers", []))
        ranking_result = final_state.get("ranking_result")

        cache_layer = resolve_cache_layer(
            l2_hit=bool(final_state.get("l2_cache_hit", False)),
            catalog_called=bool(final_state.get("catalog_called", False)),
            catalog_cache_hit=bool(final_state.get("catalog_cache_hit", False)),
            explicit_cache_layer=final_state.get("cache_layer"),
        )
        telemetry = TurnTelemetry(
            llm_calls=min(2, max(0, int(final_state.get("llm_calls", 0)))),
            catalog_called=bool(final_state.get("catalog_called", False)),
            catalog_cache_hit=bool(final_state.get("catalog_cache_hit", False)),
            catalog_source_mode=final_state.get("catalog_source_mode"),
            cache_layer=cache_layer,
            used_rule_intent_fallback=bool(final_state.get("used_rule_intent_fallback", False)),
            used_template_summary=bool(final_state.get("used_template_summary", False)),
            degraded_reason=degraded_reason,
            latency_ms=round(latency_ms, 3),
        )

        llm_call_usages = tuple(final_state.get("llm_call_usages", []))
        catalog_billable_credits = max(0, int(final_state.get("catalog_billable_credits", 0)))
        turn_cost = calculate_turn_cost(
            llm_call_usages,
            catalog_called=telemetry.catalog_called,
            catalog_source_mode=telemetry.catalog_source_mode,
            catalog_cache_hit=telemetry.catalog_cache_hit,
            serper_cost_per_call_usd=self._settings.serper_cost_per_call_usd,
            catalog_credits=catalog_billable_credits,
        )

        tokens_in = sum(usage.input_tokens for usage in llm_call_usages)
        tokens_cached_in = sum(usage.cached_input_tokens for usage in llm_call_usages)
        tokens_out = sum(usage.output_tokens for usage in llm_call_usages)
        tokens_reasoning = sum(usage.reasoning_tokens for usage in llm_call_usages)
        llm_fallback_used = any(usage.used_fallback_model for usage in llm_call_usages)
        distinct_providers = list(
            dict.fromkeys(usage.provider for usage in llm_call_usages if usage.provider)
        )
        llm_provider = (
            distinct_providers[0]
            if len(distinct_providers) == 1
            else "+".join(distinct_providers)
            if distinct_providers
            else "none"
        )
        distinct_models = list(
            dict.fromkeys(
                (usage.model if "/" in usage.model else f"{usage.provider}/{usage.model}")
                for usage in llm_call_usages
                if usage.model
            )
        )
        llm_model = (
            distinct_models[0]
            if len(distinct_models) == 1
            else "+".join(distinct_models)
            if distinct_models
            else None
        )
        stage_latencies_ms = dict(final_state.get("stage_latencies_ms", {}))
        stage_spans = dict(final_state.get("stage_spans", {}))
        breaker_states = _collect_breaker_states(
            circuit_breakers=self._circuit_breakers,
            llm_client=self._llm_client,
            catalog_provider=self._catalog_provider,
        )

        if self._telemetry_tracer is not None:
            raw_trace_input = final_state.get("sanitized_message") or message
            safe_user_input = (
                "[REDACTED_REFUSED_INPUT]"
                if status == TurnStatus.REFUSED
                else mask_telemetry_pii(raw_trace_input)
            )
            safe_trace_intent = (
                active_intent.model_copy(
                    update={
                        "query": mask_telemetry_pii(active_intent.query),
                        "exclude_keywords": tuple(
                            mask_telemetry_pii(kw) for kw in active_intent.exclude_keywords
                        ),
                    }
                )
                if active_intent is not None
                else None
            )
            top_offers_summary = tuple(
                {
                    "rank": item.rank,
                    "offer_id": item.offer.offer_id,
                    "title": mask_telemetry_pii(item.offer.title),
                    "price": float(item.offer.price),
                    "currency": item.offer.currency.value,
                    "store": item.offer.store.value,
                    "rating": item.offer.rating,
                    "review_count": item.offer.review_count,
                    "value_score": item.value_score,
                }
                for item in top_offers[:3]
            )
            trace_record = TurnTraceRecord(
                request_id=effective_request_id,
                session_id=effective_session_id,
                user_input=safe_user_input,
                action=action,
                status=status,
                scope=final_state.get("intent_scope"),
                tier_used=final_state.get("tier_used"),
                language=final_state["language"],
                country=active_intent.country if active_intent is not None else default_country,
                intent=safe_trace_intent,
                llm_calls=llm_call_usages,
                cached_input_tokens=tokens_cached_in,
                reasoning_tokens=tokens_reasoning,
                catalog_called=telemetry.catalog_called,
                catalog_cache_hit=telemetry.catalog_cache_hit,
                catalog_source_mode=telemetry.catalog_source_mode,
                catalog_billable_credits=catalog_billable_credits,
                catalog_candidates_count=int(final_state.get("catalog_candidates_count", 0)),
                top_offers_count=len(top_offers),
                top_offers_summary=top_offers_summary,
                filtered_accessories_count=(
                    ranking_result.filtered_accessories_count if ranking_result is not None else 0
                ),
                filtered_outliers_count=(
                    ranking_result.filtered_outliers_count if ranking_result is not None else 0
                ),
                used_rule_intent_fallback=telemetry.used_rule_intent_fallback,
                used_template_summary=telemetry.used_template_summary,
                degraded_reason=degraded_reason,
                guardrail_reason_code=final_state.get("guard_reason_code"),
                cache_layer=cache_layer,
                prompt_version=PROMPT_VERSION,
                scoring_version=SCORING_VERSION,
                scoring_fingerprint=self._settings.scoring_fingerprint,
                catalog_version=self._settings.catalog_version,
                breaker_states=breaker_states,
                stage_latencies_ms=stage_latencies_ms,
                stage_spans=stage_spans,
                app_env=self._settings.app_env,
                app_release=self._settings.app_release,
                latency_ms=telemetry.latency_ms,
                cost=turn_cost,
            )
            if getattr(self._telemetry_tracer, "is_non_blocking", False):
                await self._emit_trace(trace_record)
            else:
                trace_task = asyncio.create_task(
                    self._emit_trace(trace_record),
                    name="commerce_ai_trace_dispatch",
                )
                _BACKGROUND_TRACE_TASKS.add(trace_task)
                trace_task.add_done_callback(_BACKGROUND_TRACE_TASKS.discard)
                await asyncio.wait({trace_task}, timeout=_NON_BLOCKING_TRACE_GRACE_SECONDS)

        return ChatTurnResult(
            session_id=effective_session_id,
            status=status,
            reply=final_state["reply"],
            action=action,
            active_intent=active_intent,
            top_offers=top_offers,
            ranking_result=ranking_result,
            telemetry=telemetry,
            cost=turn_cost,
            scope=final_state.get("intent_scope"),
            tier_used=final_state.get("tier_used"),
            llm_fallback_used=llm_fallback_used,
            tokens_in=tokens_in,
            tokens_cached_in=tokens_cached_in,
            tokens_out=tokens_out,
            tokens_reasoning=tokens_reasoning,
            llm_provider=llm_provider,
            llm_model=llm_model,
            stage_latencies_ms=stage_latencies_ms,
        )
