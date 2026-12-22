"""Offline unit tests for Feature 6.2 feedback core, schemas, turn logs, and boundaries."""

from __future__ import annotations

import hashlib
import io
import json
import logging
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from commerce_ai.adapters.cache.memory import InMemoryTTLCache
from commerce_ai.adapters.observability.logging import configure_logging
from commerce_ai.api.feedback import (
    bind_request_to_session,
    build_feedback_binding_key,
    hash_session_id,
    record_session_feedback,
    safe_bind_request_to_session,
)
from commerce_ai.api.schemas import FeedbackRequest, FeedbackResponse
from commerce_ai.api.turn_logging import (
    emit_chat_turn_completed_log,
    emit_direct_search_completed_log,
    emit_feedback_recorded_log,
    emit_spend_recorded_log,
)
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.errors import CacheStoreError
from commerce_ai.domain.models import CountryCode, FeedbackRating, FeedbackRecord
from tests.conftest import get_src_imported_modules

BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = BACKEND_DIR.parent


class _ManualClock:
    def __init__(self, initial: float = 100.0) -> None:
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class _FailingSetCache(InMemoryTTLCache):
    async def set(self, key: str, value: str, ttl_seconds: int) -> None:
        raise CacheStoreError("redis://:supersecret@redis:6379/0 write error")


def test_feedback_settings_and_env_example() -> None:
    """T1.1 — AppSettings validates feedback TTL/prefix, safe_summary exposes both, .env.example."""
    settings = AppSettings(_env_file=None)
    assert settings.feedback_binding_ttl_seconds == 86400
    assert settings.feedback_key_prefix == "commerce_ai:feedback"

    summary = settings.safe_summary()
    assert summary["feedback_binding_ttl_seconds"] == 86400
    assert summary["feedback_key_prefix"] == "commerce_ai:feedback"

    with pytest.raises(ValidationError):
        AppSettings(_env_file=None, feedback_binding_ttl_seconds=0)
    with pytest.raises(ValidationError):
        AppSettings(_env_file=None, feedback_binding_ttl_seconds=-10)
    with pytest.raises(ValidationError):
        AppSettings(_env_file=None, feedback_key_prefix="   ")

    env_example = (BACKEND_DIR / ".env.example").read_text(encoding="utf-8")
    assert "FEEDBACK_BINDING_TTL_SECONDS=86400" in env_example
    assert "FEEDBACK_KEY_PREFIX=commerce_ai:feedback" in env_example


def test_session_hash_and_binding_key_helpers() -> None:
    """T1.2 — Session hash is deterministic 32-hex keyed HMAC, never raw sid or unsalted SHA-256."""
    from commerce_ai.api.session_tokens import SessionTokenSigner

    raw_sid = "0123456789abcdef0123456789abcdef"
    signing_secret = "unit-feedback-signing-secret-32-bytes!!"
    settings = AppSettings(_env_file=None, session_signing_secret=SecretStr(signing_secret))

    digest = hash_session_id(raw_sid, settings=settings)
    assert len(digest) == 32
    assert all(ch in "0123456789abcdef" for ch in digest)
    assert digest == hash_session_id(raw_sid, settings=settings)
    assert digest != raw_sid
    assert raw_sid not in digest
    unsalted = hashlib.sha256(raw_sid.encode("utf-8")).hexdigest()
    assert digest != unsalted
    assert digest != unsalted[:32]
    assert digest != SessionTokenSigner(signing_secret).sign(raw_sid).split(".")[2]

    # Ephemeral fallback when settings omitted is also 32-hex keyed HMAC (never unsalted SHA-256).
    fallback_digest = hash_session_id(raw_sid)
    assert len(fallback_digest) == 32
    assert fallback_digest == hash_session_id(raw_sid)
    assert fallback_digest != unsalted[:32]
    assert fallback_digest != digest

    key = build_feedback_binding_key("req-123", key_prefix="commerce_ai:feedback:")
    assert key == "commerce_ai:feedback:req-123"

    with pytest.raises(ValueError):
        hash_session_id("   ")
    with pytest.raises(ValueError):
        build_feedback_binding_key("   ")


