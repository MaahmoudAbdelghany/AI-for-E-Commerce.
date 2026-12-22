"""Pure-Python deadline budget propagation and per-container in-memory circuit breakers."""

from __future__ import annotations

import logging
import math
import threading
import time
from collections import deque
from collections.abc import Callable
from contextvars import ContextVar, Token
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from commerce_ai.domain.models import CountryCode, IntentScope, StoreFilter

BreakerState = Literal["closed", "open", "half_open"]

_DEFAULT_PROVIDERS: tuple[str, ...] = ("gemini", "groq", "serper")
logger = logging.getLogger(__name__)


class LLMIntentPayload(BaseModel):
    """Single-source-of-truth strict validator for LLM Call #1 intent JSON output."""

    model_config = ConfigDict(extra="ignore")

    scope: IntentScope | None = None
    action: Literal["search", "compare", "clarify", "off_topic"]
    query: str | None = None
    country: CountryCode | None = None
    store: StoreFilter | None = None
    max_budget: Decimal | None = None
    min_rating: float | None = Field(default=None, ge=0.0, le=5.0, allow_inf_nan=False)
    exclude_keywords: tuple[str, ...] = ()
    include_accessories: bool | None = None
    is_new_product: bool = False
    language: Literal["ar", "en"] | None = None
    clarification_question: str | None = None


@dataclass(frozen=True, slots=True)
class BreakerLease:
    """Immutable generation- and probe-scoped lease granted by CircuitBreaker."""

    allowed: bool
    generation: int
    is_probe: bool = False
    probe_token: int | None = None

    def __bool__(self) -> bool:
        return self.allowed


