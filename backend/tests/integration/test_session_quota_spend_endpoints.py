"""Integration tests for Group 4: signed sessions, daily quotas, and global spend cap."""

from __future__ import annotations

import io
import logging
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, cast

import fakeredis.aioredis
import httpx
from httpx import ASGITransport
from pydantic import SecretStr
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from commerce_ai.adapters.cache.memory import InMemoryTTLCache
from commerce_ai.adapters.catalog.cached_provider import CachedCatalogProvider
from commerce_ai.adapters.catalog.seed_provider import SeedCatalogProvider
from commerce_ai.adapters.llm.fake import FakeLLMClient
from commerce_ai.adapters.observability.logging import configure_logging
from commerce_ai.adapters.quota import RedisDailyQuotaStore, RedisSpendLedger
from commerce_ai.api.schemas import ChatResponse, ErrorResponse, SearchResponse
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.models import (
    CatalogSearchResult,
    CatalogSourceMode,
    LLMResponse,
    SearchIntent,
    TurnAction,
    TurnStatus,
)
from commerce_ai.domain.ports import CatalogProvider
from commerce_ai.main import create_app


class _FakeClock:
    def __init__(self, dt: datetime) -> None:
        self.now = dt.timestamp()

    def __call__(self) -> float:
        return self.now


class _SpyLiveCatalogProvider:
    """CatalogProvider stub simulating LIVE Serper calls and counting upstream invocations."""

    def __init__(self, inner: CatalogProvider | None = None) -> None:
        self._inner = inner or SeedCatalogProvider()
        self.calls: int = 0

    async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
        self.calls += 1
        res = await self._inner.search_offers(intent)
        return res.model_copy(
            update={
                "source_mode": CatalogSourceMode.LIVE,
                "cache_hit": False,
                "billable_credits": 1,
            }
        )


_IN_MEMORY_SQLITE_URL = "sqlite+aiosqlite:///:memory:"


def _make_settings(db_url: str = _IN_MEMORY_SQLITE_URL, **overrides: Any) -> AppSettings:
    defaults: dict[str, Any] = {
        "_env_file": None,
        "database_url": db_url,
        "catalog_mode": "seed",
        "llm_mode": "fake",
        "explain_mode": "auto",
        "rate_limit_rpm": 0,
        "session_signing_secret": SecretStr("integration-test-signing-key-32-bytes!!"),
    }
    defaults.update(overrides)
    return AppSettings(**defaults)