async def test_feedback_binding_first_writer_wins_ttl_and_latest_rating_wins(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """T1.3 — Binding enforces 24h TTL, first-writer-wins, owner updates, and safe failure."""
    clock = _ManualClock(1000.0)
    store = InMemoryTTLCache(clock=clock)
    sid_owner = "aaaa1111aaaa1111aaaa1111aaaa1111"
    sid_other = "bbbb2222bbbb2222bbbb2222bbbb2222"

    assert (
        await bind_request_to_session(
            store=store,
            request_id="req-bind-1",
            session_id=sid_owner,
            ttl_seconds=86400,
            key_prefix="commerce_ai:feedback",
        )
        is True
    )
    key = build_feedback_binding_key("req-bind-1", key_prefix="commerce_ai:feedback")
    stored_initial = json.loads((await store.get(key)) or "{}")
    assert stored_initial == {"session_hash": hash_session_id(sid_owner), "rating": None}

    # First-writer-wins: another session attempting to bind the same request_id is rejected.
    assert (
        await bind_request_to_session(
            store=store,
            request_id="req-bind-1",
            session_id=sid_other,
            ttl_seconds=86400,
            key_prefix="commerce_ai:feedback",
        )
        is False
    )
    stored_after_race = json.loads((await store.get(key)) or "{}")
    assert stored_after_race["session_hash"] == hash_session_id(sid_owner)

    # Foreign session cannot record feedback.
    assert (
        await record_session_feedback(
            store=store,
            request_id="req-bind-1",
            session_id=sid_other,
            rating=FeedbackRating.DOWN,
            ttl_seconds=86400,
            key_prefix="commerce_ai:feedback",
        )
        is False
    )

    # Owner records up then updates to down (latest wins).
    assert (
        await record_session_feedback(
            store=store,
            request_id="req-bind-1",
            session_id=sid_owner,
            rating=FeedbackRating.UP,
            ttl_seconds=86400,
            key_prefix="commerce_ai:feedback",
        )
        is True
    )
    assert json.loads((await store.get(key)) or "{}")["rating"] == "up"

    assert (
        await record_session_feedback(
            store=store,
            request_id="req-bind-1",
            session_id=sid_owner,
            rating=FeedbackRating.DOWN,
            ttl_seconds=86400,
            key_prefix="commerce_ai:feedback",
        )
        is True
    )
    assert json.loads((await store.get(key)) or "{}")["rating"] == "down"

    # Re-binding same request_id by owner does not wipe stored rating.
    assert (
        await bind_request_to_session(
            store=store,
            request_id="req-bind-1",
            session_id=sid_owner,
            ttl_seconds=86400,
            key_prefix="commerce_ai:feedback",
        )
        is True
    )
    assert json.loads((await store.get(key)) or "{}")["rating"] == "down"

    # Expires cleanly after 86400 seconds.
    clock.advance(86400.0)
    assert (
        await record_session_feedback(
            store=store,
            request_id="req-bind-1",
            session_id=sid_owner,
            rating=FeedbackRating.UP,
            ttl_seconds=86400,
            key_prefix="commerce_ai:feedback",
        )
        is False
    )

    # safe_bind_request_to_session and record_session_feedback share settings-keyed session_hash.
    keyed_store = InMemoryTTLCache(clock=clock)
    keyed_settings = AppSettings(
        _env_file=None,
        session_signing_secret=SecretStr("feedback-binding-keyed-secret-32-bytes!!"),
    )
    assert (
        await safe_bind_request_to_session(
            store=keyed_store,
            request_id="req-keyed-1",
            session_id=sid_owner,
            settings=keyed_settings,
        )
        is True
    )
    keyed_raw = await keyed_store.get(build_feedback_binding_key("req-keyed-1"))
    assert json.loads(keyed_raw or "{}")["session_hash"] == hash_session_id(
        sid_owner, settings=keyed_settings
    )
    assert (
        await record_session_feedback(
            store=keyed_store,
            request_id="req-keyed-1",
            session_id=sid_owner,
            rating=FeedbackRating.UP,
            ttl_seconds=86400,
            settings=keyed_settings,
        )
        is True
    )
    # Different key must not match binding ownership.
    other_settings = AppSettings(
        _env_file=None,
        session_signing_secret=SecretStr("different-binding-keyed-secret-32-bytes!"),
    )
    assert (
        await record_session_feedback(
            store=keyed_store,
            request_id="req-keyed-1",
            session_id=sid_owner,
            rating=FeedbackRating.DOWN,
            ttl_seconds=86400,
            settings=other_settings,
        )
        is False
    )

    # safe_bind_request_to_session swallows CacheStoreError and scrubs secrets.
    caplog.set_level(logging.WARNING)
    failing_store = _FailingSetCache()
    settings = AppSettings(_env_file=None, redis_url="redis://:supersecret@redis:6379/0")
    assert (
        await safe_bind_request_to_session(
            store=failing_store,
            request_id="req-bind-fail",
            session_id=sid_owner,
            settings=settings,
        )
        is False
    )
    assert "supersecret" not in caplog.text


def test_feedback_domain_record_and_hexagonal_boto3_boundary() -> None:
    """T1.8 — FeedbackRecord validation and zero vendor/boto3 imports in domain/agent/src."""
    rec = FeedbackRecord(
        request_id="req-1",
        session_hash="a" * 64,
        rating=FeedbackRating.UP,
    )
    assert rec.rating == "up"
    with pytest.raises(ValidationError):
        FeedbackRecord.model_validate(
            {
                "request_id": "req-1",
                "session_hash": "a" * 64,
                "rating": "up",
                "comment": "free text forbidden",
            }
        )

    src_root = BACKEND_DIR / "src" / "commerce_ai"
    forbidden_vendor = {
        "httpx",
        "redis",
        "sqlalchemy",
        "langfuse",
        "structlog",
        "fastapi",
        "boto3",
        "botocore",
        "serper",
        "openai",
        "groq",
        "google",
    }
    for py_file in src_root.rglob("*.py"):
        rel_parts = py_file.relative_to(src_root).parts
        in_domain_or_agent = rel_parts[0] in {"domain", "agent"}
        for mod in get_src_imported_modules(py_file):
            top = mod.split(".")[0]
            assert top not in {"boto3", "botocore"}, f"AWS SDK import {mod} in {py_file}"
            if in_domain_or_agent:
                assert top not in forbidden_vendor, f"Vendor import {mod} in {py_file}"
                assert not mod.startswith("commerce_ai.adapters"), (
                    f"Adapter import {mod} in {py_file}"
                )


def test_feedback_schemas_validation_and_extra_forbid() -> None:
    """T1.4 — FeedbackRequest / FeedbackResponse enforce strict schema and regex bounds."""
    valid = FeedbackRequest(request_id="req_abc-123:45.6", rating=FeedbackRating.UP)
    assert valid.country == CountryCode.EG
    assert valid.language is None

    resp = FeedbackResponse(request_id="req_abc-123:45.6", rating=FeedbackRating.DOWN)
    assert resp.status == "recorded"

    for invalid_payload in (
        {"request_id": "req-1", "rating": "up", "comment": "free text"},
        {"request_id": "req-1", "rating": "neutral"},
        {"request_id": "", "rating": "up"},
        {"request_id": "req with spaces", "rating": "up"},
        {"request_id": "req-1\n", "rating": "up"},
        {"request_id": "a" * 129, "rating": "up"},
        {"request_id": "req-1", "rating": "up", "country": "US"},
    ):
        with pytest.raises(ValidationError):
            FeedbackRequest.model_validate(invalid_payload)


def test_standardized_turn_spend_and_feedback_log_events() -> None:
    """T1.6 & T1.7 — JSON-native types on chat_turn_completed, spend_recorded, feedback_recorded."""
    raw_secret = "sk-SecretUnitLogTest999"
    settings = AppSettings(
        _env_file=None,
        log_json=True,
        openai_api_key=SecretStr(raw_secret),
    )
    stream = io.StringIO()
    configure_logging(settings, stream=stream)
    try:
        emit_chat_turn_completed_log(
            endpoint="chat_stream",
            cache_layer="l1",
            prompt_version="1",
            scoring_version="1",
            catalog_version="1",
            latency_ms=123.4567,
            request_id="req-log-1",
            session_hash="b" * 64,
            tier="tier1",
            llm_fallback_used=True,
            status="degraded",
            degraded_reason="catalog_provider_error:serper",
            scope="shopping",
            cost_usd=Decimal("0.000809"),
            llm_cost_usd=Decimal("0.000309"),
            catalog_cost_usd=Decimal("0.0005"),
            llm_calls=1,
            tokens_in=450,
            tokens_out=60,
            llm_provider="groq",
            breaker_states={"gemini": "open", "groq": "closed", "serper": "closed"},
            country="SA",
        )
        emit_spend_recorded_log(
            request_id="req-log-1",
            cost_usd=Decimal("0.000809"),
            source="chat_stream",
        )
        emit_feedback_recorded_log(
            request_id="req-log-1",
            session_hash="b" * 64,
            rating="down",
        )
    finally:
        logging.getLogger().handlers = [
            h
            for h in logging.getLogger().handlers
            if getattr(h, "_commerce_ai_managed", False) is not True
        ]

    lines = [json.loads(line) for line in stream.getvalue().strip().splitlines() if line.strip()]
    assert len(lines) == 3
    turn_evt, spend_evt, fb_evt = lines

    assert turn_evt["event"] == "chat_turn_completed"
    assert turn_evt["request_id"] == "req-log-1"
    assert turn_evt["session_hash"] == "b" * 64
    assert turn_evt["tier"] == "tier1"
    assert turn_evt["llm_fallback_used"] is True
    assert turn_evt["status"] == "degraded"
    assert turn_evt["degraded"] is True
    assert turn_evt["degraded_reason"] == "catalog_provider_error:serper"
    assert turn_evt["scope"] == "shopping"
    assert type(turn_evt["cost_usd"]) is float
    assert type(turn_evt["llm_cost_usd"]) is float
    assert type(turn_evt["catalog_cost_usd"]) is float
    assert turn_evt["cost_usd"] == pytest.approx(0.000809)
    assert type(turn_evt["llm_calls"]) is int
    assert type(turn_evt["tokens_in"]) is int
    assert type(turn_evt["tokens_out"]) is int
    assert turn_evt["llm_provider"] == "groq"
    assert turn_evt["breaker_open"] is True
    assert turn_evt["breaker_states"] == {
        "gemini": "open",
        "groq": "closed",
        "serper": "closed",
    }
    assert turn_evt["country"] == "SA"
    assert turn_evt["cache_layer"] == "l1"
    assert turn_evt["prompt_version"] == "1"
    assert turn_evt["scoring_version"] == "1"
    assert turn_evt["catalog_version"] == "1"
    assert type(turn_evt["latency_ms"]) is float
    for forbidden_key in ("message", "user_input", "session_id", "x_session_token"):
        assert forbidden_key not in turn_evt

    assert spend_evt["event"] == "spend_recorded"
    assert spend_evt["request_id"] == "req-log-1"
    assert type(spend_evt["cost_usd"]) is float
    assert spend_evt["cost_usd"] == pytest.approx(0.000809)
    assert spend_evt["source"] == "chat_stream"

    assert fb_evt["event"] == "feedback_recorded"
    assert fb_evt["request_id"] == "req-log-1"
    assert fb_evt["session_hash"] == "b" * 64
    assert fb_evt["rating"] == "down"
    assert set(fb_evt.keys()) == {
        "event",
        "level",
        "logger",
        "timestamp",
        "request_id",
        "session_hash",
        "rating",
        "app_env",
        "release",
    }
    assert raw_secret not in stream.getvalue()

    # Passing session_id + settings routes through keyed HMAC and never emits raw session_id.
    keyed_stream = io.StringIO()
    keyed_settings = AppSettings(
        _env_file=None,
        log_json=True,
        session_signing_secret=SecretStr("turn-log-signing-secret-at-least-32-bytes!"),
    )
    raw_sid = "fedcba9876543210fedcba9876543210"
    configure_logging(keyed_settings, stream=keyed_stream)
    try:
        emit_chat_turn_completed_log(
            endpoint="chat",
            cache_layer="miss",
            prompt_version="1",
            scoring_version="1",
            catalog_version="1",
            latency_ms=10.0,
            request_id="req-keyed-log",
            session_id=raw_sid,
            settings=keyed_settings,
        )
        emit_feedback_recorded_log(
            request_id="req-keyed-log",
            session_id=raw_sid,
            settings=keyed_settings,
            rating="up",
        )
    finally:
        logging.getLogger().handlers = [
            h
            for h in logging.getLogger().handlers
            if getattr(h, "_commerce_ai_managed", False) is not True
        ]
    keyed_lines = [
        json.loads(line) for line in keyed_stream.getvalue().strip().splitlines() if line.strip()
    ]
    assert len(keyed_lines) == 2
    expected_keyed_hash = hash_session_id(raw_sid, settings=keyed_settings)
    assert len(expected_keyed_hash) == 32
    assert keyed_lines[0]["session_hash"] == expected_keyed_hash
    assert keyed_lines[1]["session_hash"] == expected_keyed_hash
    assert raw_sid not in keyed_stream.getvalue()


def test_f46_f67_f73_f77_f80_turn_logging_degraded_tier_tokens_and_direct_search() -> None:
    """F-46/67/73/77/80 — degraded_reason flag, tier normalization, full fields & search log."""
    settings = AppSettings(
        _env_file=None,
        log_json=True,
        app_env="staging",
        app_release="0.1.0-rc3",
        catalog_version="v2026.12",
        session_signing_secret=SecretStr("staging-turn-logging-secret-32-bytes!!"),
    )
    stream = io.StringIO()
    configure_logging(settings, stream=stream)
    try:
        # F-67 + F-77 + F-80: status="ok" with non-null degraded_reason -> degraded=True;
        # rule_fallback / tier2 normalized to "rule_fallback"; cache_hit_type + token fields.
        emit_chat_turn_completed_log(
            endpoint="chat",
            cache_layer="l2",
            prompt_version="1",
            scoring_version="1",
            catalog_version="v2026.12",
            latency_ms=42.5,
            request_id="req-f67-1",
            session_hash="c" * 32,
            settings=settings,
            tier="tier2",
            status="ok",
            action="search",
            degraded_reason="llm_provider_error:groq",
            top_offers_count=3,
            tokens_in=450,
            cached_input_tokens=120,
            tokens_out=95,
            reasoning_tokens=20,
            llm_provider="groq",
            llm_model="groq/openai/gpt-oss-20b",
            stage_latencies_ms={"session_load": 1.2, "intent_llm": 30.5, "l2_lookup": 0.9},
        )
        # F-77: refused turn mislabeled as tier0 normalizes cleanly to "guardrail".
        emit_chat_turn_completed_log(
            endpoint="chat",
            cache_layer=None,
            prompt_version="1",
            scoring_version="1",
            catalog_version="v2026.12",
            latency_ms=1.1,
            request_id="req-f77-refused",
            session_hash="c" * 32,
            settings=settings,
            tier="tier0",
            status="refused",
            action="refuse",
        )
        # F-73 + F-80: spend_recorded emits model, tokens, versions, app_env, release.
        emit_spend_recorded_log(
            request_id="req-f67-1",
            cost_usd=Decimal("0.001120"),
            source="chat",
            llm_model="groq/openai/gpt-oss-20b",
            cached_input_tokens=120,
            reasoning_tokens=20,
            settings=settings,
        )
        # F-46: direct_search_completed structured log helper.
        emit_direct_search_completed_log(
            request_id="req-f46-search",
            country="AE",
            store="amazon",
            language="en",
            source_mode="live",
            cache_hit=True,
            total_candidates=9,
            returned_offers_count=3,
            filtered_accessories_count=2,
            filtered_outliers_count=1,
            degraded_fewer_than_k=False,
            latency_ms=18.4,
            cost_usd=Decimal("0.0"),
            breaker_states={"serper": "closed"},
            stage_latencies_ms={"catalog": 14.2, "ranking": 1.5},
            settings=settings,
        )
    finally:
        logging.getLogger().handlers = [
            h
            for h in logging.getLogger().handlers
            if getattr(h, "_commerce_ai_managed", False) is not True
        ]

    events = [json.loads(line) for line in stream.getvalue().strip().splitlines() if line.strip()]
    assert len(events) == 4
    turn_deg, turn_ref, spend_evt, search_evt = events

    assert turn_deg["degraded"] is True
    assert turn_deg["tier"] == "rule_fallback"
    assert turn_deg["cache_hit"] is True
    assert turn_deg["cache_hit_type"] == "l2"
    assert turn_deg["llm_model"] == "groq/openai/gpt-oss-20b"
    assert turn_deg["cached_input_tokens"] == 120
    assert turn_deg["reasoning_tokens"] == 20
    assert turn_deg["top_offers_count"] == 3
    assert turn_deg["action"] == "search"
    assert turn_deg["stage_latencies_ms"]["intent_llm"] == pytest.approx(30.5)
    assert turn_deg["app_env"] == "staging"
    assert turn_deg["release"] == "0.1.0-rc3"

    assert turn_ref["tier"] == "guardrail"
    assert turn_ref["cache_hit"] is False
    assert turn_ref["cache_hit_type"] == "none"
    assert turn_ref["degraded"] is False

    assert spend_evt["event"] == "spend_recorded"
    assert spend_evt["llm_model"] == "groq/openai/gpt-oss-20b"
    assert spend_evt["cached_input_tokens"] == 120
    assert spend_evt["reasoning_tokens"] == 20
    assert spend_evt["scoring_version"] == "1"
    assert spend_evt["catalog_version"] == "v2026.12"
    assert spend_evt["app_env"] == "staging"
    assert spend_evt["release"] == "0.1.0-rc3"

    assert search_evt["event"] == "direct_search_completed"
    assert search_evt["request_id"] == "req-f46-search"
    assert search_evt["cache_hit_type"] == "l1"
    assert search_evt["returned_offers_count"] == 3
    assert search_evt["scoring_version"] == "1"
    assert search_evt["catalog_version"] == "v2026.12"
    assert search_evt["breaker_open"] is False
    assert search_evt["app_env"] == "staging"
    assert search_evt["release"] == "0.1.0-rc3"
