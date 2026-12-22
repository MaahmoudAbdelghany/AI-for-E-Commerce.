"""FastAPI application factory, resilient async lifespan, and ASGI entrypoint."""

import inspect
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx
import structlog
from fastapi import FastAPI
from pydantic import ValidationError
from starlette.datastructures import State

from commerce_ai.adapters.cache.factory import create_cache_store
from commerce_ai.adapters.cache.memory import InMemoryTTLCache
from commerce_ai.adapters.cache.redis_store import RedisCacheStore
from commerce_ai.adapters.catalog.factory import create_catalog_provider
from commerce_ai.adapters.llm.factory import create_llm_client
from commerce_ai.adapters.lock import (
    InMemoryDistributedLock,
    RedisDistributedLock,
    create_distributed_lock,
)
from commerce_ai.adapters.observability.factory import create_telemetry_tracer
from commerce_ai.adapters.observability.logging import configure_logging
from commerce_ai.adapters.quota.factory import create_quota_store, create_spend_ledger
from commerce_ai.adapters.quota.memory import InMemoryDailyQuotaStore, InMemorySpendLedger
from commerce_ai.adapters.quota.redis_store import FailClosedSpendLedger
from commerce_ai.adapters.ratelimit.factory import create_rate_limiter
from commerce_ai.adapters.ratelimit.redis_limiter import RedisSlidingWindowRateLimiter
from commerce_ai.adapters.session.factory import create_session_repository
from commerce_ai.adapters.session.memory import InMemorySessionStore
from commerce_ai.adapters.session.sqlalchemy_repo import SQLAlchemySessionRepository
from commerce_ai.agent.graph import ShoppingAssistantWorkflow
from commerce_ai.api.errors import register_exception_handlers, scrub_error_text
from commerce_ai.api.middleware import SlidingWindowRateLimiter, configure_middleware
from commerce_ai.api.routes import router as api_router
from commerce_ai.api.session_tokens import SessionTokenSigner
from commerce_ai.config.settings import (
    AppSettings,
    collect_env_secrets,
    scrub_sensitive_text,
)
from commerce_ai.domain.errors import SessionStoreError
from commerce_ai.domain.ports import (
    CacheStore,
    CatalogProvider,
    DailyQuotaStore,
    DistributedLock,
    LLMClient,
    RateLimiter,
    SessionRepository,
    SpendLedger,
    TelemetryTracer,
)
from commerce_ai.domain.resilience import CircuitBreakerRegistry

logger = logging.getLogger(__name__)

_APP_VERSION = "0.1.0"
_OPENAPI_TAGS: list[dict[str, Any]] = [
    {"name": "chat", "description": "Multi-turn Arabic/English shopping assistant workflow."},
    {"name": "search", "description": "Direct zero-LLM deterministic Top-3 catalog search."},
    {"name": "feedback", "description": "Session-bound thumbs feedback for assistant turns."},
    {"name": "markets", "description": "Supported regional markets, currencies, and stores."},
    {"name": "system", "description": "Operational health and readiness probes."},
]


class _LazyAppState(State):
    """Starlette State deferring heavy fallback adapter construction until read or lifespan."""

    def __init__(
        self,
        state: dict[str, Any] | None = None,
        *,
        lazy_builders: dict[str, Callable[[], Any]] | None = None,
    ) -> None:
        super().__init__(state)
        object.__setattr__(self, "_lazy_builders", dict(lazy_builders or {}))

    def __setattr__(self, key: Any, value: Any) -> None:
        builders: dict[str, Callable[[], Any]] = object.__getattribute__(self, "_lazy_builders")
        builders.pop(key, None)
        super().__setattr__(key, value)

    def _resolve(self, key: Any) -> Any:
        state_map: dict[str, Any] = object.__getattribute__(self, "_state")
        if key in state_map:
            return state_map[key]
        builders: dict[str, Callable[[], Any]] = object.__getattribute__(self, "_lazy_builders")
        builder = builders.get(key)
        if builder is not None:
            value = builder()
            builders.pop(key, None)
            state_map[key] = value
            return value
        raise KeyError(key)

    def __getattr__(self, key: Any) -> Any:
        try:
            return self._resolve(key)
        except KeyError:
            message = "'{}' object has no attribute '{}'"
            raise AttributeError(message.format(self.__class__.__name__, key)) from None

    def __getitem__(self, key: str) -> Any:
        return self._resolve(key)

    def peek_materialized(self, key: str) -> Any:
        """Return an already-materialized attribute without triggering lazy construction."""
        state_map: dict[str, Any] = object.__getattribute__(self, "_state")
        return state_map.get(key)