async def test_signed_session_mint_multiturn_and_reject_invalid_tokens() -> None:
    """T2.1 & T3.1 — Mint X-Session-Token, persist multi-turn state, reject bad tokens/raw IDs."""
    secret_val = "integration-test-signing-key-32-bytes!!"
    llm = FakeLLMClient(
        responses=[
            (
                '{"action": "search", "query": "Anker earbuds", '
                '"country": "EG", "store": "both", "language": "en"}'
            ),
            "Top verified Anker earbuds in Egypt.",
            '{"action": "compare", "language": "en"}',
            "Comparing your saved Anker earbuds offers.",
        ]
    )
    app = create_app(
        _make_settings(),
        llm_client=llm,
    )

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        # 1. Missing X-Session-Token -> mints v1.<32hex>.<sig>, omits session_id in JSON body
        t1 = await client.post(
            "/api/v1/chat",
            json={"message": "Find Anker earbuds", "country": "EG", "language": "en"},
        )
        assert t1.status_code == 200
        assert "session_id" not in t1.json()
        signed_token = t1.headers["X-Session-Token"]
        assert signed_token.startswith("v1.")
        b1 = ChatResponse.model_validate(t1.json())
        assert b1.status == TurnStatus.OK
        assert len(b1.top_offers) == 3

        # 2. Follow-up with signed X-Session-Token resumes session for COMPARE
        t2 = await client.post(
            "/api/v1/chat",
            json={"message": "compare these", "language": "en"},
            headers={"X-Session-Token": signed_token},
        )
        assert t2.status_code == 200
        b2 = ChatResponse.model_validate(t2.json())
        assert b2.action == TurnAction.COMPARE
        assert b2.top_offers == b1.top_offers

        # 3. Raw session_id in JSON body -> HTTP 422 validation_error
        raw_body = await client.post(
            "/api/v1/chat",
            json={"message": "hi", "session_id": "raw-spoofed-id"},
        )
        assert raw_body.status_code == 422
        assert ErrorResponse.model_validate(raw_body.json()).error_code == "validation_error"

        # 4. Tampered, truncated, empty, and unsigned UUID tokens -> HTTP 401 before workflow/quotas
        parts = signed_token.split(".")
        flipped = "A" if parts[2][0] != "A" else "B"
        tampered = f"{parts[0]}.{parts[1]}.{flipped}{parts[2][1:]}"
        calls_before_401 = llm.call_count

        for bad_token in (
            "",
            "tampered",
            tampered,
            f"v1.{parts[1]}",
            "123e4567-e89b-12d3-a456-426614174000",
        ):
            res_401 = await client.post(
                "/api/v1/chat",
                json={"message": "عايز سماعة أنكر", "language": "ar"},
                headers={"X-Session-Token": bad_token},
            )
            assert res_401.status_code == 401
            err = ErrorResponse.model_validate(res_401.json())
            assert err.error_code == "invalid_session_token"
            assert err.retriable is False
            assert secret_val not in res_401.text
            assert "X-Session-Token" not in res_401.headers

        assert llm.call_count == calls_before_401


