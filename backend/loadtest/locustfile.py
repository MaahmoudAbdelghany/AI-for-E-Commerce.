"""Locust load-test harness supporting Closed-Beta (10-20 RPS) & GA (120 RPS) SLO gates (F-60).

Offline mock-provider environment variables (set before starting uvicorn; never in production):
    CATALOG_MODE=seed
    LLM_MODE=fake
    OBSERVABILITY_MODE=noop
    RATE_LIMIT_RPM=0
    DAILY_SESSION_QUOTA=0
    DAILY_IP_QUOTA=0

Start the backend:
    uv run --directory backend uvicorn commerce_ai.main:app --host 127.0.0.1 --port 8000

Install loadtest group once:
    uv sync --directory backend --group loadtest

Smoke verification (10 RPS, 15s):
    uv run --directory backend locust -f loadtest/locustfile.py \
        --headless -u 10 -r 5 -t 15s --host http://127.0.0.1:8000

Closed-Beta staging profile (10-20 RPS, 60s, P95 hit <= 300ms / miss <= 3000ms):
    LOADTEST_PROFILE=closed_beta uv run --directory backend locust -f loadtest/locustfile.py \
        --headless -u 15 -r 5 -t 60s --host http://127.0.0.1:8000

GA / Sale-Peak profile (120 RPS, dedicated load-generation hardware):
    LOADTEST_PROFILE=ga uv run --directory backend locust -f loadtest/locustfile.py \
        --headless -u 120 -r 20 -t 60s --host http://127.0.0.1:8000
"""

from __future__ import annotations

import json
import logging
import math
import os
import random
import threading
from collections import deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    from locust import HttpUser, constant_throughput, events, task
except ImportError:  # pragma: no cover - allows offline unit tests without locust installed
    HttpUser = object  # type: ignore[misc, assignment]

    def constant_throughput(_throughput: float) -> Any:  # type: ignore[misc]
        return lambda _self=None: 0.0

    def task(_weight: int = 1) -> Any:  # type: ignore[misc]
        def _decorator(fn: Any) -> Any:
            return fn

        return _decorator

    class _NoOpEventHook:
        def add_listener(self, fn: Any) -> Any:
            return fn

    class _NoOpEvents:
        quitting = _NoOpEventHook()

    events = _NoOpEvents()  # type: ignore[assignment]

logger = logging.getLogger(__name__)

_WARM_INTENTS_DIR = (
    Path(__file__).resolve().parents[1] / "src" / "commerce_ai" / "ops" / "warm_intents"
)

_FALLBACK_PAYLOADS: tuple[dict[str, Any], ...] = (
    {"country": "EG", "query": "سماعة بلوتوث أنكر", "language": "ar", "store": "both"},
    {"country": "EG", "query": "Anker earbuds", "language": "en", "store": "both"},
    {"country": "SA", "query": "آيفون 15", "language": "ar", "store": "both"},
    {"country": "SA", "query": "Samsung Galaxy smartphone", "language": "en", "store": "both"},
    {"country": "AE", "query": "Apple AirPods Pro", "language": "en", "store": "both"},
    {"country": "AE", "query": "ساعة هواوي GT 4", "language": "ar", "store": "both"},
)


@dataclass(frozen=True, slots=True)
class LoadtestProfile:
    """Target RPS and SLO gate thresholds for Closed-Beta vs GA load runs."""

    name: str
    target_rps_min: int
    target_rps_max: int
    recommended_users: int
    recommended_spawn_rate: int
    p95_hit_ms: float
    p95_miss_ms: float
    max_error_rate: float
    max_degraded_rate: float


LOADTEST_PROFILES: dict[str, LoadtestProfile] = {
    "closed_beta": LoadtestProfile(
        name="closed_beta",
        target_rps_min=10,
        target_rps_max=20,
        recommended_users=15,
        recommended_spawn_rate=5,
        p95_hit_ms=300.0,
        p95_miss_ms=3000.0,
        max_error_rate=0.01,
        max_degraded_rate=0.05,
    ),
    "ga": LoadtestProfile(
        name="ga",
        target_rps_min=100,
        target_rps_max=120,
        recommended_users=120,
        recommended_spawn_rate=20,
        p95_hit_ms=300.0,
        p95_miss_ms=3000.0,
        max_error_rate=0.01,
        max_degraded_rate=0.05,
    ),
}