def _peek_state(application: FastAPI, key: str) -> Any:
    state = application.state
    if isinstance(state, _LazyAppState):
        return state.peek_materialized(key)
    return getattr(state, key, None)


def _describe_distributed_lock(lock: DistributedLock | None) -> str:
    """Return non-sensitive distributed-lock backend label."""
    if lock is None:
        return "disabled"
    if isinstance(lock, RedisDistributedLock):
        return "redis"
    if isinstance(lock, InMemoryDistributedLock):
        return "memory"
    return "custom"


def _describe_rate_limiter(limiter: RateLimiter) -> tuple[str, bool]:
    """Return non-sensitive rate-limiter backend label and degradation status."""
    if isinstance(limiter, RedisSlidingWindowRateLimiter):
        return "redis", limiter.is_degraded
    if isinstance(limiter, SlidingWindowRateLimiter):
        return "memory", False
    return "custom", bool(getattr(limiter, "is_degraded", False))


def _describe_session_repository(
    repo: SessionRepository,
    settings: AppSettings,
) -> tuple[str, bool]:
    """Return non-sensitive session backend label and degradation status."""
    if hasattr(repo, "backend_name") and hasattr(repo, "is_degraded"):
        return str(repo.backend_name), bool(repo.is_degraded)
    if isinstance(repo, SQLAlchemySessionRepository):
        lowered = settings.database_url.strip().lower()
        backend = "postgresql" if lowered.startswith("postgresql+") else "sqlite"
        return backend, False
    if isinstance(repo, InMemorySessionStore):
        return "memory", False
    return "custom", False


async def _safe_close_resource(resource: object | None, *, settings: AppSettings) -> None:
    """Close or dispose an owned async/sync adapter safely without leaking credentials."""
    if resource is None:
        return
    closer = getattr(resource, "aclose", None)
    if not callable(closer):
        closer = getattr(resource, "close", None)
    if not callable(closer):
        return
    try:
        result = closer()
        if inspect.isawaitable(result):
            await result
    except Exception as exc:
        safe_reason = scrub_error_text(str(exc), settings=settings)
        logger.warning(
            "Error closing %s during shutdown: %s",
            type(resource).__name__,
            safe_reason,
        )