async def test_daily_session_and_ip_quotas_429_and_redis_fail_open() -> None:
    """T2.2 & T3.2 — Daily session/IP quotas return 429 + Retry-After; Redis down fails open."""
    # Part A: Session quota (2/day) vs IP quota (4/day) across /chat and /search
    app = create_app(
        _make_settings(
            daily_session_quota=2,
            daily_ip_quota=4,
        ),
        llm_client=None,
    )

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=ASGITransport(app=app, client=("198.51.100.10", 5000)),
            base_url="http://test",
        ) as client,
    ):
        c1 = await client.post("/api/v1/chat", json={"message": "عايز سماعة أنكر"})
        assert c1.status_code == 200
        tok_1 = c1.headers["X-Session-Token"]

        c2 = await client.post(
            "/api/v1/chat",
            json={"message": "سماعة أنكر تحت 2000"},
            headers={"X-Session-Token": tok_1},
        )
        assert c2.status_code == 200

        # 3rd message on same session exceeds daily_session_quota=2 -> 429 (Arabic message)
        # F-24: Session-quota 429 MUST NOT burn IP quota (IP count stays at 2/4)!
        c3_sess_429 = await client.post(
            "/api/v1/chat",
            json={"message": "سماعة أنكر"},
            headers={"X-Session-Token": tok_1},
        )
        assert c3_sess_429.status_code == 429
        assert int(c3_sess_429.headers["Retry-After"]) >= 1
        err_sess = ErrorResponse.model_validate(c3_sess_429.json())
        assert err_sess.error_code == "daily_session_quota_exceeded"
        assert "للحد اليومي" in err_sess.message

        # Because c3_sess_429 did NOT burn IP quota, TWO more requests still fit in daily_ip_quota=4
        s1 = await client.post("/api/v1/search", json={"query": "Anker earbuds", "language": "en"})
        assert s1.status_code == 200
        c4_fresh_ok = await client.post(
            "/api/v1/chat",
            json={"message": "Anker earbuds", "language": "en"},
        )
        assert c4_fresh_ok.status_code == 200

        # 5th non-rejected request from this IP exceeds daily_ip_quota=4 -> 429
        c5_ip_429 = await client.post(
            "/api/v1/chat",
            json={"message": "Anker earbuds", "language": "en"},
        )
        assert c5_ip_429.status_code == 429
        assert int(c5_ip_429.headers["Retry-After"]) >= 1
        err_ip = ErrorResponse.model_validate(c5_ip_429.json())
        assert err_ip.error_code == "daily_ip_quota_exceeded"
        assert "daily" in err_ip.message.lower()

        s2_ip_429 = await client.post(
            "/api/v1/search",
            json={"query": "Anker earbuds", "language": "en"},
        )
        assert s2_ip_429.status_code == 429
        assert ErrorResponse.model_validate(s2_ip_429.json()).error_code == (
            "daily_ip_quota_exceeded"
        )

    # Part B: Mid-flight Redis outage on quota store fails open to local counter (no HTTP 500)
    secret_pw = "quota-midflight-pw"
    secret_url = f"redis://default:{secret_pw}@127.0.0.1:6379/0"
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)

    class _FlakyQuotaRedis:
        def __init__(self) -> None:
            self.broken = False

        def pipeline(self, *, transaction: bool = False) -> Any:
            if self.broken:
                raise RedisConnectionError(f"socket dropped {secret_url}")
            return fake_redis.pipeline(transaction=transaction)

        async def expire(self, key: str, seconds: int) -> Any:
            return await fake_redis.expire(key, seconds)

    flaky_client = _FlakyQuotaRedis()
    quota_store = RedisDailyQuotaStore(
        client=cast(Redis, flaky_client),
        redis_url=secret_url,
        cooldown_seconds=30.0,
        clock=_FakeClock(datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)),
    )
    outage_app = create_app(
        _make_settings(
            daily_ip_quota=2,
            daily_session_quota=10,
        ),
        llm_client=None,
        daily_quota_store=quota_store,
    )
    try:
        async with (
            outage_app.router.lifespan_context(outage_app),
            httpx.AsyncClient(
                transport=ASGITransport(app=outage_app, client=("198.51.100.55", 5001)),
                base_url="http://test",
            ) as outage_client,
        ):
            assert (
                await outage_client.post("/api/v1/search", json={"query": "Anker earbuds"})
            ).status_code == 200
            flaky_client.broken = True
            # Local fallback counter allows 2 requests, then returns 429 (never 500)
            assert (
                await outage_client.post("/api/v1/search", json={"query": "Anker earbuds"})
            ).status_code == 200
            assert (
                await outage_client.post("/api/v1/search", json={"query": "Anker earbuds"})
            ).status_code == 200
            blocked = await outage_client.post("/api/v1/search", json={"query": "Anker earbuds"})
            assert blocked.status_code == 429
            assert secret_pw not in blocked.text
    finally:
        await fake_redis.aclose()