@dataclass(frozen=True, slots=True)
class SSEParseOutcome:
    """Structured outcome parsed from one /api/v1/chat/stream SSE response."""

    ok: bool
    failure_reason: str | None
    request_id: str | None
    status: str | None
    cache_hit: bool | None
    saw_error_event: bool


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        parsed = float(raw.strip())
    except ValueError:
        return default
    return parsed if math.isfinite(parsed) and parsed >= 0.0 else default


def resolve_active_profile() -> LoadtestProfile:
    """Resolve active Closed-Beta or GA profile with optional env threshold overrides."""
    profile_name = os.getenv("LOADTEST_PROFILE", "closed_beta").strip().lower()
    base = LOADTEST_PROFILES.get(profile_name, LOADTEST_PROFILES["closed_beta"])
    return LoadtestProfile(
        name=base.name,
        target_rps_min=base.target_rps_min,
        target_rps_max=base.target_rps_max,
        recommended_users=base.recommended_users,
        recommended_spawn_rate=base.recommended_spawn_rate,
        p95_hit_ms=_env_float("LOADTEST_P95_HIT_MS", base.p95_hit_ms),
        p95_miss_ms=_env_float("LOADTEST_P95_MISS_MS", base.p95_miss_ms),
        max_error_rate=_env_float("LOADTEST_MAX_ERROR_RATE", base.max_error_rate),
        max_degraded_rate=_env_float("LOADTEST_MAX_DEGRADED_RATE", base.max_degraded_rate),
    )


def compute_percentile_ms(samples: Sequence[float], percentile: float = 95.0) -> float | None:
    """Compute nearest-rank percentile latency in milliseconds over non-empty samples."""
    if not samples:
        return None
    ordered = sorted(float(val) for val in samples)
    rank = max(1, math.ceil((percentile / 100.0) * len(ordered)))
    return ordered[min(len(ordered) - 1, rank - 1)]


def parse_sse_stream_lines(lines: Iterable[str | None]) -> SSEParseOutcome:
    """Parse SSE event frames and strictly fail on `event: error` even with `request_id`."""
    current_event: str | None = None
    terminal_request_id: str | None = None
    summary_status: str | None = None
    cache_hit: bool | None = None
    saw_done = False
    saw_error = False
    error_code: str | None = None

    for raw_line in lines:
        if raw_line is None:
            continue
        line = raw_line.strip()
        if not line:
            current_event = None
            continue
        if line.startswith("event:"):
            current_event = line.split(":", 1)[1].strip()
            continue
        if not line.startswith("data:") or current_event is None:
            continue
        raw_data = line.split(":", 1)[1].strip()
        try:
            parsed = json.loads(raw_data)
        except ValueError:
            parsed = None

        if current_event == "offers" and isinstance(parsed, dict):
            layer = parsed.get("cache_layer")
            if layer in {"l1", "l2"}:
                cache_hit = True
            elif layer == "miss":
                cache_hit = False
            elif isinstance(parsed.get("catalog_cache_hit"), bool):
                cache_hit = parsed["catalog_cache_hit"]
        elif current_event == "summary" and isinstance(parsed, dict):
            raw_status = parsed.get("status")
            if isinstance(raw_status, str):
                summary_status = raw_status
        elif current_event == "error":
            saw_error = True
            if isinstance(parsed, dict):
                if parsed.get("request_id"):
                    terminal_request_id = str(parsed["request_id"])
                if parsed.get("error_code"):
                    error_code = str(parsed["error_code"])
            break
        elif current_event == "done":
            saw_done = True
            if isinstance(parsed, dict):
                if parsed.get("request_id"):
                    terminal_request_id = str(parsed["request_id"])
                raw_status = parsed.get("status")
                if isinstance(raw_status, str):
                    summary_status = raw_status
            break

    if saw_error:
        detail = f" ({error_code})" if error_code else ""
        return SSEParseOutcome(
            ok=False,
            failure_reason=f"SSE stream emitted error event{detail}",
            request_id=terminal_request_id,
            status="error",
            cache_hit=cache_hit,
            saw_error_event=True,
        )
    if not saw_done:
        return SSEParseOutcome(
            ok=False,
            failure_reason="SSE stream ended without done event",
            request_id=terminal_request_id,
            status=summary_status,
            cache_hit=cache_hit,
            saw_error_event=False,
        )
    if not terminal_request_id:
        return SSEParseOutcome(
            ok=False,
            failure_reason="SSE done event missing request_id",
            request_id=None,
            status=summary_status,
            cache_hit=cache_hit,
            saw_error_event=False,
        )
    return SSEParseOutcome(
        ok=True,
        failure_reason=None,
        request_id=terminal_request_id,
        status=summary_status,
        cache_hit=cache_hit,
        saw_error_event=False,
    )