@asynccontextmanager
async def _lifespan(application: FastAPI) -> AsyncIterator[None]:
    """Upgrade async cache, initialize session storage with fallback, and close owned adapters."""
    settings: AppSettings = application.state.settings
    shared_http_client: httpx.AsyncClient | None = (
        httpx.AsyncClient()
        if (
            application.state._owns_catalog_provider
            or application.state._owns_llm_client
            or application.state._owns_telemetry_tracer
        )
        else None
    )

    try:
        circuit_breakers: CircuitBreakerRegistry = getattr(
            application.state,
            "circuit_breakers",
            CircuitBreakerRegistry.from_settings(settings),
        )
        application.state.circuit_breakers = circuit_breakers

        if application.state._owns_cache_store and application.state._owns_catalog_provider:
            previous_catalog = _peek_state(application, "catalog_provider")
            previous_cache = _peek_state(application, "cache_store")
            upgraded_cache = await create_cache_store(settings)
            application.state.cache_store = upgraded_cache
            if isinstance(upgraded_cache, RedisCacheStore):
                application.state.cache_backend = "redis"
                application.state.cache_degraded = False
            else:
                application.state.cache_backend = "memory"
                application.state.cache_degraded = bool(settings.redis_url)
            shared_redis_for_lock = (
                upgraded_cache._client if isinstance(upgraded_cache, RedisCacheStore) else None
            )
            if application.state._owns_distributed_lock:
                previous_lock = _peek_state(application, "distributed_lock")
                upgraded_lock = create_distributed_lock(
                    settings,
                    redis_client=shared_redis_for_lock,
                )
                application.state.distributed_lock = upgraded_lock
                application.state.distributed_lock_backend = _describe_distributed_lock(
                    upgraded_lock
                )
                await _safe_close_resource(previous_lock, settings=settings)
            application.state.catalog_provider = create_catalog_provider(
                settings,
                cache=upgraded_cache,
                http_client=shared_http_client,
                circuit_breakers=circuit_breakers,
                distributed_lock=application.state.distributed_lock,
            )
            await _safe_close_resource(previous_catalog, settings=settings)
            await _safe_close_resource(previous_cache, settings=settings)

        if application.state._owns_llm_client:
            previous_llm = _peek_state(application, "llm_client")
            application.state.llm_client = create_llm_client(
                settings,
                http_client=shared_http_client,
                circuit_breakers=circuit_breakers,
            )
            await _safe_close_resource(previous_llm, settings=settings)

        if application.state._owns_telemetry_tracer:
            previous_tracer = _peek_state(application, "telemetry_tracer")
            application.state.telemetry_tracer = create_telemetry_tracer(
                settings,
                http_client=shared_http_client,
            )
            await _safe_close_resource(previous_tracer, settings=settings)

        repo: SessionRepository = application.state.session_repository
        init_fn = getattr(repo, "initialize", None)
        if callable(init_fn):
            try:
                init_result = init_fn()
                if inspect.isawaitable(init_result):
                    await init_result
            except (SessionStoreError, OSError, TimeoutError, ValueError, RuntimeError) as exc:
                safe_reason = scrub_error_text(str(exc), settings=settings)
                logger.warning(
                    "Session storage initialization failed; falling back to memory: %s",
                    safe_reason,
                )
                if application.state._owns_session_repository:
                    await _safe_close_resource(repo, settings=settings)
                fallback_repo = InMemorySessionStore(max_turns=settings.session_max_turns)
                await fallback_repo.initialize()
                application.state.session_repository = fallback_repo
                application.state._owns_session_repository = True
                application.state.session_backend = "memory"
                application.state.session_degraded = True
            else:
                backend_name, is_degraded = _describe_session_repository(repo, settings)
                application.state.session_backend = backend_name
                application.state.session_degraded = is_degraded

        active_repo: SessionRepository = application.state.session_repository
        purge_fn = getattr(active_repo, "purge_expired_sessions", None)
        if callable(purge_fn):
            try:
                purge_result = purge_fn()
                purged_count = (
                    await purge_result if inspect.isawaitable(purge_result) else purge_result
                )
                if isinstance(purged_count, int) and purged_count > 0:
                    logger.info(
                        "Purged %d expired session(s) during startup maintenance",
                        purged_count,
                    )
            except Exception as exc:
                safe_reason = scrub_error_text(f"{type(exc).__name__}: {exc}", settings=settings)
                logger.warning(
                    "Best-effort startup session purge failed cleanly: %s",
                    safe_reason,
                )
            else:
                backend_name, is_degraded = _describe_session_repository(active_repo, settings)
                application.state.session_backend = backend_name
                application.state.session_degraded = is_degraded

        if application.state._owns_rate_limiter:
            previous_rate_limiter = application.state.rate_limiter
            shared_redis_client = (
                application.state.cache_store._client
                if isinstance(application.state.cache_store, RedisCacheStore)
                else None
            )
            upgraded_rate_limiter = await create_rate_limiter(
                settings,
                redis_client=shared_redis_client,
            )
            application.state.rate_limiter = upgraded_rate_limiter
            if isinstance(upgraded_rate_limiter, RedisSlidingWindowRateLimiter):
                application.state.rate_limiter_backend = "redis"
                application.state.rate_limiter_degraded = upgraded_rate_limiter.is_degraded
            else:
                application.state.rate_limiter_backend = "memory"
                application.state.rate_limiter_degraded = bool(
                    settings.redis_url and settings.rate_limit_rpm > 0
                )
            await _safe_close_resource(previous_rate_limiter, settings=settings)

        shared_redis_client = (
            application.state.cache_store._client
            if isinstance(application.state.cache_store, RedisCacheStore)
            else None
        )
        if application.state._owns_daily_quota_store:
            previous_quota_store = application.state.daily_quota_store
            application.state.daily_quota_store = await create_quota_store(
                settings,
                redis_client=shared_redis_client,
            )
            await _safe_close_resource(previous_quota_store, settings=settings)

        if application.state._owns_spend_ledger:
            previous_spend_ledger = application.state.spend_ledger
            application.state.spend_ledger = await create_spend_ledger(
                settings,
                redis_client=shared_redis_client,
            )
            await _safe_close_resource(previous_spend_ledger, settings=settings)

        active_rate_limiter: RateLimiter = application.state.rate_limiter
        structlog.get_logger("commerce_ai.ratelimit").info(
            "rate_limiter_initialized",
            backend=application.state.rate_limiter_backend,
            degraded=application.state.rate_limiter_degraded,
            limit_rpm=active_rate_limiter.limit_rpm,
            key_prefix=settings.rate_limit_key_prefix,
            cooldown_seconds=settings.rate_limit_redis_cooldown_seconds,
        )
        structlog.get_logger("commerce_ai.lock").info(
            "distributed_lock_initialized",
            backend=application.state.distributed_lock_backend,
            ttl_ms=settings.distributed_lock_ttl_ms,
            key_prefix=settings.distributed_lock_key_prefix,
        )

        if application.state._owns_workflow:
            active_response_cache = (
                application.state.cache_store if settings.response_cache_enabled else None
            )
            application.state.workflow = ShoppingAssistantWorkflow(
                settings=settings,
                catalog_provider=application.state.catalog_provider,
                session_repository=application.state.session_repository,
                llm_client=application.state.llm_client,
                scoring_config=settings.scoring,
                telemetry_tracer=application.state.telemetry_tracer,
                response_cache=active_response_cache,
            )

        yield
    finally:
        if application.state._owns_spend_ledger:
            await _safe_close_resource(_peek_state(application, "spend_ledger"), settings=settings)
        if application.state._owns_daily_quota_store:
            await _safe_close_resource(
                _peek_state(application, "daily_quota_store"), settings=settings
            )
        if application.state._owns_rate_limiter:
            await _safe_close_resource(_peek_state(application, "rate_limiter"), settings=settings)
        if application.state._owns_catalog_provider:
            await _safe_close_resource(
                _peek_state(application, "catalog_provider"), settings=settings
            )
        if application.state._owns_distributed_lock:
            await _safe_close_resource(
                _peek_state(application, "distributed_lock"), settings=settings
            )
        if application.state._owns_cache_store:
            await _safe_close_resource(_peek_state(application, "cache_store"), settings=settings)
        if application.state._owns_llm_client:
            await _safe_close_resource(_peek_state(application, "llm_client"), settings=settings)
        if application.state._owns_telemetry_tracer:
            await _safe_close_resource(
                _peek_state(application, "telemetry_tracer"), settings=settings
            )
        if shared_http_client is not None:
            await _safe_close_resource(shared_http_client, settings=settings)
        if application.state._owns_session_repository:
            await _safe_close_resource(
                _peek_state(application, "session_repository"), settings=settings
            )