async def test_spend_cap_triggers_degraded_mode_cache_hit_and_miss() -> None:
    """T2.3 & T3.4 — Combined LLM + Serper spend cap enforces 0 LLM/Serper calls & 503 miss."""
    upstream = _SpyLiveCatalogProvider(SeedCatalogProvider())
    cached_catalog = CachedCatalogProvider(
        upstream, InMemoryTTLCache(max_entries=32), ttl_seconds=600
    )
    llm = FakeLLMClient(
        responses=[
            LLMResponse(
                content=(
                    '{"action": "search", "query": "Anker earbuds", '
                    '"country": "EG", "store": "both", "language": "en"}'
                ),
                provider="gemini",
                model="gemini-2.5-flash",
                input_tokens=1000,
                output_tokens=200,
            ),
            LLMResponse(
                content="Top Anker earbuds in Egypt.",
                provider="gemini",
                model="gemini-2.5-flash",
                input_tokens=1000,
                output_tokens=200,
            ),
            '{"action": "search", "query": "should never run"}',
        ]
    )
    # Call 1 cost: (2000 * 0.15/1M) + (400 * 0.60/1M) + 0.0005 Serper = 0.0003 + 0.00024 + 0.0005
    # = $0.001040 -> set cap to $0.0010 so 1st turn breaches cap for all subsequent requests.
    app = create_app(
        _make_settings(
            daily_spend_cap_usd=Decimal("0.0010"),
            serper_cost_per_call_usd=Decimal("0.0005"),
        ),
        catalog_provider=cached_catalog,
        llm_client=llm,
    )

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        # Turn 1: under cap -> executes normally, warms cache for "Anker earbuds", records $0.001040
        r1 = await client.post(
            "/api/v1/chat",
            json={"message": "Find Anker earbuds", "country": "EG", "language": "en"},
        )
        assert r1.status_code == 200
        assert "X-Degraded-Mode" not in r1.headers
        assert llm.call_count == 2
        assert upstream.calls == 1

        # Turn 2: cap reached -> /chat cache hit returns OK + cards + X-Degraded-Mode: spend_cap
        r2 = await client.post(
            "/api/v1/chat",
            json={"message": "Anker earbuds", "country": "EG", "language": "en"},
        )
        assert r2.status_code == 200
        assert r2.headers["X-Degraded-Mode"] == "spend_cap"
        b2 = ChatResponse.model_validate(r2.json())
        assert b2.status == TurnStatus.OK
        assert len(b2.top_offers) == 3
        assert b2.telemetry.llm_calls == 0
        assert b2.telemetry.catalog_cache_hit is True
        assert b2.telemetry.degraded_reason == "spend_cap_exceeded"
        assert llm.call_count == 2
        assert upstream.calls == 1

        # Turn 3: /chat cache miss -> DEGRADED, top_offers=[], honest reply, 0 calls
        r3 = await client.post(
            "/api/v1/chat",
            json={"message": "قلاية هوائية في مصر", "country": "EG", "language": "ar"},
        )
        assert r3.status_code == 200
        assert r3.headers["X-Degraded-Mode"] == "spend_cap"
        b3 = ChatResponse.model_validate(r3.json())
        assert b3.status == TurnStatus.DEGRADED
        assert b3.top_offers == []
        assert b3.telemetry.llm_calls == 0
        assert b3.telemetry.degraded_reason == "spend_cap_exceeded"
        assert "الحد اليومي" in b3.reply

        # Direct /search cache hit -> 200 + X-Degraded-Mode: spend_cap, 0 Serper calls
        s_hit = await client.post(
            "/api/v1/search",
            json={"query": "Anker earbuds", "country": "EG", "language": "en"},
        )
        assert s_hit.status_code == 200
        assert s_hit.headers["X-Degraded-Mode"] == "spend_cap"
        assert SearchResponse.model_validate(s_hit.json()).cache_hit is True

        # Direct /search cache miss -> HTTP 503 spend_cap_cache_miss, 0 Serper calls
        s_miss = await client.post(
            "/api/v1/search",
            json={"query": "Samsung Galaxy S24", "country": "EG", "language": "en"},
        )
        assert s_miss.status_code == 503
        assert s_miss.headers["X-Degraded-Mode"] == "spend_cap"
        err_503 = ErrorResponse.model_validate(s_miss.json())
        assert err_503.error_code == "spend_cap_cache_miss"
        assert err_503.retriable is True
        assert upstream.calls == 1
        assert llm.call_count == 2