class DeadlineBudget:
    """Monotonic per-request deadline budget propagated across workflow stages."""

    def __init__(
        self,
        total_seconds: float,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not math.isfinite(total_seconds) or total_seconds <= 0.0:
            raise ValueError("total_seconds must be a finite positive number")
        self._clock = clock
        self._total_seconds = float(total_seconds)
        self._deadline = self._clock() + self._total_seconds

    @property
    def total_seconds(self) -> float:
        """Return configured total deadline duration in seconds."""
        return self._total_seconds

    @property
    def clock(self) -> Callable[[], float]:
        """Return the monotonic clock callable used by this budget."""
        return self._clock

    def remaining(self) -> float:
        """Return remaining non-negative budget seconds."""
        return max(0.0, self._deadline - self._clock())

    def stage_timeout(
        self,
        stage_cap: float,
        *,
        min_viable_seconds: float = 0.05,
    ) -> float | None:
        """Return min(stage_cap, remaining) or None when remaining is below viable threshold."""
        if not math.isfinite(stage_cap) or stage_cap <= 0.0:
            return None
        rem = self.remaining()
        if rem < min_viable_seconds:
            return None
        effective = min(float(stage_cap), rem)
        if effective < min_viable_seconds:
            return None
        return effective


_CURRENT_DEADLINE_BUDGET: ContextVar[DeadlineBudget | None] = ContextVar(
    "commerce_ai_deadline_budget",
    default=None,
)


def bind_deadline_budget(budget: DeadlineBudget | None) -> Token[DeadlineBudget | None]:
    """Bind budget to the current async execution context and return reset token."""
    return _CURRENT_DEADLINE_BUDGET.set(budget)


def get_current_deadline_budget() -> DeadlineBudget | None:
    """Return active DeadlineBudget for the current execution context, or None."""
    return _CURRENT_DEADLINE_BUDGET.get()


def reset_deadline_budget(token: Token[DeadlineBudget | None]) -> None:
    """Restore previous DeadlineBudget context binding."""
    _CURRENT_DEADLINE_BUDGET.reset(token)


def resolve_stage_timeout(
    default_timeout: float,
    *,
    min_viable_seconds: float = 0.05,
) -> tuple[bool, float]:
    """Return (viable, effective_timeout) against active DeadlineBudget if one is bound."""
    budget = get_current_deadline_budget()
    if budget is None:
        return True, float(default_timeout)
    stage_timeout = budget.stage_timeout(
        default_timeout,
        min_viable_seconds=min_viable_seconds,
    )
    if stage_timeout is None:
        return False, 0.0
    return True, stage_timeout


class CircuitBreaker:
    """Thread/coroutine-safe in-memory per-provider circuit breaker (D21)."""

    def __init__(
        self,
        name: str,
        *,
        consecutive_failures: int = 5,
        error_rate_threshold: float = 0.5,
        window_seconds: float = 30.0,
        open_seconds: float = 30.0,
        min_samples: int = 5,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not name.strip():
            raise ValueError("CircuitBreaker name must not be empty")
        if consecutive_failures < 1:
            raise ValueError("consecutive_failures must be >= 1")
        if not (0.0 < error_rate_threshold <= 1.0) or not math.isfinite(error_rate_threshold):
            raise ValueError("error_rate_threshold must be in (0.0, 1.0]")
        if window_seconds <= 0.0 or not math.isfinite(window_seconds):
            raise ValueError("window_seconds must be positive and finite")
        if open_seconds <= 0.0 or not math.isfinite(open_seconds):
            raise ValueError("open_seconds must be positive and finite")
        if min_samples < 1:
            raise ValueError("min_samples must be >= 1")

        self._name = name.strip().lower()
        self._consecutive_threshold = consecutive_failures
        self._error_rate_threshold = float(error_rate_threshold)
        self._window_seconds = float(window_seconds)
        self._open_seconds = float(open_seconds)
        self._min_samples = min_samples
        self._clock = clock

        self._lock = threading.Lock()
        self._state: BreakerState = "closed"
        self._generation: int = 0
        self._opened_at: float = 0.0
        self._probe_in_flight: bool = False
        self._active_probe_token: int | None = None
        self._next_probe_token: int = 0
        self._consecutive_failures: int = 0
        self._samples: deque[tuple[float, bool]] = deque()

    @property
    def name(self) -> str:
        """Return normalized provider name guarded by this breaker."""
        return self._name

    @property
    def generation(self) -> int:
        """Return current monotonic transition generation/epoch counter."""
        with self._lock:
            return self._generation

    def _emit_transition_log(
        self,
        from_state: BreakerState,
        to_state: BreakerState,
        *,
        generation: int,
        reason: str,
    ) -> None:
        log_fn = logger.warning if to_state == "open" else logger.info
        log_fn(
            "circuit_breaker_transition",
            extra={
                "provider": self._name,
                "from_state": from_state,
                "to_state": to_state,
                "generation": generation,
                "reason": reason,
            },
        )

    def _prune_window(self, now: float) -> None:
        cutoff = now - self._window_seconds
        while self._samples and self._samples[0][0] <= cutoff:
            self._samples.popleft()

    def acquire_lease(self) -> BreakerLease:
        """Return a generation- and probe-scoped BreakerLease for one upstream call."""
        transition: tuple[BreakerState, BreakerState, int, str] | None = None
        with self._lock:
            if self._state == "closed":
                return BreakerLease(
                    allowed=True,
                    generation=self._generation,
                    is_probe=False,
                    probe_token=None,
                )
            if self._state == "open":
                now = self._clock()
                if now - self._opened_at >= self._open_seconds:
                    prev_state = self._state
                    self._state = "half_open"
                    self._generation += 1
                    self._next_probe_token += 1
                    self._probe_in_flight = True
                    self._active_probe_token = self._next_probe_token
                    transition = (
                        prev_state,
                        "half_open",
                        self._generation,
                        "cooldown_elapsed",
                    )
                    lease = BreakerLease(
                        allowed=True,
                        generation=self._generation,
                        is_probe=True,
                        probe_token=self._active_probe_token,
                    )
                else:
                    return BreakerLease(
                        allowed=False,
                        generation=self._generation,
                        is_probe=False,
                        probe_token=None,
                    )
            else:
                # half_open: allow strictly one concurrent probe
                if self._probe_in_flight:
                    return BreakerLease(
                        allowed=False,
                        generation=self._generation,
                        is_probe=False,
                        probe_token=None,
                    )
                self._next_probe_token += 1
                self._probe_in_flight = True
                self._active_probe_token = self._next_probe_token
                return BreakerLease(
                    allowed=True,
                    generation=self._generation,
                    is_probe=True,
                    probe_token=self._active_probe_token,
                )

        if transition is not None:
            self._emit_transition_log(
                transition[0],
                transition[1],
                generation=transition[2],
                reason=transition[3],
            )
        return lease

    def allow_request(self) -> bool:
        """Return True if a call may proceed (and claim single half-open probe when due)."""
        return self.acquire_lease().allowed

    def release_probe(self, lease: BreakerLease | None = None) -> bool:
        """Release an uncompleted half-open probe slot owned by this caller."""
        with self._lock:
            if self._state != "half_open" or not self._probe_in_flight:
                return False
            if lease is not None and (
                not lease.allowed
                or not lease.is_probe
                or lease.generation != self._generation
                or lease.probe_token is None
                or lease.probe_token != self._active_probe_token
            ):
                return False
            self._probe_in_flight = False
            self._active_probe_token = None
            return True

    def record_success(self, lease: BreakerLease | None = None) -> None:
        """Record a successful upstream call, ignoring stale leases and open states."""
        transition: tuple[BreakerState, BreakerState, int, str] | None = None
        with self._lock:
            if lease is not None:
                if not lease.allowed or lease.generation != self._generation:
                    return
                if self._state == "half_open" and (
                    not lease.is_probe
                    or lease.probe_token is None
                    or lease.probe_token != self._active_probe_token
                ):
                    return

            if self._state == "open":
                # Stale pre-open successes must NEVER flip open -> closed.
                return

            now = self._clock()
            self._consecutive_failures = 0
            if self._state == "half_open":
                prev_state = self._state
                self._state = "closed"
                self._generation += 1
                self._probe_in_flight = False
                self._active_probe_token = None
                self._samples.clear()
                self._samples.append((now, True))
                transition = (prev_state, "closed", self._generation, "probe_succeeded")
            else:
                self._prune_window(now)
                self._samples.append((now, True))

        if transition is not None:
            self._emit_transition_log(
                transition[0],
                transition[1],
                generation=transition[2],
                reason=transition[3],
            )

    def record_failure(self, lease: BreakerLease | None = None) -> None:
        """Record a failed upstream call without extending open cooldown on stale failures."""
        transition: tuple[BreakerState, BreakerState, int, str] | None = None
        with self._lock:
            if lease is not None:
                if not lease.allowed or lease.generation != self._generation:
                    return
                if self._state == "half_open" and (
                    not lease.is_probe
                    or lease.probe_token is None
                    or lease.probe_token != self._active_probe_token
                ):
                    return

            if self._state == "open":
                # Late/stale failures while already open must NOT reset or extend opened_at.
                return

            now = self._clock()
            prev_state: BreakerState = self._state
            if self._state == "half_open":
                self._state = "open"
                self._generation += 1
                self._opened_at = now
                self._probe_in_flight = False
                self._active_probe_token = None
                self._consecutive_failures = 0
                self._samples.clear()
                transition = (prev_state, "open", self._generation, "probe_failed")
            else:
                self._consecutive_failures += 1
                self._prune_window(now)
                self._samples.append((now, False))
                sample_count = len(self._samples)
                failure_count = sum(1 for _, ok in self._samples if not ok)
                error_rate = failure_count / sample_count if sample_count > 0 else 0.0

                consecutive_tripped = self._consecutive_failures >= self._consecutive_threshold
                rate_tripped = (
                    sample_count >= self._min_samples and error_rate >= self._error_rate_threshold
                )
                if consecutive_tripped or rate_tripped:
                    self._state = "open"
                    self._generation += 1
                    self._opened_at = now
                    self._probe_in_flight = False
                    self._active_probe_token = None
                    reason = (
                        "consecutive_failures" if consecutive_tripped else "error_rate_threshold"
                    )
                    transition = (prev_state, "open", self._generation, reason)

        if transition is not None:
            self._emit_transition_log(
                transition[0],
                transition[1],
                generation=transition[2],
                reason=transition[3],
            )

    def snapshot(self) -> BreakerState:
        """Return current circuit breaker state without mutating transitions."""
        with self._lock:
            return self._state


class CircuitBreakerRegistry:
    """Per-container in-memory registry of provider CircuitBreakers."""

    def __init__(
        self,
        *,
        consecutive_failures: int = 5,
        error_rate_threshold: float = 0.5,
        window_seconds: float = 30.0,
        open_seconds: float = 30.0,
        min_samples: int = 5,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._consecutive_failures = consecutive_failures
        self._error_rate_threshold = error_rate_threshold
        self._window_seconds = window_seconds
        self._open_seconds = open_seconds
        self._min_samples = min_samples
        self._clock = clock
        self._lock = threading.Lock()
        self._breakers: dict[str, CircuitBreaker] = {
            provider: self._make_breaker(provider) for provider in _DEFAULT_PROVIDERS
        }

    @classmethod
    def from_settings(
        cls,
        settings: object,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> CircuitBreakerRegistry:
        """Construct registry from AppSettings circuit breaker configuration fields."""
        return cls(
            consecutive_failures=int(getattr(settings, "circuit_breaker_consecutive_failures", 5)),
            error_rate_threshold=float(
                getattr(settings, "circuit_breaker_error_rate_threshold", 0.5)
            ),
            window_seconds=float(getattr(settings, "circuit_breaker_window_seconds", 30.0)),
            open_seconds=float(getattr(settings, "circuit_breaker_open_seconds", 30.0)),
            min_samples=int(getattr(settings, "circuit_breaker_min_samples", 5)),
            clock=clock,
        )

    def _make_breaker(self, name: str) -> CircuitBreaker:
        return CircuitBreaker(
            name=name,
            consecutive_failures=self._consecutive_failures,
            error_rate_threshold=self._error_rate_threshold,
            window_seconds=self._window_seconds,
            open_seconds=self._open_seconds,
            min_samples=self._min_samples,
            clock=self._clock,
        )

    def get(self, provider: str) -> CircuitBreaker:
        """Return the container's CircuitBreaker for provider, creating on demand if needed."""
        normalized = provider.strip().lower()
        with self._lock:
            breaker = self._breakers.get(normalized)
            if breaker is None:
                breaker = self._make_breaker(normalized)
                self._breakers[normalized] = breaker
            return breaker

    def snapshot(self) -> dict[str, BreakerState]:
        """Return non-mutating state snapshot for all registered providers."""
        with self._lock:
            items = list(self._breakers.items())
        return {name: breaker.snapshot() for name, breaker in items}
