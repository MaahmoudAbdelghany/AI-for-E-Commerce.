"""Pure hexagonal domain ports for catalog, cache, LLM, session, telemetry, and quotas."""

from decimal import Decimal
from typing import Literal, Protocol, runtime_checkable

from commerce_ai.domain.models import (
    CatalogSearchResult,
    FeedbackRecord,
    LLMRequest,
    LLMResponse,
    QuotaCheckResult,
    SearchIntent,
    SearchTraceRecord,
    SessionState,
    SpendCheckResult,
    TurnTraceRecord,
)


@runtime_checkable
class CatalogProvider(Protocol):
    """Abstract marketplace catalog retrieval port."""

    async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
        """Fetch grounded marketplace offers matching the given search intent."""
        ...


@runtime_checkable
class CacheOnlyCatalogProvider(Protocol):
    """Optional read-only L1 catalog cache lookup port for spend-cap degraded mode."""

    async def get_cached_offers(self, intent: SearchIntent) -> CatalogSearchResult | None:
        """Return cached offers for intent without calling upstream search, or None on miss."""
        ...


@runtime_checkable
class CacheStore(Protocol):
    """Abstract asynchronous key-value TTL cache port."""

    async def get(self, key: str) -> str | None:
        """Retrieve cached string value for key, or None if missing or expired."""
        ...

    async def set(self, key: str, value: str, ttl_seconds: int) -> None:
        """Store string value under key for ttl_seconds."""
        ...

    async def delete(self, key: str) -> None:
        """Remove cached key if present without raising on missing keys."""
        ...


@runtime_checkable
class LLMClient(Protocol):
    """Abstract asynchronous LLM completion port."""

    async def complete(self, request: LLMRequest) -> LLMResponse:
        """Execute a bounded completion request and return a typed response."""
        ...


@runtime_checkable
class SessionRepository(Protocol):
    """Abstract asynchronous conversational session storage port."""

    async def get_session(self, session_id: str) -> SessionState | None:
        """Retrieve an active session state, or None if absent or expired."""
        ...

    async def save_session(self, state: SessionState, ttl_seconds: int = 86400) -> None:
        """Persist or update session state with the requested TTL in seconds."""
        ...

    async def delete_session(self, session_id: str) -> None:
        """Delete a session by identifier if present."""
        ...


@runtime_checkable
class TelemetryTracer(Protocol):
    """Abstract asynchronous LLMOps trace and cost recording port."""

    async def record_chat_turn(self, trace: TurnTraceRecord) -> None:
        """Emit structured trace and cost telemetry for one conversational turn."""
        ...

    async def record_direct_search(self, trace: SearchTraceRecord) -> None:
        """Emit structured trace and cost telemetry for one direct search request."""
        ...

    async def record_feedback(self, record: FeedbackRecord) -> None:
        """Emit user feedback score telemetry for a previously traced request."""
        ...

    async def aclose(self) -> None:
        """Release any underlying transport resources cleanly."""
        ...


@runtime_checkable
class RateLimiter(Protocol):
    """Abstract asynchronous per-client sliding-window rate-limiter port."""

    @property
    def limit_rpm(self) -> int:
        """Return configured requests-per-minute limit (0 disables limiting)."""
        ...

    async def check(self, client_key: str) -> tuple[bool, int]:
        """Record a request if under limit; return (allowed, retry_after_seconds)."""
        ...

    async def aclose(self) -> None:
        """Release any underlying connection or transport resources cleanly."""
        ...


@runtime_checkable
class DailyQuotaStore(Protocol):
    """Abstract asynchronous UTC-daily per-session and per-IP quota port."""

    async def check_and_increment(
        self,
        scope: Literal["session", "ip"],
        identifier: str,
        *,
        limit: int,
    ) -> QuotaCheckResult:
        """Increment daily counter when under limit and return QuotaCheckResult."""
        ...

    async def aclose(self) -> None:
        """Release any underlying connection or transport resources cleanly."""
        ...


@runtime_checkable
class SpendLedger(Protocol):
    """Abstract asynchronous UTC-daily combined LLM + Serper spend cap ledger port."""

    async def check_spend_cap(self, *, cap_usd: Decimal) -> SpendCheckResult:
        """Check whether daily spend has reached cap_usd or the ledger is unavailable."""
        ...

    async def record_spend(self, amount_usd: Decimal) -> Decimal:
        """Atomically record amount_usd into today's UTC spend total and return updated USD."""
        ...

    async def aclose(self) -> None:
        """Release any underlying connection or transport resources cleanly."""
        ...


@runtime_checkable
class DistributedLock(Protocol):
    """Abstract asynchronous distributed lock port for cross-container single-flight."""

    async def acquire(self, key: str, *, ttl_ms: int) -> str | None:
        """Acquire an exclusive lock for key and ttl_ms, returning an owner token or None."""
        ...

    async def release(self, key: str, token: str) -> bool:
        """Release the lock only if the stored token matches; return True when released."""
        ...

    async def aclose(self) -> None:
        """Release any underlying connection or transport resources cleanly."""
        ...
