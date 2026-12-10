"""Pure-Python deadline budget propagation and per-container in-memory circuit breakers."""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from collections.abc import Callable
from contextvars import ContextVar, Token
from typing import Literal

BreakerState = Literal["closed", "open", "half_open"]

_DEFAULT_PROVIDERS: tuple[str, ...] = ("gemini", "groq", "serper")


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
        self._opened_at: float = 0.0
        self._probe_in_flight: bool = False
        self._consecutive_failures: int = 0
        self._samples: deque[tuple[float, bool]] = deque()

    @property
    def name(self) -> str:
        """Return normalized provider name guarded by this breaker."""
        return self._name

    def _prune_window(self, now: float) -> None:
        cutoff = now - self._window_seconds
        while self._samples and self._samples[0][0] <= cutoff:
            self._samples.popleft()

    def allow_request(self) -> bool:
        """Return True if a call may proceed (and claim single half-open probe when due)."""
        with self._lock:
            if self._state == "closed":
                return True
            if self._state == "open":
                now = self._clock()
                if now - self._opened_at >= self._open_seconds:
                    self._state = "half_open"
                    self._probe_in_flight = True
                    return True
                return False
            # half_open: allow strictly one concurrent probe
            if self._probe_in_flight:
                return False
            self._probe_in_flight = True
            return True

    def release_probe(self) -> None:
        """Release an uncompleted half-open probe slot (e.g. on cancellation)."""
        with self._lock:
            if self._state == "half_open":
                self._probe_in_flight = False

    def record_success(self) -> None:
        """Record a successful upstream call, closing half-open probes cleanly."""
        with self._lock:
            now = self._clock()
            self._consecutive_failures = 0
            self._probe_in_flight = False
            if self._state in {"half_open", "open"}:
                self._state = "closed"
                self._samples.clear()
            else:
                self._prune_window(now)
            self._samples.append((now, True))

    def record_failure(self) -> None:
        """Record a failed upstream call, tripping open when threshold or probe fails."""
        with self._lock:
            now = self._clock()
            if self._state == "half_open":
                self._state = "open"
                self._opened_at = now
                self._probe_in_flight = False
                self._consecutive_failures = 0
                self._samples.clear()
                return
            if self._state == "open":
                self._opened_at = now
                self._probe_in_flight = False
                return

            self._consecutive_failures += 1
            self._prune_window(now)
            self._samples.append((now, False))
            sample_count = len(self._samples)
            failure_count = sum(1 for _, ok in self._samples if not ok)
            error_rate = failure_count / sample_count if sample_count > 0 else 0.0

            if self._consecutive_failures >= self._consecutive_threshold or (
                sample_count >= self._min_samples and error_rate >= self._error_rate_threshold
            ):
                self._state = "open"
                self._opened_at = now
                self._probe_in_flight = False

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