async def test_spend_ledger_redis_outage_fails_closed_with_alert_log() -> None:
    """T3.3 — Mid-flight Redis outage on spend ledger fails closed + logs scrubbed ERROR."""
    secret_pw = "spend-outage-secret-pw"
    secret_url = f"redis://default:{secret_pw}@127.0.0.1:6379/0"
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)

    class _OutageSpendRedis:
        def __init__(self) -> None:
            self.broken = False

        async def get(self, key: str) -> Any:
            if self.broken:
                raise RedisConnectionError(f"GET timeout {secret_url} password={secret_pw}")
            return await fake_redis.get(key)

        def pipeline(self, *, transaction: bool = False) -> Any:
            if self.broken:
                raise RedisConnectionError(f"PIPE timeout {secret_url}")
            return fake_redis.pipeline(transaction=transaction)

        async def expire(self, key: str, seconds: int) -> Any:
            if self.broken:
                raise RedisConnectionError(f"EXPIRE timeout {secret_url}")
            return await fake_redis.expire(key, seconds)

    outage_redis = _OutageSpendRedis()
    spend_ledger = RedisSpendLedger(client=cast(Redis, outage_redis), redis_url=secret_url)
    upstream = _SpyLiveCatalogProvider(SeedCatalogProvider())
    cached_catalog = CachedCatalogProvider(
        upstream, InMemoryTTLCache(max_entries=16), ttl_seconds=600
    )
    llm = FakeLLMClient(
        responses=[
            '{"action": "search", "query": "Anker earbuds", "country": "EG", "language": "en"}',
            "Normal summary.",
        ]
    )
    settings = _make_settings(
        daily_spend_cap_usd=Decimal("40.00"),
        log_json=True,
    )
    log_stream = io.StringIO()
    app = create_app(
        settings,
        catalog_provider=cached_catalog,
        llm_client=llm,
        spend_ledger=spend_ledger,
    )
    configure_logging(settings, stream=log_stream)

    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            # Healthy request warms cache
            ok_res = await client.post(
                "/api/v1/chat",
                json={"message": "Anker earbuds", "country": "EG", "language": "en"},
            )
            assert ok_res.status_code == 200
            assert upstream.calls == 1
            assert llm.call_count == 2

            # Break Redis mid-flight -> fail closed into spend_cap_mode
            outage_redis.broken = True

            deg_hit = await client.post(
                "/api/v1/chat",
                json={"message": "Anker earbuds", "country": "EG", "language": "en"},
            )
            assert deg_hit.status_code == 200
            assert deg_hit.headers["X-Degraded-Mode"] == "spend_cap"
            b_hit = ChatResponse.model_validate(deg_hit.json())
            assert b_hit.status == TurnStatus.OK
            assert len(b_hit.top_offers) == 3
            assert b_hit.telemetry.degraded_reason == "spend_ledger_unavailable"
            assert b_hit.telemetry.llm_calls == 0

            deg_search_miss = await client.post(
                "/api/v1/search",
                json={"query": "Uncached Laptop", "country": "EG", "language": "en"},
            )
            assert deg_search_miss.status_code == 503
            assert deg_search_miss.headers["X-Degraded-Mode"] == "spend_cap"
            assert ErrorResponse.model_validate(deg_search_miss.json()).error_code == (
                "spend_cap_cache_miss"
            )
            assert upstream.calls == 1
            assert llm.call_count == 2

        logged = log_stream.getvalue()
        assert "Spend ledger unavailable" in logged
        assert '"level": "error"' in logged
        assert secret_pw not in logged
    finally:
        await fake_redis.aclose()
        logging.getLogger().handlers = [
            h
            for h in logging.getLogger().handlers
            if getattr(h, "_commerce_ai_managed", False) is not True
        ]


