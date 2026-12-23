"""Session repository factory providing automatic InMemorySessionStore degradation."""

import asyncio
import inspect
import logging
import math
import time
from collections.abc import Awaitable, Callable
from typing import Literal, TypeVar

from pydantic import SecretStr

from commerce_ai.adapters.session.memory import InMemorySessionStore
from commerce_ai.adapters.session.sqlalchemy_repo import (
    SessionDataError,
    SQLAlchemySessionRepository,
    extract_db_password,
    sanitize_db_text,
)
from commerce_ai.config.settings import AppSettings, redact_url_password
from commerce_ai.domain.errors import SessionStoreError
from commerce_ai.domain.models import SessionState
from commerce_ai.domain.resilience import get_current_deadline_budget

logger = logging.getLogger(__name__)

SessionBackendName = Literal["sqlite", "postgresql", "memory"]
_T = TypeVar("_T")
_LAZY_INIT_BUDGET_CAP_SECONDS = 0.75


def _detect_backend_name(database_url: str) -> SessionBackendName | None:
    lowered = database_url.strip().lower()
    if lowered.startswith("sqlite+"):
        return "sqlite"
    if lowered.startswith("postgresql+"):
        return "postgresql"
    return None


class ResilientSessionRepository:
    """SessionRepository wrapper that fails over transparently to InMemorySessionStore."""

    def __init__(
        self,
        *,
        primary: SQLAlchemySessionRepository | None,
        fallback: InMemorySessionStore,
        primary_backend: SessionBackendName,
        redacted_url: str | None = None,
        secret_password: SecretStr | None = None,
        raw_url: str | None = None,
        recovery_cooldown_seconds: float = 30.0,
        operation_timeout_seconds: float = 0.25,
        init_timeout_seconds: float = 2.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if not math.isfinite(operation_timeout_seconds) or operation_timeout_seconds <= 0.0:
            raise ValueError("operation_timeout_seconds must be finite and positive")
        if not math.isfinite(init_timeout_seconds) or init_timeout_seconds <= 0.0:
            raise ValueError("init_timeout_seconds must be finite and positive")
        self._primary = primary
        self._fallback = fallback
        self._primary_backend: SessionBackendName = primary_backend
        self._redacted_url = redacted_url or "<memory>"
        self._secret_password = secret_password
        self._raw_url = raw_url
        self._recovery_cooldown_seconds = max(0.0, recovery_cooldown_seconds)
        self._operation_timeout_seconds = float(operation_timeout_seconds)
        self._init_timeout_seconds = float(init_timeout_seconds)
        self._clock: Callable[[], float] = clock if clock is not None else time.monotonic
        self._degraded_at: float | None = None
        self._is_degraded = primary is None
        self._probe_in_flight: bool = False
        self._needs_primary_init: bool = False
        self._backend_name: SessionBackendName = "memory" if primary is None else primary_backend

    @property
    def backend_name(self) -> SessionBackendName:
        """Return active backend name without exposing connection strings."""
        return self._backend_name

    @property
    def is_degraded(self) -> bool:
        """Return True when the repository has degraded to InMemorySessionStore."""
        return self._is_degraded

    def _sanitize_exception(self, exc: Exception) -> str:
        raw = str(exc) or type(exc).__name__
        return sanitize_db_text(
            raw,
            self._secret_password,
            raw_url=self._raw_url,
        )

    def _degrade(self, operation: str, exc: Exception, *, is_probe: bool = False) -> None:
        safe_reason = self._sanitize_exception(exc)
        was_degraded = self._is_degraded
        if not was_degraded or is_probe:
            logger.warning(
                "session_store_degraded",
                extra={
                    "adapter": self._primary_backend,
                    "operation": operation,
                    "target": self._redacted_url,
                    "reason": safe_reason,
                    "fallback_backend": "memory",
                    "was_degraded": was_degraded,
                    "is_probe": is_probe,
                },
            )
        self._is_degraded = True
        self._backend_name = "memory"
        self._degraded_at = self._clock()

    def _resolve_timeout(self, cap_seconds: float) -> float | None:
        budget = get_current_deadline_budget()
        if budget is None:
            return cap_seconds
        remaining = budget.remaining()
        if remaining <= 0.0:
            return None
        return min(cap_seconds, remaining)

    def _try_acquire_primary_slot(self) -> tuple[bool, bool]:
        """Return (can_call_primary, is_half_open_probe), enforcing a single recovery probe."""
        if self._primary is None:
            return False, False
        if not self._is_degraded:
            return True, False
        if self._degraded_at is None:
            return False, False
        if (self._clock() - self._degraded_at) < self._recovery_cooldown_seconds:
            return False, False
        if self._probe_in_flight:
            return False, False
        self._probe_in_flight = True
        return True, True

    def _should_try_primary(self) -> bool:
        if self._primary is None:
            return False
        if not self._is_degraded:
            return True
        if self._degraded_at is None:
            return False
        if self._probe_in_flight:
            return False
        return (self._clock() - self._degraded_at) >= self._recovery_cooldown_seconds

    def _mark_recovered(self) -> None:
        if self._is_degraded:
            logger.info(
                "session_store_recovered",
                extra={
                    "adapter": self._primary_backend,
                    "target": self._redacted_url,
                },
            )
        self._is_degraded = False
        self._backend_name = self._primary_backend
        self._degraded_at = None

    async def _close_primary_safely(self) -> None:
        if self._primary is None:
            return
        try:
            await self._primary.close()
        except (SessionStoreError, OSError, TimeoutError, RuntimeError) as exc:
            logger.warning(
                "Ignoring session repository close error (%s): %s",
                self._redacted_url,
                self._sanitize_exception(exc),
            )

    async def _execute_primary(
        self,
        operation: str,
        call_fn: Callable[[SQLAlchemySessionRepository], Awaitable[_T]],
        *,
        on_data_error_log: str | None = None,
    ) -> tuple[bool, _T | None]:
        """Execute a bounded primary operation; return (handled_by_primary, value)."""
        can_try, is_probe = self._try_acquire_primary_slot()
        if not can_try or self._primary is None:
            return False, None

        primary = self._primary

        async def _run_with_lazy_init() -> _T:
            if self._needs_primary_init:
                await primary.initialize()
                self._needs_primary_init = False
            return await call_fn(primary)

        try:
            if self._needs_primary_init:
                init_cap = (
                    self._init_timeout_seconds
                    if get_current_deadline_budget() is None
                    else min(self._init_timeout_seconds, _LAZY_INIT_BUDGET_CAP_SECONDS)
                )
                timeout_seconds = self._resolve_timeout(init_cap)
            else:
                timeout_seconds = self._resolve_timeout(self._operation_timeout_seconds)

            if timeout_seconds is None:
                return False, None

            value = await asyncio.wait_for(_run_with_lazy_init(), timeout=timeout_seconds)
            self._mark_recovered()
            return True, value
        except SessionDataError as exc:
            if on_data_error_log is not None:
                logger.warning(
                    on_data_error_log,
                    self._redacted_url,
                    self._sanitize_exception(exc),
                )
            return False, None
        except (SessionStoreError, OSError, TimeoutError, RuntimeError) as exc:
            self._degrade(operation, exc, is_probe=is_probe)
            return False, None
        finally:
            if is_probe:
                self._probe_in_flight = False

    async def initialize(self) -> None:
        """Initialize primary SQL storage, keeping primary available for cooldown recovery."""
        await self._fallback.initialize()
        if self._primary is None:
            return
        timeout_seconds = self._resolve_timeout(self._init_timeout_seconds)
        if timeout_seconds is None:
            self._needs_primary_init = True
            self._degrade("initialize", TimeoutError("request deadline budget exhausted"))
            return
        try:
            await asyncio.wait_for(self._primary.initialize(), timeout=timeout_seconds)
            self._needs_primary_init = False
            self._mark_recovered()
        except (SessionStoreError, OSError, TimeoutError, ValueError, RuntimeError) as exc:
            self._needs_primary_init = True
            self._degrade("initialize", exc)

    async def close(self) -> None:
        """Close both primary and fallback session stores safely."""
        await self._close_primary_safely()
        await self._fallback.close()

    async def get_session(self, session_id: str) -> SessionState | None:
        """Fetch session from primary store or fall back to memory on DB failure/timeout."""
        was_degraded = self._is_degraded
        handled, result = await self._execute_primary(
            "get_session",
            lambda primary: primary.get_session(session_id),
            on_data_error_log="Ignoring corrupt primary session record (%s): %s",
        )
        if handled and (result is not None or not was_degraded):
            return result
        return await self._fallback.get_session(session_id)

    async def save_session(self, state: SessionState, ttl_seconds: int = 86400) -> None:
        """Persist session to primary store or fall back to memory on DB failure/timeout."""
        handled, _ = await self._execute_primary(
            "save_session",
            lambda primary: primary.save_session(state, ttl_seconds=ttl_seconds),
            on_data_error_log="Primary session save rejected invalid row (%s): %s",
        )
        if handled:
            return
        await self._fallback.save_session(state, ttl_seconds=ttl_seconds)

    async def delete_session(self, session_id: str) -> None:
        """Delete session from primary store or fall back to memory on DB failure/timeout."""
        was_degraded = self._is_degraded
        handled, _ = await self._execute_primary(
            "delete_session",
            lambda primary: primary.delete_session(session_id),
            on_data_error_log="Primary session delete rejected invalid row (%s): %s",
        )
        if handled:
            if was_degraded:
                await self._fallback.delete_session(session_id)
            return
        await self._fallback.delete_session(session_id)

    async def purge_expired_sessions(self) -> int:
        """Forward expired-session purge to primary SQL store when healthy; return deleted count."""
        handled, deleted = await self._execute_primary(
            "purge_expired_sessions",
            lambda primary: primary.purge_expired_sessions(),
        )
        if handled and deleted is not None:
            return deleted
        fallback_purge = getattr(self._fallback, "purge_expired_sessions", None)
        if callable(fallback_purge):
            result = fallback_purge()
            if inspect.isawaitable(result):
                return int(await result)
            return int(result)
        return 0


def create_session_repository(settings: AppSettings) -> ResilientSessionRepository:
    """Synchronously construct a ResilientSessionRepository from AppSettings."""
    fallback = InMemorySessionStore(max_turns=settings.session_max_turns)
    raw_url = getattr(settings, "database_url", "")
    if not isinstance(raw_url, str) or not raw_url.strip():
        logger.warning("Empty database_url provided; degrading session store to memory")
        return ResilientSessionRepository(
            primary=None,
            fallback=fallback,
            primary_backend="memory",
        )

    redacted = redact_url_password(raw_url) or "<redacted>"
    secret_password = extract_db_password(raw_url)
    detected_backend = _detect_backend_name(raw_url)

    try:
        primary = SQLAlchemySessionRepository(
            database_url=raw_url,
            max_turns=settings.session_max_turns,
            settings=settings,
        )
    except (SessionStoreError, ValueError, OSError) as exc:
        safe_reason = sanitize_db_text(str(exc), secret_password, raw_url=raw_url)
        logger.warning(
            "Unable to configure SQL session repository (%s); degrading to memory: %s",
            redacted,
            safe_reason,
        )
        return ResilientSessionRepository(
            primary=None,
            fallback=fallback,
            primary_backend="memory",
            redacted_url=redacted,
            secret_password=secret_password,
            raw_url=raw_url,
        )

    return ResilientSessionRepository(
        primary=primary,
        fallback=fallback,
        primary_backend=detected_backend or "sqlite",
        redacted_url=redacted,
        secret_password=secret_password,
        raw_url=raw_url,
    )