class _LoadtestMetricsTracker:
    """Thread-safe bounded collector for hit/miss P95 latencies and degraded turn counts."""

    def __init__(self, max_samples: int = 50_000) -> None:
        self._lock = threading.Lock()
        self._hit_latencies_ms: deque[float] = deque(maxlen=max_samples)
        self._miss_latencies_ms: deque[float] = deque(maxlen=max_samples)
        self._chat_responses: int = 0
        self._degraded_responses: int = 0

    def reset(self) -> None:
        with self._lock:
            self._hit_latencies_ms.clear()
            self._miss_latencies_ms.clear()
            self._chat_responses = 0
            self._degraded_responses = 0

    def record_latency(self, latency_ms: float, *, cache_hit: bool | None) -> None:
        if not math.isfinite(latency_ms) or latency_ms < 0.0:
            return
        with self._lock:
            if cache_hit is True:
                self._hit_latencies_ms.append(latency_ms)
            elif cache_hit is False:
                self._miss_latencies_ms.append(latency_ms)

    def record_chat_status(self, status: str | None) -> None:
        with self._lock:
            self._chat_responses += 1
            if status == "degraded":
                self._degraded_responses += 1

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            hit_samples = list(self._hit_latencies_ms)
            miss_samples = list(self._miss_latencies_ms)
            chat_total = self._chat_responses
            degraded_total = self._degraded_responses
        return {
            "hit_p95_ms": compute_percentile_ms(hit_samples, 95.0),
            "hit_count": len(hit_samples),
            "miss_p95_ms": compute_percentile_ms(miss_samples, 95.0),
            "miss_count": len(miss_samples),
            "chat_responses": chat_total,
            "degraded_responses": degraded_total,
            "degraded_rate": (degraded_total / chat_total) if chat_total > 0 else 0.0,
        }


_METRICS = _LoadtestMetricsTracker()


def evaluate_loadtest_slos(
    *,
    total_requests: int,
    total_failures: int,
    overall_p95_ms: float,
    metrics_snapshot: dict[str, Any],
    profile: LoadtestProfile | None = None,
) -> list[str]:
    """Return list of SLO violations (empty list means all loadtest gates passed)."""
    active = profile or resolve_active_profile()
    violations: list[str] = []

    if total_requests <= 0:
        violations.append("total_requests == 0 (no loadtest traffic recorded)")
        return violations

    error_rate = total_failures / total_requests
    if error_rate > active.max_error_rate:
        violations.append(
            f"error_rate={error_rate:.2%} exceeded max {active.max_error_rate:.2%} "
            f"({total_failures}/{total_requests})"
        )

    hit_p95 = metrics_snapshot.get("hit_p95_ms")
    if hit_p95 is not None and float(hit_p95) > active.p95_hit_ms:
        violations.append(
            f"cache_hit_p95={float(hit_p95):.1f}ms exceeded SLO <= {active.p95_hit_ms:.1f}ms"
        )

    miss_p95 = metrics_snapshot.get("miss_p95_ms")
    if miss_p95 is not None and float(miss_p95) > active.p95_miss_ms:
        violations.append(
            f"cache_miss_p95={float(miss_p95):.1f}ms exceeded SLO <= {active.p95_miss_ms:.1f}ms"
        )

    if overall_p95_ms > active.p95_miss_ms:
        violations.append(
            f"overall_p95={overall_p95_ms:.1f}ms exceeded SLO <= {active.p95_miss_ms:.1f}ms"
        )

    chat_total = int(metrics_snapshot.get("chat_responses", 0))
    degraded_total = int(metrics_snapshot.get("degraded_responses", 0))
    degraded_rate = (degraded_total / chat_total) if chat_total > 0 else 0.0
    if chat_total > 0 and degraded_rate > active.max_degraded_rate:
        violations.append(
            f"degraded_rate={degraded_rate:.2%} exceeded max {active.max_degraded_rate:.2%} "
            f"({degraded_total}/{chat_total})"
        )

    return violations


