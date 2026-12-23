"""FastAPI application factory, resilient async lifespan, and ASGI entrypoint."""

import asyncio
import inspect
import logging
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx
import structlog
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError
from starlette.datastructures import Headers, MutableHeaders, State
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from commerce_ai.adapters.cache.factory import create_cache_store
from commerce_ai.adapters.cache.memory import InMemoryTTLCache
from commerce_ai.adapters.cache.redis_store import (
    DEFAULT_REDIS_MAX_CONNECTIONS,
    DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS,
    RedisCacheStore,
    create_shared_redis_client,
    extract_secret_password,
    namespace_redis_key_prefix,
    sanitize_redis_text,
)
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
from commerce_ai.adapters.quota.redis_store import (
    FailClosedSpendLedger,
    RedisDailyQuotaStore,
    RedisSpendLedger,
)
from commerce_ai.adapters.ratelimit.factory import create_rate_limiter
from commerce_ai.adapters.ratelimit.redis_limiter import RedisSlidingWindowRateLimiter
from commerce_ai.adapters.session.factory import create_session_repository
from commerce_ai.adapters.session.memory import InMemorySessionStore
from commerce_ai.adapters.session.sqlalchemy_repo import SQLAlchemySessionRepository
from commerce_ai.agent.graph import ShoppingAssistantWorkflow
from commerce_ai.api.errors import register_exception_handlers, scrub_error_text
from commerce_ai.api.middleware import (
    MIN_PRODUCTION_BETA_INVITE_CODE_LEN,
    SlidingWindowRateLimiter,
    configure_middleware,
    has_sufficient_beta_code_entropy,
)
from commerce_ai.api.routes import router as api_router
from commerce_ai.api.schemas import ErrorResponse
from commerce_ai.api.session_tokens import SessionTokenSigner
from commerce_ai.api.sse import _BACKGROUND_STREAM_TASKS
from commerce_ai.config.settings import (
    AppSettings,
    collect_env_secrets,
    redact_url_password,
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
from commerce_ai.domain.telemetry import derive_telemetry_hmac_key_from_settings

logger = logging.getLogger(__name__)
_SPEND_LIFESPAN_LOGGER = structlog.get_logger("commerce_ai.adapters.quota")
_DEFAULT_CREATE_CACHE_STORE = create_cache_store

_APP_VERSION = "0.1.0-rc3"
_FEEDBACK_MEMORY_MAX_ENTRIES = 10_000
_CACHE_MEMORY_MAX_ENTRIES = 1024
_MAX_REQUEST_BODY_BYTES = 64 * 1024  # 64 KiB defense-in-depth HTTP body cap (F-22)
_HTTPX_POOL_LIMITS = httpx.Limits(
    max_connections=100,
    max_keepalive_connections=40,
)
_STREAM_DRAIN_TIMEOUT_SECONDS = 10.0
_OPENAPI_TAGS: list[dict[str, Any]] = [
    {"name": "chat", "description": "Multi-turn Arabic/English shopping assistant workflow."},
    {"name": "search", "description": "Direct zero-LLM deterministic Top-3 catalog search."},
    {"name": "feedback", "description": "Session-bound thumbs feedback for assistant turns."},
    {"name": "markets", "description": "Supported regional markets, currencies, and stores."},
    {"name": "system", "description": "Operational health and readiness probes."},
]


class _SecurityHeadersMiddleware:
    """Lightweight ASGI middleware attaching defense-in-depth security headers (F-22)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def _send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.setdefault("X-Content-Type-Options", "nosniff")
                headers.setdefault("X-Frame-Options", "DENY")
                headers.setdefault("Referrer-Policy", "no-referrer")
            await send(message)

        await self.app(scope, receive, _send_wrapper)


class _MaxRequestBodySizeMiddleware:
    """ASGI middleware rejecting HTTP request bodies above 64 KiB cleanly with HTTP 413."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        max_body_bytes: int = _MAX_REQUEST_BODY_BYTES,
    ) -> None:
        self.app = app
        self._max_body_bytes = max_body_bytes

    def _build_413_response(self, scope: Scope) -> JSONResponse:
        state = scope.get("state")
        state_id = state.get("request_id") if isinstance(state, dict) else None
        request_id = state_id if isinstance(state_id, str) and state_id else str(uuid.uuid4())
        envelope = ErrorResponse(
            error_code="payload_too_large",
            message="Request payload exceeds the maximum allowed size of 64 KiB.",
            retriable=False,
            request_id=request_id,
            details=None,
        )
        return JSONResponse(
            status_code=413,
            content=envelope.model_dump(mode="json"),
            headers={
                "X-Request-ID": request_id,
                "Cache-Control": "no-store",
            },
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        raw_content_length = headers.get("content-length")
        if raw_content_length is not None:
            try:
                declared_length = int(raw_content_length.strip())
            except ValueError:
                declared_length = -1
            if declared_length > self._max_body_bytes:
                response = self._build_413_response(scope)
                await response(scope, receive, send)
                return

        method = str(scope.get("method", "GET")).upper()
        has_body_headers = (
            raw_content_length is not None or headers.get("transfer-encoding") is not None
        )
        if method in {"GET", "HEAD", "OPTIONS"} and not has_body_headers:
            await self.app(scope, receive, send)
            return

        body_chunks = bytearray()
        while True:
            message = await receive()
            msg_type = message["type"]
            if msg_type == "http.disconnect":
                return
            if msg_type == "http.request":
                chunk = message.get("body", b"")
                if isinstance(chunk, (bytes, bytearray)):
                    body_chunks.extend(chunk)
                    if len(body_chunks) > self._max_body_bytes:
                        response = self._build_413_response(scope)
                        await response(scope, receive, send)
                        return
                if not message.get("more_body", False):
                    break
            else:
                break

        buffered_body = bytes(body_chunks)
        body_delivered = False

        async def _replay_receive() -> Message:
            nonlocal body_delivered
            if not body_delivered:
                body_delivered = True
                return {
                    "type": "http.request",
                    "body": buffered_body,
                    "more_body": False,
                }
            return await receive()

        await self.app(scope, _replay_receive, send)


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


async def _drain_background_stream_tasks(
    *,
    timeout_seconds: float = _STREAM_DRAIN_TIMEOUT_SECONDS,
    settings: AppSettings,
) -> None:
    """Await in-flight detached SSE background tasks before closing shared adapters (F-56)."""
    pending = [task for task in tuple(_BACKGROUND_STREAM_TASKS) if not task.done()]
    if not pending:
        return
    done, still_pending = await asyncio.wait(pending, timeout=timeout_seconds)
    for finished_task in done:
        if finished_task.cancelled():
            continue
        try:
            exc = finished_task.exception()
        except asyncio.CancelledError:
            continue
        if exc is not None:
            safe_reason = scrub_error_text(f"{type(exc).__name__}: {exc}", settings=settings)
            logger.warning(
                "Background SSE stream task finished with error during shutdown: %s",
                safe_reason,
            )
    if still_pending:
        logger.warning(
            "Cancelling %d background SSE stream task(s) still running after %.2fs drain timeout",
            len(still_pending),
            timeout_seconds,
        )
        for task in still_pending:
            task.cancel()
        await asyncio.gather(*still_pending, return_exceptions=True)


@asynccontextmanager
async def _lifespan(application: FastAPI) -> AsyncIterator[None]:
    """Upgrade async cache, initialize session storage with fallback, and close owned adapters."""
    settings: AppSettings = application.state.settings
    shared_http_client: httpx.AsyncClient | None = (
        httpx.AsyncClient(limits=_HTTPX_POOL_LIMITS)
        if (
            application.state._owns_catalog_provider
            or application.state._owns_llm_client
            or application.state._owns_telemetry_tracer
        )
        else None
    )
    application.state._shared_http_client = shared_http_client
    owned_shared_redis: Redis | None = None
    application.state._shared_redis_client = None

    try:
        circuit_breakers: CircuitBreakerRegistry = getattr(
            application.state,
            "circuit_breakers",
            CircuitBreakerRegistry.from_settings(settings),
        )
        application.state.circuit_breakers = circuit_breakers
        telemetry_hmac_key = derive_telemetry_hmac_key_from_settings(settings)

        cache_env_prefix = f"commerce_ai:{settings.app_env}"
        lock_env_prefix = namespace_redis_key_prefix(
            settings.distributed_lock_key_prefix,
            settings.app_env,
        )
        rl_env_prefix = namespace_redis_key_prefix(
            settings.rate_limit_key_prefix,
            settings.app_env,
        )
        quota_env_prefix = namespace_redis_key_prefix(
            settings.quota_key_prefix,
            settings.app_env,
        )
        spend_env_prefix = namespace_redis_key_prefix(
            settings.spend_ledger_key_prefix,
            settings.app_env,
        )
        lock_settings = settings.model_copy(update={"distributed_lock_key_prefix": lock_env_prefix})

        # F-56: Build ONE shared aioredis pool (max_connections=50) across cache, feedback,
        # distributed lock, rate limiter, quota store, and spend ledger (unless tests monkeypatched
        # create_cache_store directly).
        cache_factory_patched = create_cache_store is not _DEFAULT_CREATE_CACHE_STORE
        needs_redis_pool = bool(settings.redis_url) and (
            application.state._owns_cache_store
            or application.state._owns_distributed_lock
            or (application.state._owns_rate_limiter and settings.rate_limit_rpm > 0)
            or application.state._owns_daily_quota_store
            or application.state._owns_spend_ledger
        )
        shared_redis_client: Redis | None = None
        shared_redis_healthy = False
        shared_redis_ping_error: str | None = None
        shared_redis_config_error: str | None = None

        if needs_redis_pool and not cache_factory_patched and settings.redis_url:
            secret_pw = extract_secret_password(settings.redis_url)
            redacted_url = redact_url_password(settings.redis_url)
            try:
                owned_shared_redis = create_shared_redis_client(
                    settings.redis_url,
                    max_connections=DEFAULT_REDIS_MAX_CONNECTIONS,
                    socket_connect_timeout=DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS,
                    socket_timeout=DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS,
                )
            except ValueError as exc:
                safe_reason = sanitize_redis_text(str(exc), secret_pw) or type(exc).__name__
                shared_redis_config_error = safe_reason
                logger.warning(
                    "Invalid shared Redis pool configuration at %s; using fallback adapters (%s)",
                    redacted_url,
                    safe_reason,
                )
            else:
                shared_redis_client = owned_shared_redis
                application.state._shared_redis_client = owned_shared_redis
                try:
                    ping_res = owned_shared_redis.ping()
                    if inspect.isawaitable(ping_res):
                        await asyncio.wait_for(
                            ping_res,
                            timeout=DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS,
                        )
                    shared_redis_healthy = True
                except (RedisError, OSError, TimeoutError, RuntimeError) as exc:
                    shared_redis_healthy = False
                    shared_redis_ping_error = (
                        sanitize_redis_text(str(exc), secret_pw) or type(exc).__name__
                    )
                    logger.warning(
                        "Shared Redis pool unreachable at startup (%s); starting degraded with "
                        "circuit breakers open for recovery probing: %s",
                        redacted_url,
                        shared_redis_ping_error,
                    )

        if application.state._owns_cache_store and application.state._owns_catalog_provider:
            previous_catalog = _peek_state(application, "catalog_provider")
            previous_cache = _peek_state(application, "cache_store")
            if cache_factory_patched:
                upgraded_cache = await create_cache_store(settings)
                if isinstance(upgraded_cache, RedisCacheStore):
                    shared_redis_client = upgraded_cache._client
                    shared_redis_healthy = not upgraded_cache.is_degraded
            elif shared_redis_client is not None:
                upgraded_cache = RedisCacheStore(
                    client=shared_redis_client,
                    redis_url=settings.redis_url,
                    operation_timeout_seconds=DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS,
                    key_prefix=cache_env_prefix,
                    cooldown_seconds=settings.quota_redis_cooldown_seconds,
                    initial_circuit_open=not shared_redis_healthy,
                    enable_memory_fallback=True,
                    fallback_max_entries=_CACHE_MEMORY_MAX_ENTRIES,
                )
            else:
                upgraded_cache = InMemoryTTLCache(max_entries=_CACHE_MEMORY_MAX_ENTRIES)

            application.state.cache_store = upgraded_cache
            if isinstance(upgraded_cache, RedisCacheStore):
                application.state.cache_backend = (
                    "memory" if upgraded_cache.is_degraded else "redis"
                )
                application.state.cache_degraded = upgraded_cache.is_degraded
            else:
                application.state.cache_backend = "memory"
                application.state.cache_degraded = bool(settings.redis_url)

            # F-50: Dedicated feedback binding store (shared Redis pool when available,
            # with its own isolated 10,000-entry runtime fallback never sharing L1/L2 memory).
            if shared_redis_client is not None and not cache_factory_patched:
                application.state.feedback_store = RedisCacheStore(
                    client=shared_redis_client,
                    redis_url=settings.redis_url,
                    operation_timeout_seconds=DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS,
                    key_prefix=cache_env_prefix,
                    cooldown_seconds=settings.quota_redis_cooldown_seconds,
                    initial_circuit_open=not shared_redis_healthy,
                    enable_memory_fallback=True,
                    fallback_max_entries=_FEEDBACK_MEMORY_MAX_ENTRIES,
                )

            shared_redis_for_lock = (
                shared_redis_client
                if shared_redis_client is not None
                else (
                    upgraded_cache._client if isinstance(upgraded_cache, RedisCacheStore) else None
                )
            )
            if application.state._owns_distributed_lock:
                previous_lock = _peek_state(application, "distributed_lock")
                upgraded_lock = create_distributed_lock(
                    lock_settings,
                    redis_client=shared_redis_for_lock,
                )
                if (
                    isinstance(upgraded_lock, RedisDistributedLock)
                    and not shared_redis_healthy
                    and not cache_factory_patched
                ):
                    upgraded_lock.open_circuit()
                application.state.distributed_lock = upgraded_lock
                application.state.distributed_lock_backend = _describe_distributed_lock(
                    upgraded_lock
                )
                await _safe_close_resource(previous_lock, settings=settings)
            application.state.catalog_provider = create_catalog_provider(
                lock_settings,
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
            if settings.rate_limit_rpm <= 0:
                upgraded_rate_limiter: RateLimiter = SlidingWindowRateLimiter(
                    limit_rpm=0,
                    hmac_key=telemetry_hmac_key,
                )
            elif shared_redis_client is not None and not cache_factory_patched:
                upgraded_rate_limiter = RedisSlidingWindowRateLimiter(
                    client=shared_redis_client,
                    redis_url=settings.redis_url,
                    limit_rpm=settings.rate_limit_rpm,
                    key_prefix=rl_env_prefix,
                    cooldown_seconds=settings.rate_limit_redis_cooldown_seconds,
                    operation_timeout_seconds=DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS,
                    initial_circuit_open=not shared_redis_healthy,
                    hmac_key=telemetry_hmac_key,
                )
            elif shared_redis_config_error is not None:
                upgraded_rate_limiter = SlidingWindowRateLimiter(
                    limit_rpm=settings.rate_limit_rpm,
                    hmac_key=telemetry_hmac_key,
                )
            else:
                rl_settings = settings.model_copy(update={"rate_limit_key_prefix": rl_env_prefix})
                upgraded_rate_limiter = await create_rate_limiter(
                    rl_settings,
                    redis_client=shared_redis_client,
                    ping_timeout_seconds=DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS,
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

        if application.state._owns_daily_quota_store:
            previous_quota_store = application.state.daily_quota_store
            if shared_redis_client is not None and not cache_factory_patched:
                application.state.daily_quota_store = RedisDailyQuotaStore(
                    client=shared_redis_client,
                    redis_url=settings.redis_url,
                    key_prefix=quota_env_prefix,
                    cooldown_seconds=settings.quota_redis_cooldown_seconds,
                    operation_timeout_seconds=DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS,
                    initial_circuit_open=not shared_redis_healthy,
                    hmac_key=telemetry_hmac_key,
                )
            else:
                application.state.daily_quota_store = await create_quota_store(
                    settings,
                    redis_client=shared_redis_client,
                    ping_timeout_seconds=DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS,
                    operation_timeout_seconds=DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS,
                )
            await _safe_close_resource(previous_quota_store, settings=settings)

        if application.state._owns_spend_ledger:
            previous_spend_ledger = application.state.spend_ledger
            if shared_redis_client is not None and not cache_factory_patched:
                ledger = RedisSpendLedger(
                    client=shared_redis_client,
                    redis_url=settings.redis_url,
                    key_prefix=spend_env_prefix,
                    cooldown_seconds=settings.quota_redis_cooldown_seconds,
                    operation_timeout_seconds=DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS,
                    initial_circuit_open=not shared_redis_healthy,
                )
                if not shared_redis_healthy:
                    _SPEND_LIFESPAN_LOGGER.error(
                        "spend_ledger_unavailable",
                        stage="startup_ping",
                        app_env=settings.app_env,
                        target=redact_url_password(settings.redis_url) or "shared Redis client",
                        reason=shared_redis_ping_error or "startup_ping_failed",
                        detail="Spend ledger unavailable at startup; spend checks will fail closed",
                    )
                application.state.spend_ledger = ledger
            elif shared_redis_config_error is not None:
                redacted = redact_url_password(settings.redis_url) or "invalid_url"
                _SPEND_LIFESPAN_LOGGER.error(
                    "spend_ledger_unavailable",
                    stage="startup_config",
                    app_env=settings.app_env,
                    target=redacted,
                    reason=shared_redis_config_error,
                    detail=(
                        "Spend ledger unavailable due to invalid Redis configuration; "
                        "failing closed"
                    ),
                )
                application.state.spend_ledger = FailClosedSpendLedger(
                    reason=f"invalid config ({redacted}): {shared_redis_config_error}"
                )
            else:
                application.state.spend_ledger = await create_spend_ledger(
                    settings,
                    redis_client=shared_redis_client,
                    ping_timeout_seconds=DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS,
                    operation_timeout_seconds=DEFAULT_REDIS_OPERATION_TIMEOUT_SECONDS,
                )
            await _safe_close_resource(previous_spend_ledger, settings=settings)

        active_rate_limiter: RateLimiter = application.state.rate_limiter
        structlog.get_logger("commerce_ai.ratelimit").info(
            "rate_limiter_initialized",
            backend=application.state.rate_limiter_backend,
            degraded=application.state.rate_limiter_degraded,
            limit_rpm=active_rate_limiter.limit_rpm,
            key_prefix=rl_env_prefix,
            cooldown_seconds=settings.rate_limit_redis_cooldown_seconds,
        )
        structlog.get_logger("commerce_ai.lock").info(
            "distributed_lock_initialized",
            backend=application.state.distributed_lock_backend,
            ttl_ms=settings.distributed_lock_ttl_ms,
            key_prefix=lock_env_prefix,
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
        drain_timeout = float(
            getattr(
                application.state,
                "_stream_drain_timeout_seconds",
                _STREAM_DRAIN_TIMEOUT_SECONDS,
            )
        )
        await _drain_background_stream_tasks(timeout_seconds=drain_timeout, settings=settings)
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
        if owned_shared_redis is not None:
            await _safe_close_resource(owned_shared_redis, settings=settings)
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
    if resolved_settings.app_env == "production" and resolved_settings.beta_access_enabled:
        raw_codes = (
            resolved_settings.beta_invite_codes.get_secret_value()
            if resolved_settings.beta_invite_codes is not None
            else ""
        )
        strong_codes = [
            part.strip() for part in raw_codes.split(",") if has_sufficient_beta_code_entropy(part)
        ]
        if not strong_codes:
            raise ValueError(
                "beta_invite_codes must contain at least one high-entropy invite code of at "
                f"least {MIN_PRODUCTION_BETA_INVITE_CODE_LEN} characters in production"
            )

    configure_logging(resolved_settings)
    telemetry_hmac_key = derive_telemetry_hmac_key_from_settings(resolved_settings)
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
        else SlidingWindowRateLimiter(
            limit_rpm=resolved_settings.rate_limit_rpm,
            hmac_key=telemetry_hmac_key,
        )
    )
    rate_limiter_backend, rate_limiter_degraded = _describe_rate_limiter(resolved_rate_limiter)

    resolved_session_signer = (
        session_signer
        if session_signer is not None
        else SessionTokenSigner.from_settings(resolved_settings)
    )
    resolved_quota_store: DailyQuotaStore = (
        daily_quota_store
        if daily_quota_store is not None
        else InMemoryDailyQuotaStore(hmac_key=telemetry_hmac_key)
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

    is_production = resolved_settings.app_env == "production"
    application = FastAPI(
        title="AI for E-Commerce API",
        version=resolved_settings.app_release,
        description=(
            "Versioned REST API for regional Noon & Amazon shopping search, "
            "deterministic Top-3 value ranking, and bounded LangGraph conversations."
        ),
        openapi_tags=_OPENAPI_TAGS,
        docs_url=None if is_production else "/docs",
        redoc_url=None if is_production else "/redoc",
        openapi_url=None if is_production else "/openapi.json",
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
    application.state.startup_failed = False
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
    application.add_middleware(
        _MaxRequestBodySizeMiddleware,
        max_body_bytes=_MAX_REQUEST_BODY_BYTES,
    )
    configure_middleware(application, resolved_settings, rate_limiter=resolved_rate_limiter)
    application.add_middleware(_SecurityHeadersMiddleware)
    application.include_router(api_router)
    return application


app = create_app()