async def test_f11_delete_session_endpoint_auth_idempotency_and_erasure() -> None:
    """F-11 — DELETE /api/v1/session requires valid token (401 on bad), deletes row (204)."""
    from commerce_ai.domain.errors import SessionStoreError

    llm = FakeLLMClient(
        responses=[
            (
                '{"action": "search", "query": "Anker earbuds", '
                '"country": "EG", "store": "both", "language": "en"}'
            ),
            "Top verified Anker earbuds in Egypt.",
            '{"action": "compare", "language": "en"}',
        ]
    )
    app = create_app(_make_settings(), llm_client=llm)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        # OpenAPI exposes DELETE /api/v1/session
        openapi = (await client.get("/openapi.json")).json()
        del_op = openapi["paths"]["/api/v1/session"]["delete"]
        assert {"204", "401"}.issubset(set(del_op["responses"].keys()))

        # Create persisted session via /api/v1/chat
        t1 = await client.post(
            "/api/v1/chat",
            json={"message": "Find Anker earbuds", "country": "EG", "language": "en"},
        )
        assert t1.status_code == 200
        signed_token = t1.headers["X-Session-Token"]
        sid = app.state.session_signer.verify(signed_token)
        assert sid is not None
        assert await app.state.session_repository.get_session(sid) is not None

        # Missing, empty, malformed, and forged tokens -> 401 and row remains intact
        parts = signed_token.split(".")
        flipped = "A" if parts[2][0] != "A" else "B"
        forged = f"{parts[0]}.{parts[1]}.{flipped}{parts[2][1:]}"
        for bad_headers in (
            {},
            {"X-Session-Token": ""},
            {"X-Session-Token": "not-a-token"},
            {"X-Session-Token": forged},
        ):
            r_401 = await client.delete("/api/v1/session", headers=bad_headers)
            assert r_401.status_code == 401
            assert "X-Session-Token" not in r_401.headers
            assert ErrorResponse.model_validate(r_401.json()).error_code == "invalid_session_token"
        assert await app.state.session_repository.get_session(sid) is not None

        # Valid token -> 204 No Content and persisted DB row is physically deleted
        r_del1 = await client.delete(
            "/api/v1/session",
            headers={"X-Session-Token": signed_token, "X-Request-ID": "req-del-1"},
        )
        assert r_del1.status_code == 204
        assert r_del1.content == b""
        assert r_del1.headers["X-Request-ID"] == "req-del-1"
        assert "X-Session-Token" not in r_del1.headers
        assert await app.state.session_repository.get_session(sid) is None

        # Idempotent repeat DELETE -> still 204 No Content
        r_del2 = await client.delete(
            "/api/v1/session",
            headers={"X-Session-Token": signed_token, "X-Request-ID": "req-del-2"},
        )
        assert r_del2.status_code == 204
        assert r_del2.content == b""

        # Subsequent COMPARE turn sees no saved offers (transitions to CLARIFY)
        t_after = await client.post(
            "/api/v1/chat",
            json={"message": "compare these", "language": "en"},
            headers={"X-Session-Token": signed_token},
        )
        assert t_after.status_code == 200
        b_after = ChatResponse.model_validate(t_after.json())
        assert b_after.action == TurnAction.CLARIFY
        assert b_after.top_offers == []

        # Outage on session_repository.delete_session -> graceful 503 (never 500 or sid leak)
        class _FailingDeleteRepo:
            async def get_session(self, session_id: str) -> Any:
                return None

            async def save_session(self, state: Any, ttl_seconds: int = 86400) -> None:
                return None

            async def delete_session(self, session_id: str) -> None:
                raise SessionStoreError(f"DB offline for {session_id}")

        app.state.session_repository = _FailingDeleteRepo()
        r_503 = await client.delete(
            "/api/v1/session",
            headers={"X-Session-Token": signed_token, "X-Request-ID": "req-del-503"},
        )
        assert r_503.status_code == 503
        err_503 = ErrorResponse.model_validate(r_503.json())
        assert err_503.error_code == "session_store_unavailable"
        assert err_503.retriable is True
        assert sid not in r_503.text


async def test_f24_dual_key_session_rotation_endpoint_continuity() -> None:
    """F-24 — Tokens minted before secret rotation continue working via previous_secret."""
    from commerce_ai.api.session_tokens import SessionTokenSigner

    old_secret = SecretStr("rotation-old-signing-secret-32-bytes!!")
    new_secret = SecretStr("rotation-new-signing-secret-32-bytes!!")
    old_signer = SessionTokenSigner(old_secret)
    old_sid, old_token = old_signer.mint()

    app = create_app(
        _make_settings(
            session_signing_secret=new_secret,
            session_signing_previous_secret=old_secret,
        )
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        res = await client.post(
            "/api/v1/chat",
            json={"message": "hello", "country": "EG", "language": "en"},
            headers={"X-Session-Token": old_token},
        )
        assert res.status_code == 200
        assert app.state.session_signer.verify(old_token) == old_sid
        assert await app.state.session_repository.get_session(old_sid) is not None