@events.quitting.add_listener
def _enforce_slo_gates_on_quit(environment: Any, **_kwargs: Any) -> None:
    """Assert P95 hit/miss latency, error rate, and degraded rate SLOs on Locust exit (F-60)."""
    stats_total = environment.stats.total
    total_requests = int(stats_total.num_requests)
    total_failures = int(stats_total.num_failures)
    overall_p95_ms = float(stats_total.get_response_time_percentile(0.95) or 0.0)
    profile = resolve_active_profile()
    snap = _METRICS.snapshot()

    violations = evaluate_loadtest_slos(
        total_requests=total_requests,
        total_failures=total_failures,
        overall_p95_ms=overall_p95_ms,
        metrics_snapshot=snap,
        profile=profile,
    )
    logger.info(
        "Locust SLO summary [profile=%s]: requests=%d failures=%d overall_p95=%.1fms "
        "hit_p95=%s (n=%d) miss_p95=%s (n=%d) degraded=%d/%d (%.2f%%)",
        profile.name,
        total_requests,
        total_failures,
        overall_p95_ms,
        f"{snap['hit_p95_ms']:.1f}ms" if snap["hit_p95_ms"] is not None else "n/a",
        snap["hit_count"],
        f"{snap['miss_p95_ms']:.1f}ms" if snap["miss_p95_ms"] is not None else "n/a",
        snap["miss_count"],
        snap["degraded_responses"],
        snap["chat_responses"],
        snap["degraded_rate"] * 100.0,
    )
    if violations:
        for violation in violations:
            logger.error("Locust SLO gate FAILED: %s", violation)
        environment.process_exit_code = 1


def _load_sample_payloads() -> tuple[dict[str, Any], ...]:
    loaded: list[dict[str, Any]] = []
    for market in ("eg", "sa", "ae"):
        path = _WARM_INTENTS_DIR / f"{market}.json"
        if not path.is_file():
            continue
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            for entry in raw:
                if isinstance(entry, dict) and entry.get("query") and entry.get("country"):
                    loaded.append(entry)
    return tuple(loaded) if loaded else _FALLBACK_PAYLOADS


_SAMPLE_PAYLOADS: tuple[dict[str, Any], ...] = _load_sample_payloads()


def _extract_chat_cache_hit(body: dict[str, Any]) -> bool | None:
    telemetry = body.get("telemetry")
    if not isinstance(telemetry, dict):
        return None
    cache_layer = telemetry.get("cache_layer")
    if cache_layer in {"l1", "l2"}:
        return True
    if cache_layer == "miss":
        return False
    raw_hit = telemetry.get("catalog_cache_hit")
    return raw_hit if isinstance(raw_hit, bool) else None


