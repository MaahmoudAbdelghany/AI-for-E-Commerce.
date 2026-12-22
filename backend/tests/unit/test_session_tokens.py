"""Unit tests for Group 1: AppSettings Phase 5 fields, secret scrubbing, and HMAC tokens."""

from __future__ import annotations

import io
import json
import re
from decimal import Decimal

import pytest
from pydantic import SecretStr, ValidationError

from commerce_ai.adapters.observability.logging import configure_logging
from commerce_ai.api.session_tokens import SessionTokenSigner
from commerce_ai.config.settings import AppSettings, scrub_sensitive_text
from commerce_ai.domain.models import QuotaCheckResult, SpendCheckResult
from commerce_ai.domain.ports import DailyQuotaStore, SpendLedger


def test_session_token_signer_mint_verify_and_rejections() -> None:
    """T1.1 — Mint 128-bit v1.<32-hex>.<sig> tokens, verify deterministically, reject tampering."""
    secret = SecretStr("test-signing-key-with-at-least-32-bytes!!")
    signer = SessionTokenSigner(secret)
    assert signer.is_ephemeral is False
    assert "test-signing-key" not in repr(signer)
    assert "test-signing-key" not in str(signer)

    sid, token = signer.mint()
    assert re.fullmatch(r"[0-9a-f]{32}", sid) is not None
    assert re.fullmatch(r"v1\.[0-9a-f]{32}\.[A-Za-z0-9_-]{43}", token) is not None
    assert signer.verify(token) == sid

    # Deterministic signing of same session_id under identical key
    assert signer.sign(sid) == token

    # Distinct mints produce distinct 128-bit IDs
    sid2, token2 = signer.mint()
    assert sid2 != sid
    assert token2 != token
    assert signer.verify(token2) == sid2

    # Wrong key rejects token
    other_signer = SessionTokenSigner(SecretStr("another-signing-key-at-least-32-bytes!!"))
    assert other_signer.verify(token) is None

    # Tampered signature, tampered sid, wrong version, unsigned UUID, malformed, empty
    parts = token.split(".")
    flipped_char = "A" if parts[2][0] != "A" else "B"
    tampered_sig = f"{parts[0]}.{parts[1]}.{flipped_char}{parts[2][1:]}"
    flipped_sid_char = "0" if parts[1][0] != "0" else "1"
    tampered_sid = f"{parts[0]}.{flipped_sid_char}{parts[1][1:]}.{parts[2]}"
    wrong_version = f"v2.{parts[1]}.{parts[2]}"

    for bad_token in (
        None,
        "",
        "   ",
        sid,
        "123e4567-e89b-12d3-a456-426614174000",
        f"v1.{sid}",
        f"{token}.extra",
        tampered_sig,
        tampered_sid,
        wrong_version,
        f"v1.{sid.upper()}.{parts[2]}",
        f"v1.{sid}.{parts[2]}=",
        f" {token}",
        f"{token}\n",
    ):
        assert signer.verify(bad_token) is None

    # Invalid sid passed to sign() fails loudly
    with pytest.raises(ValueError):
        signer.sign("not-32-hex")

    # Ephemeral non-prod signer generates distinct process-local keys
    ephemeral_a = SessionTokenSigner(None)
    ephemeral_b = SessionTokenSigner(None)
    assert ephemeral_a.is_ephemeral is True
    _, tok_a = ephemeral_a.mint()
    assert ephemeral_a.verify(tok_a) is not None
    assert ephemeral_b.verify(tok_a) is None


