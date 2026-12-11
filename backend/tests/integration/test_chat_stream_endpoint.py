"""Offline ASGITransport integration tests for POST /api/v1/chat/stream (T2.7-T2.9, T3.3-T3.4)."""

from __future__ import annotations

import asyncio
import json
import logging
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from httpx import ASGITransport
from pydantic import SecretStr

from commerce_ai.adapters.session.memory import InMemorySessionStore
from commerce_ai.api.schemas import ChatResponse, ErrorResponse
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.models import ChatTurnResult, TurnAction, TurnStatus, TurnTelemetry
from commerce_ai.main import create_app


def _make_settings(db_path: Path, **overrides: Any) -> AppSettings:
    defaults: dict[str, Any] = {
        "_env_file": None,
        "database_url": f"sqlite+aiosqlite:///{db_path.as_posix()}",
        "catalog_mode": "seed",
        "llm_mode": "fake",
        "explain_mode": "template",
        "observability_mode": "noop",
        "log_json": True,
        "rate_limit_rpm": 60,
        "daily_ip_quota": 500,
        "daily_session_quota": 150,
        "session_signing_secret": SecretStr("s" * 32),
        "spend_cap_enabled": True,
        "daily_spend_cap_usd": Decimal("5.00"),
    }
    defaults.update(overrides)
    return AppSettings(**defaults)


def _parse_sse_frames(raw_sse: str) -> list[tuple[str, dict[str, Any]]]:
    frames: list[tuple[str, dict[str, Any]]] = []
    for block in raw_sse.strip().split("\n\n"):
        if not block.strip():
            continue
        event_name = ""
        data_raw = ""
        for line in block.splitlines():
            if line.startswith("event:"):
                event_name = line[len("event:") :].strip()
            elif line.startswith("data:"):
                data_raw = line[len("data:") :].strip()
        if event_name:
            frames.append((event_name, json.loads(data_raw)))
    return frames


async def test_chat_stream_sse_ordering_rest_equivalence_spend_and_log(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """T2.7/T2.9 — POST /api/v1/chat/stream emits 4 ordered UTF-8 events matching REST."""
    settings = _make_settings(tmp_path / "stream_eq.db")
    app = create_app(settings)
    caplog.set_level(logging.INFO)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        rest_res = await client.post(
            "/api/v1/chat",
            json={"message": "سماعة أنكر في مصر", "country": "EG", "language": "ar"},
            headers={"X-Request-ID": "req-rest-cmp-1"},
        )
        assert rest_res.status_code == 200
        rest_body = ChatResponse.model_validate(rest_res.json())

        # Repeat stream query hits L2 with preserved fetched_at and matching ChatResponse shape.
        caplog.clear()
        async with client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={"message": "سماعة أنكر في مصر", "country": "EG", "language": "ar"},
            headers={"X-Request-ID": "req-stream-cmp-2"},
        ) as stream_res:
            assert stream_res.status_code == 200
            assert "text/event-stream" in stream_res.headers["content-type"]
            assert "no-cache" in stream_res.headers["cache-control"]
            assert "no-transform" in stream_res.headers["cache-control"]
            assert stream_res.headers["x-accel-buffering"] == "no"
            assert stream_res.headers["x-request-id"] == "req-stream-cmp-2"
            assert stream_res.headers["x-session-token"].startswith("v1.")
            raw_bytes = await stream_res.aread()

        raw_text = raw_bytes.decode("utf-8")
        assert "\\u06" not in raw_text  # ensure_ascii=False UTF-8 Arabic characters
        frames = _parse_sse_frames(raw_text)
        assert [name for name, _ in frames] == ["intent", "offers", "summary", "done"]

        done_body = ChatResponse.model_validate(frames[-1][1])
        assert done_body.request_id == "req-stream-cmp-2"
        assert done_body.status == rest_body.status
        assert done_body.action == rest_body.action
        assert done_body.reply == rest_body.reply
        assert done_body.top_offers == rest_body.top_offers
        assert done_body.telemetry.cache_layer == "l2"

        # Check spend-cap active sets X-Degraded-Mode header on stream response too.
        await app.state.spend_ledger.record_spend(Decimal("6.00"))
        async with client.stream(
            "POST",
            "/api/v1/chat/stream",
            json={"message": "سماعة أنكر في مصر", "country": "EG", "language": "ar"},
            headers={"X-Session-Token": rest_res.headers["x-session-token"]},
        ) as cap_stream:
            assert cap_stream.status_code == 200
            assert cap_stream.headers["x-degraded-mode"] == "spend_cap"
            cap_frames = _parse_sse_frames((await cap_stream.aread()).decode("utf-8"))
            assert [name for name, _ in cap_frames] == ["intent", "offers", "summary", "done"]

    turn_logs = [
        record.msg
        for record in caplog.records
        if isinstance(record.msg, dict) and record.msg.get("event") == "chat_turn_completed"
    ]
    assert len(turn_logs) >= 1
    first_stream_log = next(
        entry for entry in turn_logs if entry["request_id"] == "req-stream-cmp-2"
    )
    assert first_stream_log["endpoint"] == "chat_stream"
    assert first_stream_log["cache_layer"] == "l2"
    assert first_stream_log["prompt_version"] == "1"
    assert first_stream_log["scoring_version"] == "1"
    assert first_stream_log["catalog_version"] == "1"
    assert isinstance(first_stream_log["latency_ms"], float)