class CommerceAiUser(HttpUser):
    """Simulated shopper issuing 1 req/s across chat, streaming chat, search, and health."""

    host = "http://127.0.0.1:8000"
    wait_time = constant_throughput(1)

    def _base_headers(self) -> dict[str, str]:
        headers: dict[str, str] = {}
        beta_token = os.getenv("LOADTEST_BETA_ACCESS_TOKEN", "").strip()
        if beta_token:
            headers["X-Beta-Access-Token"] = beta_token
        return headers

    def on_start(self) -> None:
        """Mint a signed session token once per virtual user and reuse X-Session-Token."""
        self.session_token: str | None = None
        sample = random.choice(_SAMPLE_PAYLOADS)
        with self.client.post(
            "/api/v1/chat",
            json={
                "message": sample["query"],
                "country": sample["country"],
                "language": sample.get("language", "ar"),
            },
            headers=self._base_headers(),
            name="/api/v1/chat (mint)",
            catch_response=True,
        ) as response:
            if not (200 <= response.status_code < 300):
                response.failure(f"Session mint failed with HTTP {response.status_code}")
                return
            token = response.headers.get("X-Session-Token")
            if not token:
                response.failure("Missing X-Session-Token response header on session mint")
                return
            try:
                body = response.json()
            except ValueError as exc:
                response.failure(f"Invalid JSON on session mint: {exc}")
                return
            if not body.get("request_id"):
                response.failure("Missing request_id on session mint response")
                return
            _METRICS.record_chat_status(body.get("status"))
            _METRICS.record_latency(
                response.elapsed.total_seconds() * 1000.0,
                cache_hit=_extract_chat_cache_hit(body),
            )
            self.session_token = token

    def _auth_headers(self) -> dict[str, str]:
        headers = self._base_headers()
        if self.session_token:
            headers["X-Session-Token"] = self.session_token
        return headers

    @task(12)
    def chat_turn(self) -> None:
        """Exercise synchronous POST /api/v1/chat (60% weight)."""
        sample = random.choice(_SAMPLE_PAYLOADS)
        payload = {
            "message": sample["query"],
            "country": sample["country"],
            "store": sample.get("store"),
            "language": sample.get("language", "ar"),
        }
        with self.client.post(
            "/api/v1/chat",
            json=payload,
            headers=self._auth_headers(),
            name="/api/v1/chat",
            catch_response=True,
        ) as response:
            if not (200 <= response.status_code < 300):
                response.failure(f"HTTP {response.status_code}")
                return
            if self.session_token is None:
                minted = response.headers.get("X-Session-Token")
                if minted:
                    self.session_token = minted
            try:
                body = response.json()
            except ValueError as exc:
                response.failure(f"Invalid JSON: {exc}")
                return
            if not body.get("request_id"):
                response.failure("Missing request_id")
                return
            _METRICS.record_chat_status(body.get("status"))
            _METRICS.record_latency(
                response.elapsed.total_seconds() * 1000.0,
                cache_hit=_extract_chat_cache_hit(body),
            )

    @task(4)
    def chat_stream_turn(self) -> None:
        """Exercise SSE POST /api/v1/chat/stream; fail strictly on event: error (20% weight)."""
        sample = random.choice(_SAMPLE_PAYLOADS)
        payload = {
            "message": sample["query"],
            "country": sample["country"],
            "store": sample.get("store"),
            "language": sample.get("language", "ar"),
        }
        with self.client.post(
            "/api/v1/chat/stream",
            json=payload,
            headers=self._auth_headers(),
            name="/api/v1/chat/stream",
            stream=True,
            catch_response=True,
        ) as response:
            if not (200 <= response.status_code < 300):
                response.failure(f"HTTP {response.status_code}")
                return
            if self.session_token is None:
                minted = response.headers.get("X-Session-Token")
                if minted:
                    self.session_token = minted

            outcome = parse_sse_stream_lines(response.iter_lines(decode_unicode=True))
            if not outcome.ok:
                response.failure(outcome.failure_reason or "SSE stream failed")
                return
            _METRICS.record_chat_status(outcome.status)
            _METRICS.record_latency(
                response.elapsed.total_seconds() * 1000.0,
                cache_hit=outcome.cache_hit,
            )

    @task(3)
    def direct_search(self) -> None:
        """Exercise zero-LLM POST /api/v1/search (15% weight)."""
        sample = random.choice(_SAMPLE_PAYLOADS)
        payload = {
            "query": sample["query"],
            "country": sample["country"],
            "store": sample.get("store", "both"),
            "language": sample.get("language", "ar"),
        }
        with self.client.post(
            "/api/v1/search",
            json=payload,
            headers=self._base_headers(),
            name="/api/v1/search",
            catch_response=True,
        ) as response:
            if not (200 <= response.status_code < 300):
                response.failure(f"HTTP {response.status_code}")
                return
            try:
                body = response.json()
            except ValueError as exc:
                response.failure(f"Invalid JSON: {exc}")
                return
            if not body.get("request_id"):
                response.failure("Missing request_id")
                return
            raw_cache_hit = body.get("cache_hit")
            _METRICS.record_latency(
                response.elapsed.total_seconds() * 1000.0,
                cache_hit=raw_cache_hit if isinstance(raw_cache_hit, bool) else None,
            )

    @task(1)
    def health_check(self) -> None:
        """Exercise GET /livez and /health probe (5% weight)."""
        with self.client.get(
            "/health",
            name="/health",
            catch_response=True,
        ) as response:
            if not (200 <= response.status_code < 300):
                response.failure(f"HTTP {response.status_code}")
                return
            try:
                body = response.json()
            except ValueError as exc:
                response.failure(f"Invalid JSON: {exc}")
                return
            if body.get("status") not in {"ok", "degraded"}:
                response.failure(f"Unexpected health status: {body.get('status')!r}")