def test_app_settings_session_secret_redaction_and_production_rules(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T1.2 — AppSettings validates, scrubs, allows dev ephemeral, and fails fast in prod."""
    for env_key in (
        "APP_ENV",
        "SESSION_SIGNING_SECRET",
        "DAILY_SESSION_QUOTA",
        "DAILY_IP_QUOTA",
        "QUOTA_KEY_PREFIX",
        "QUOTA_REDIS_COOLDOWN_SECONDS",
        "DAILY_SPEND_CAP_USD",
        "SPEND_CAP_ENABLED",
        "SPEND_LEDGER_KEY_PREFIX",
        "SERPER_COST_PER_CALL_USD",
    ):
        monkeypatch.delenv(env_key, raising=False)

    dev_defaults = AppSettings(_env_file=None)
    assert dev_defaults.app_env == "development"
    assert dev_defaults.session_signing_secret is None
    assert dev_defaults.daily_session_quota == 150
    assert dev_defaults.daily_ip_quota == 500
    assert dev_defaults.quota_key_prefix == "commerce_ai:quota"
    assert dev_defaults.quota_redis_cooldown_seconds == 30.0
    assert dev_defaults.daily_spend_cap_usd == Decimal("5.00")
    assert dev_defaults.spend_cap_enabled is True
    assert dev_defaults.spend_ledger_key_prefix == "commerce_ai:spend"
    assert dev_defaults.serper_cost_per_call_usd == Decimal("0.0010")

    dev_signer = SessionTokenSigner.from_settings(dev_defaults)
    assert dev_signer.is_ephemeral is True

    # Staging & production require non-empty >= 32-byte session_signing_secret
    for strict_env in ("staging", "production"):
        with pytest.raises(ValidationError, match="session_signing_secret"):
            AppSettings(_env_file=None, app_env=strict_env)

        with pytest.raises(ValidationError, match="session_signing_secret"):
            AppSettings(
                _env_file=None,
                app_env=strict_env,
                session_signing_secret=SecretStr("   "),
            )

        with pytest.raises(ValidationError, match="32 bytes"):
            AppSettings(
                _env_file=None,
                app_env=strict_env,
                session_signing_secret=SecretStr("too-short-31-bytes-secret-value"),
            )

        # Defense-in-depth: SessionTokenSigner.from_settings also rejects bypassing validators
        missing_construct = AppSettings.model_construct(
            app_env=strict_env,
            session_signing_secret=None,
        )
        with pytest.raises(ValueError, match="session_signing_secret"):
            SessionTokenSigner.from_settings(missing_construct)

        short_construct = AppSettings.model_construct(
            app_env=strict_env,
            session_signing_secret=SecretStr("short-31-byte-secret-value-1234"),
        )
        with pytest.raises(ValueError, match="32 bytes"):
            SessionTokenSigner.from_settings(short_construct)

    staging_settings = AppSettings(
        _env_file=None,
        app_env="staging",
        session_signing_secret=SecretStr("staging-hmac-signing-secret-32b!!"),
    )
    staging_signer = SessionTokenSigner.from_settings(staging_settings)
    assert staging_signer.is_ephemeral is False

    raw_prod_secret = "prod-hmac-signing-secret-0123456789abcdef"
    prod_settings = AppSettings(
        _env_file=None,
        app_env="production",
        catalog_mode="serper",
        llm_mode="live",
        observability_mode="noop",
        serper_api_key=SecretStr("prod-serper-api-key-0123456789"),
        groq_api_key=SecretStr("gsk_prod_groq_api_key_0123456789"),
        session_signing_secret=SecretStr(raw_prod_secret),
        database_url="postgresql+asyncpg://commerce:pass@db.internal:5432/commerce_ai",
        redis_url="redis://:pass@redis.internal:6379/0",
        cors_allowed_origins=["https://shop.example.com"],
        daily_spend_cap_usd=Decimal("40.00"),
    )
    prod_signer = SessionTokenSigner.from_settings(prod_settings)
    assert prod_signer.is_ephemeral is False
    _, sample_token = prod_signer.mint()

    # Secret and raw tokens never leak in repr, dump, safe_summary, scrub_sensitive_text, or logs
    assert raw_prod_secret not in repr(prod_settings)
    assert raw_prod_secret not in str(prod_settings)
    assert raw_prod_secret not in prod_settings.model_dump_json()

    summary = prod_settings.safe_summary()
    assert summary["session_signing_secret"] == "***"
    assert summary["daily_session_quota"] == 150
    assert summary["daily_ip_quota"] == 500
    assert summary["daily_spend_cap_usd"] == "40.00"
    assert summary["serper_cost_per_call_usd"] == "0.0010"
    assert raw_prod_secret not in json.dumps(summary)

    scrubbed = scrub_sensitive_text(
        f"session_signing_secret={raw_prod_secret} x-session-token={sample_token} {sample_token}",
        settings=prod_settings,
    )
    assert raw_prod_secret not in scrubbed
    assert sample_token not in scrubbed

    log_stream = io.StringIO()
    configure_logging(prod_settings, stream=log_stream)
    try:
        import structlog

        structlog.get_logger("test.session_tokens").warning(
            "auth_check_failed",
            session_signing_secret=raw_prod_secret,
            x_session_token=sample_token,
            detail=f"bad token {sample_token} key {raw_prod_secret}",
        )
        logged = log_stream.getvalue()
        assert raw_prod_secret not in logged
        assert sample_token not in logged
    finally:
        import logging

        logging.getLogger().handlers = [
            h
            for h in logging.getLogger().handlers
            if getattr(h, "_commerce_ai_managed", False) is not True
        ]


def test_domain_ports_and_models_for_quota_and_spend() -> None:
    """Verify DailyQuotaStore and SpendLedger protocols and models are properly defined."""
    quota_res = QuotaCheckResult(
        allowed=True,
        current_count=1,
        limit=150,
        retry_after_seconds=3600,
    )
    assert quota_res.allowed is True

    spend_res = SpendCheckResult(
        spend_cap_active=True,
        cap_exceeded=True,
        reason="spend_cap_exceeded",
        current_spend_usd=Decimal("5.00"),
        cap_usd=Decimal("5.00"),
    )
    assert spend_res.spend_cap_active is True
    assert hasattr(DailyQuotaStore, "check_and_increment")
    assert hasattr(SpendLedger, "check_spend_cap")
    assert hasattr(SpendLedger, "record_spend")


def test_f24_session_token_dual_key_rotation_and_optional_expiry() -> None:
    """F-24 — Zero-downtime dual-key verification and optional exp timestamp enforcement."""
    now = [1_700_000_000.0]

    def _clock() -> float:
        return now[0]

    old_secret = SecretStr("old-session-signing-secret-32-bytes-0001")
    new_secret = SecretStr("new-session-signing-secret-32-bytes-0002")

    old_signer = SessionTokenSigner(old_secret, clock=_clock)
    sid_legacy, tok_legacy_old = old_signer.mint()
    sid_exp, tok_exp_old = old_signer.mint(ttl_seconds=300)
    assert re.fullmatch(r"v1\.[0-9a-f]{32}\.[1-9][0-9]*\.[A-Za-z0-9_-]{43}", tok_exp_old)

    # Active rotation window: new_secret active + old_secret previous
    rotating_settings = AppSettings(
        _env_file=None,
        app_env="staging",
        session_signing_secret=new_secret,
        session_signing_previous_secret=old_secret,
    )
    rotating_signer = SessionTokenSigner.from_settings(rotating_settings, clock=_clock)
    assert rotating_signer.has_previous_key is True
    assert old_secret.get_secret_value() not in repr(rotating_signer)
    assert new_secret.get_secret_value() not in repr(rotating_signer)

    # Both legacy 3-part and expiring 4-part tokens from old key verify cleanly.
    assert rotating_signer.verify(tok_legacy_old) == sid_legacy
    assert rotating_signer.verify(tok_exp_old) == sid_exp

    # Newly minted tokens are signed strictly with new_secret (rejected by old_signer).
    sid_new, tok_new = rotating_signer.mint(ttl_seconds=600)
    assert rotating_signer.verify(tok_new) == sid_new
    assert old_signer.verify(tok_new) is None

    # Tampered expiry timestamp fails HMAC verification.
    parts = tok_exp_old.split(".")
    tampered_exp = f"{parts[0]}.{parts[1]}.{int(parts[2]) + 9999}.{parts[3]}"
    assert rotating_signer.verify(tampered_exp) is None
    assert rotating_signer.verify(f"{parts[0]}.{parts[1]}.0.{parts[3]}") is None
    assert rotating_signer.verify(f"{parts[0]}.{parts[1]}.abc.{parts[3]}") is None

    # Advancing clock past exp rejects expired token while non-expired token still passes.
    now[0] += 301.0
    assert rotating_signer.verify(tok_exp_old) is None
    assert rotating_signer.verify(tok_new) == sid_new
    assert rotating_signer.verify(tok_legacy_old) == sid_legacy

    # Once previous_secret is dropped, old tokens are rejected.
    post_rotation = SessionTokenSigner(new_secret, clock=_clock)
    assert post_rotation.has_previous_key is False
    assert post_rotation.verify(tok_legacy_old) is None
    assert post_rotation.verify(tok_new) == sid_new

    # Defense-in-depth: short previous_secret rejected in staging/production.
    short_prev_settings = AppSettings.model_construct(
        app_env="production",
        session_signing_secret=new_secret,
        session_signing_previous_secret=SecretStr("short-previous-secret-31-bytes!"),
    )
    with pytest.raises(ValueError, match="session_signing_previous_secret"):
        SessionTokenSigner.from_settings(short_prev_settings)