async def test_chat_stream_gate_parity_error_safety_and_disconnect_completion(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """T2.8/T3.3/T3.4 — Gate parity (401/422/429), sanitized error event, disconnect persistence."""
    settings = _make_settings(
        tmp_path / "stream_gates.db",
        rate_limit_rpm=4,
        daily_session_quota=4,
        daily_ip_quota=10,
    )
    app = create_app(settings)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        # 401 invalid session token matches /api/v1/chat JSON error envelope.
        bad_auth = await client.post(
            "/api/v1/chat/stream",
            json={"message": "Anker earbuds"},
            headers={"X-Session-Token": "v1.invalid.sig"},
        )
        assert bad_auth.status_code == 401
        assert ErrorResponse.model_validate(bad_auth.json()).error_code == "invalid_session_token"

        # 422 schema error matches /api/v1/chat JSON error envelope.
        bad_schema = await client.post("/api/v1/chat/stream", json={"country": "EG"})
        assert bad_schema.status_code == 422
        assert ErrorResponse.model_validate(bad_schema.json()).error_code == "validation_error"

        # First valid stream establishes session token and consumes 1 RPM + 1 session quota.
        res_ok1 = await client.post(
            "/api/v1/chat/stream",
            json={"message": "hello", "country": "EG"},
        )
        assert res_ok1.status_code == 200
        sess_token = res_ok1.headers["x-session-token"]

        # Second request with same session succeeds (consumes RPM slot 2/2).
        res_ok2 = await client.post(
            "/api/v1/chat/stream",
            json={"message": "hello", "country": "EG"},
            headers={"X-Session-Token": sess_token},
        )
        assert res_ok2.status_code == 200

        # Third request triggers RPM 429 before starting stream.
        rpm_429 = await client.post(
            "/api/v1/chat/stream",
            json={"message": "hello", "country": "EG"},
            headers={"X-Session-Token": sess_token},
        )
        assert rpm_429.status_code == 429
        assert ErrorResponse.model_validate(rpm_429.json()).error_code == "rate_limit_exceeded"

    # Separate app with higher RPM tests daily session quota parity.
    quota_app = create_app(
        _make_settings(tmp_path / "stream_quota.db", rate_limit_rpm=50, daily_session_quota=1)
    )
    async with (
        quota_app.router.lifespan_context(quota_app),
        httpx.AsyncClient(transport=ASGITransport(app=quota_app), base_url="http://test") as client,
    ):
        first = await client.post("/api/v1/chat/stream", json={"message": "hello"})
        assert first.status_code == 200
        tok = first.headers["x-session-token"]
        second_429 = await client.post(
            "/api/v1/chat/stream",
            json={"message": "hello"},
            headers={"X-Session-Token": tok},
        )
        assert second_429.status_code == 429
        assert (
            ErrorResponse.model_validate(second_429.json()).error_code
            == "daily_session_quota_exceeded"
        )

    # T3.3 — Mid-stream exception emits sanitized error event (no stack trace/secret) and NO done.
    class _CrashingMidStreamWorkflow:
        async def run_turn(self, **kwargs: Any) -> ChatTurnResult:
            from commerce_ai.domain.models import TurnStreamEvent

            sink = kwargs.get("event_sink")
            if callable(sink):
                sink(
                    TurnStreamEvent(
                        event="intent",
                        data={
                            "action": "search",
                            "status": None,
                            "intent": None,
                            "language": "en",
                            "tier_used": "tier1",
                        },
                    )
                )
            raise RuntimeError("postgresql://admin:TopSecretDB@db:5432/prod Traceback frame")

    crash_app = create_app(
        _make_settings(tmp_path / "stream_crash.db"),
        workflow=_CrashingMidStreamWorkflow(),  # type: ignore[arg-type]
    )
    async with (
        crash_app.router.lifespan_context(crash_app),
        httpx.AsyncClient(transport=ASGITransport(app=crash_app), base_url="http://test") as client,
    ):
        crash_res = await client.post(
            "/api/v1/chat/stream",
            json={"message": "Anker earbuds"},
            headers={"X-Request-ID": "req-crash-sse-1"},
        )
        assert crash_res.status_code == 200
        frames = _parse_sse_frames(crash_res.text)
        assert [name for name, _ in frames] == ["intent", "error"]
        err_payload = ErrorResponse.model_validate(frames[1][1])
        assert err_payload.error_code == "internal_error"
        assert err_payload.retriable is True
        assert err_payload.request_id == "req-crash-sse-1"
        assert "TopSecretDB" not in crash_res.text
        assert "Traceback" not in crash_res.text

    # T3.4 — Mid-stream client disconnect still saves session, records spend, and logs completion.
    first_event_sent = asyncio.Event()
    finish_turn = asyncio.Event()
    session_store = InMemorySessionStore()

    class _SlowDisconnectWorkflow:
        async def run_turn(self, **kwargs: Any) -> ChatTurnResult:
            from commerce_ai.domain.models import CatalogSourceMode, SessionState, TurnStreamEvent

            sink = kwargs.get("event_sink")
            if callable(sink):
                sink(
                    TurnStreamEvent(
                        event="intent",
                        data={
                            "action": "search",
                            "status": None,
                            "intent": None,
                            "language": "en",
                            "tier_used": "tier1",
                        },
                    )
                )
            first_event_sent.set()
            await finish_turn.wait()
            await session_store.save_session(
                SessionState(session_id=kwargs["session_id"], turns=[])
            )
            return ChatTurnResult(
                session_id=kwargs["session_id"],
                status=TurnStatus.OK,
                reply="Done after disconnect",
                action=TurnAction.SEARCH,
                telemetry=TurnTelemetry(
                    catalog_called=True,
                    catalog_source_mode=CatalogSourceMode.LIVE,
                    catalog_cache_hit=False,
                    cache_layer="miss",
                    latency_ms=15.0,
                ),
            )

    disc_app = create_app(
        _make_settings(tmp_path / "stream_disc.db"),
        session_repository=session_store,
        workflow=_SlowDisconnectWorkflow(),  # type: ignore[arg-type]
    )
    caplog.set_level(logging.INFO)
    caplog.clear()
    async with disc_app.router.lifespan_context(disc_app):
        signer = disc_app.state.session_signer
        sid, tok = signer.mint()
        from starlette.requests import Request as StarletteRequest

        from commerce_ai.api.routes import chat_turn_stream
        from commerce_ai.api.schemas import ChatRequest

        scope = {
            "type": "http",
            "method": "POST",
            "path": "/api/v1/chat/stream",
            "headers": [(b"x-session-token", tok.encode("ascii"))],
            "client": ("127.0.0.1", 12345),
            "app": disc_app,
        }
        fake_req = StarletteRequest(scope)
        streaming_resp = await chat_turn_stream(
            request=fake_req,
            payload=ChatRequest(message="Anker earbuds"),
            settings=disc_app.state.settings,
            workflow=disc_app.state.workflow,
            session_signer=disc_app.state.session_signer,
            daily_quota_store=disc_app.state.daily_quota_store,
            spend_ledger=disc_app.state.spend_ledger,
            request_id="req-disconnect-1",
        )
        body_iter = streaming_resp.body_iterator
        first_chunk = await body_iter.__anext__()  # type: ignore[union-attr]
        assert b"event: intent" in first_chunk
        await first_event_sent.wait()
        await body_iter.aclose()  # type: ignore[attr-defined]
        finish_turn.set()
        # Allow detached worker task to complete session save, spend record, and log.
        await asyncio.sleep(0.05)

        saved_after = await session_store.get_session(sid)
        assert saved_after is not None
        spend_check = await disc_app.state.spend_ledger.check_spend_cap(cap_usd=Decimal("0.0001"))
        assert spend_check.current_spend_usd > Decimal("0")
        disc_logs = [
            r.msg
            for r in caplog.records
            if isinstance(r.msg, dict)
            and r.msg.get("event") == "chat_turn_completed"
            and r.msg.get("request_id") == "req-disconnect-1"
        ]
        assert len(disc_logs) == 1
        assert disc_logs[0]["endpoint"] == "chat_stream"
