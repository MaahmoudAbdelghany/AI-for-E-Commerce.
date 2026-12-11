"""Locust load-test scenario targeting 120 req/s against offline mock providers.

Mock-provider environment variables (set before starting uvicorn; never in production defaults):
    CATALOG_MODE=seed
    LLM_MODE=fake
    OBSERVABILITY_MODE=noop
    RATE_LIMIT_RPM=0
    DAILY_SESSION_QUOTA=0
    DAILY_IP_QUOTA=0

Start the backend:
    uv run --directory backend uvicorn commerce_ai.main:app --host 127.0.0.1 --port 8000

Smoke run (local verification):
    uv sync --directory backend --group loadtest
    uv run --directory backend locust -f backend/loadtest/locustfile.py \
        --headless -u 10 -r 5 -t 15s --host http://127.0.0.1:8000

Target 120 req/s run (dedicated load-generation hardware):
    uv run --directory backend locust -f backend/loadtest/locustfile.py \
        --headless -u 120 -r 20 -t 60s --host http://127.0.0.1:8000
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any

from locust import HttpUser, constant_throughput, task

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


class CommerceAiUser(HttpUser):
    """Simulated shopper issuing 1 req/s across chat, streaming chat, search, and health."""

    host = "http://127.0.0.1:8000"
    wait_time = constant_throughput(1)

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
            self.session_token = token

    def _auth_headers(self) -> dict[str, str]:
        if self.session_token:
            return {"X-Session-Token": self.session_token}
        return {}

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

    @task(4)
    def chat_stream_turn(self) -> None:
        """Exercise SSE POST /api/v1/chat/stream until done/error event (20% weight)."""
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

            current_event: str | None = None
            terminal_request_id: str | None = None
            saw_terminal_event = False
            for raw_line in response.iter_lines(decode_unicode=True):
                if raw_line is None:
                    continue
                line = raw_line.strip()
                if not line:
                    current_event = None
                    continue
                if line.startswith("event:"):
                    current_event = line.split(":", 1)[1].strip()
                elif line.startswith("data:") and current_event in {"done", "error"}:
                    saw_terminal_event = True
                    raw_data = line.split(":", 1)[1].strip()
                    try:
                        parsed = json.loads(raw_data)
                        if isinstance(parsed, dict) and parsed.get("request_id"):
                            terminal_request_id = str(parsed["request_id"])
                    except ValueError:
                        terminal_request_id = None
                    break

            if not saw_terminal_event:
                response.failure("SSE stream ended without done or error event")
            elif not terminal_request_id:
                response.failure("SSE terminal event missing request_id")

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

    @task(1)
    def health_check(self) -> None:
        """Exercise GET /health probe (5% weight)."""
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