def create_app(
    settings: AppSettings | None = None,
    *,
    catalog_provider: CatalogProvider | None = None,
    llm_client: LLMClient | None = None,
    session_repository: SessionRepository | None = None,
    workflow: ShoppingAssistantWorkflow | None = None,
    telemetry_tracer: TelemetryTracer | None = None,
    rate_limiter: RateLimiter | None = None,
    session_signer: SessionTokenSigner | None = None,
    daily_quota_store: DailyQuotaStore | None = None,
    spend_ledger: SpendLedger | None = None,
    circuit_breakers: CircuitBreakerRegistry | None = None,
    distributed_lock: DistributedLock | None = None,
) -> FastAPI:
    """Create and configure the versioned FastAPI service with optional injected adapters."""
    if settings is not None:
        resolved_settings = settings
    else:
        try:
            resolved_settings = AppSettings()
        except (ValidationError, ValueError) as exc:
            safe_message = (
                scrub_sensitive_text(
                    str(exc),
                    extra_secrets=collect_env_secrets(),
                    strip_traceback=True,
                )
                or "Invalid application configuration."
            )
            raise ValueError(f"Invalid application configuration: {safe_message}") from None
    configure_logging(resolved_settings)
    resolved_circuit_breakers = (
        circuit_breakers
        if circuit_breakers is not None
        else CircuitBreakerRegistry.from_settings(resolved_settings)
    )

    owns_cache_store = catalog_provider is None
    owns_catalog_provider = catalog_provider is None
    owns_distributed_lock = catalog_provider is None and distributed_lock is None
    owns_llm_client = llm_client is None and workflow is None
    owns_session_repository = session_repository is None
    owns_workflow = workflow is None
    owns_telemetry_tracer = telemetry_tracer is None
    owns_rate_limiter = rate_limiter is None
    owns_daily_quota_store = daily_quota_store is None
    owns_spend_ledger = spend_ledger is None

    resolved_cache_store: CacheStore | None
    resolved_distributed_lock: DistributedLock | None
    if catalog_provider is not None:
        resolved_cache_store = None
        resolved_distributed_lock = distributed_lock
        cache_backend = "custom"
    else:
        resolved_cache_store = InMemoryTTLCache()
        resolved_distributed_lock = (
            distributed_lock
            if distributed_lock is not None
            else create_distributed_lock(resolved_settings)
        )
        cache_backend = "memory"
    distributed_lock_backend = _describe_distributed_lock(resolved_distributed_lock)

    resolved_session_repo = (
        session_repository
        if session_repository is not None
        else create_session_repository(resolved_settings)
    )
    session_backend, session_degraded = _describe_session_repository(
        resolved_session_repo,
        resolved_settings,
    )

    resolved_rate_limiter: RateLimiter = (
        rate_limiter
        if rate_limiter is not None
        else SlidingWindowRateLimiter(limit_rpm=resolved_settings.rate_limit_rpm)
    )
    rate_limiter_backend, rate_limiter_degraded = _describe_rate_limiter(resolved_rate_limiter)

    resolved_session_signer = (
        session_signer
        if session_signer is not None
        else SessionTokenSigner.from_settings(resolved_settings)
    )
    resolved_quota_store: DailyQuotaStore = (
        daily_quota_store if daily_quota_store is not None else InMemoryDailyQuotaStore()
    )
    if spend_ledger is not None:
        resolved_spend_ledger: SpendLedger = spend_ledger
    elif resolved_settings.app_env in {"staging", "production"}:
        init_reason = (
            f"redis_url not configured in {resolved_settings.app_env}"
            if not resolved_settings.redis_url
            else "spend_ledger_not_initialized"
        )
        resolved_spend_ledger = FailClosedSpendLedger(reason=init_reason)
    else:
        resolved_spend_ledger = InMemorySpendLedger()

    application = FastAPI(
        title="AI for E-Commerce API",
        version=_APP_VERSION,
        description=(
            "Versioned REST API for regional Noon & Amazon shopping search, "
            "deterministic Top-3 value ranking, and bounded LangGraph conversations."
        ),
        openapi_tags=_OPENAPI_TAGS,
        lifespan=_lifespan,
    )

    lazy_builders: dict[str, Callable[[], Any]] = {}
    if catalog_provider is None:
        lazy_builders["catalog_provider"] = lambda: create_catalog_provider(
            resolved_settings,
            cache=application.state.cache_store,
            circuit_breakers=resolved_circuit_breakers,
            distributed_lock=application.state.distributed_lock,
        )
    if owns_llm_client:
        lazy_builders["llm_client"] = lambda: create_llm_client(
            resolved_settings,
            circuit_breakers=resolved_circuit_breakers,
        )
    if owns_telemetry_tracer:
        lazy_builders["telemetry_tracer"] = lambda: create_telemetry_tracer(resolved_settings)
    if owns_workflow:
        lazy_builders["workflow"] = lambda: ShoppingAssistantWorkflow(
            settings=resolved_settings,
            catalog_provider=application.state.catalog_provider,
            session_repository=application.state.session_repository,
            llm_client=application.state.llm_client,
            scoring_config=resolved_settings.scoring,
            telemetry_tracer=application.state.telemetry_tracer,
            response_cache=(
                application.state.cache_store if resolved_settings.response_cache_enabled else None
            ),
        )

    application.state = _LazyAppState(lazy_builders=lazy_builders)

    application.state.settings = resolved_settings
    application.state.cache_store = resolved_cache_store
    application.state.feedback_store = InMemoryTTLCache(max_entries=10_000)
    application.state.cache_backend = cache_backend
    application.state.cache_degraded = False
    application.state.distributed_lock = resolved_distributed_lock
    application.state.distributed_lock_backend = distributed_lock_backend
    if catalog_provider is not None:
        application.state.catalog_provider = catalog_provider
    if llm_client is not None:
        application.state.llm_client = llm_client
    elif workflow is not None:
        application.state.llm_client = None
    application.state.session_repository = resolved_session_repo
    application.state.session_backend = session_backend
    application.state.session_degraded = session_degraded
    if telemetry_tracer is not None:
        application.state.telemetry_tracer = telemetry_tracer
    application.state.rate_limiter = resolved_rate_limiter
    application.state.rate_limiter_backend = rate_limiter_backend
    application.state.rate_limiter_degraded = rate_limiter_degraded
    application.state.session_signer = resolved_session_signer
    application.state.daily_quota_store = resolved_quota_store
    application.state.spend_ledger = resolved_spend_ledger
    application.state.circuit_breakers = resolved_circuit_breakers
    if workflow is not None:
        application.state.workflow = workflow

    application.state._owns_cache_store = owns_cache_store
    application.state._owns_catalog_provider = owns_catalog_provider
    application.state._owns_distributed_lock = owns_distributed_lock
    application.state._owns_llm_client = owns_llm_client
    application.state._owns_session_repository = owns_session_repository
    application.state._owns_telemetry_tracer = owns_telemetry_tracer
    application.state._owns_rate_limiter = owns_rate_limiter
    application.state._owns_daily_quota_store = owns_daily_quota_store
    application.state._owns_spend_ledger = owns_spend_ledger
    application.state._owns_workflow = owns_workflow

    register_exception_handlers(application)
    configure_middleware(application, resolved_settings, rate_limiter=resolved_rate_limiter)
    application.include_router(api_router)
    return application


app = create_app()
