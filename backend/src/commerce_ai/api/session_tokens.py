"""HMAC-SHA256 anonymous session token minting and constant-time verification."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import time
from collections.abc import Callable
from typing import Final

from pydantic import SecretStr

from commerce_ai.config.settings import AppSettings

_TOKEN_VERSION: Final[str] = "v1"
_SID_HEX_RE = re.compile(r"^[0-9a-f]{32}\Z")
_EXP_DIGITS_RE = re.compile(r"^[1-9][0-9]{0,15}\Z")
_SIG_B64_RE = re.compile(r"^[A-Za-z0-9_-]{43}\Z")
_MAX_TOKEN_LEN: Final[int] = 128


def _extract_key_bytes(secret: SecretStr | str | bytes, *, field_name: str) -> bytes:
    if isinstance(secret, SecretStr):
        raw_bytes = secret.get_secret_value().encode("utf-8")
    elif isinstance(secret, str):
        raw_bytes = secret.encode("utf-8")
    else:
        raw_bytes = bytes(secret)
    if not raw_bytes:
        raise ValueError(f"{field_name} must not be empty")
    return raw_bytes


class SessionTokenSigner:
    """Sign and verify opaque 128-bit anonymous session tokens with rotation & optional exp."""

    def __init__(
        self,
        secret: SecretStr | str | bytes | None = None,
        *,
        previous_secret: SecretStr | str | bytes | None = None,
        default_ttl_seconds: int | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if default_ttl_seconds is not None and default_ttl_seconds <= 0:
            raise ValueError("default_ttl_seconds must be positive")
        if secret is None:
            self._key = secrets.token_bytes(32)
            self._ephemeral = True
        else:
            self._key = _extract_key_bytes(secret, field_name="session_signing_secret")
            self._ephemeral = False
        self._previous_key: bytes | None = (
            _extract_key_bytes(previous_secret, field_name="session_signing_previous_secret")
            if previous_secret is not None
            else None
        )
        self._default_ttl_seconds = default_ttl_seconds
        self._clock = clock

    @property
    def is_ephemeral(self) -> bool:
        """Return True when backed by a process-local CSPRNG key (development default)."""
        return self._ephemeral

    @property
    def has_previous_key(self) -> bool:
        """Return True when a secondary rotation key is configured for verify()."""
        return self._previous_key is not None

    @classmethod
    def from_settings(
        cls,
        settings: AppSettings,
        *,
        default_ttl_seconds: int | None = None,
        clock: Callable[[], float] = time.time,
    ) -> SessionTokenSigner:
        """Construct a signer from AppSettings, enforcing staging/production key length rules."""
        if settings.app_env in {"staging", "production"}:
            if settings.session_signing_secret is None:
                raise ValueError(
                    "session_signing_secret must be configured when "
                    f"app_env is '{settings.app_env}'"
                )
            if len(settings.session_signing_secret.get_secret_value().encode("utf-8")) < 32:
                raise ValueError(
                    f"session_signing_secret must be at least 32 bytes in {settings.app_env}"
                )
            if (
                settings.session_signing_previous_secret is not None
                and len(settings.session_signing_previous_secret.get_secret_value().encode("utf-8"))
                < 32
            ):
                raise ValueError(
                    "session_signing_previous_secret must be at least 32 bytes in "
                    f"{settings.app_env}"
                )
        return cls(
            settings.session_signing_secret,
            previous_secret=settings.session_signing_previous_secret,
            default_ttl_seconds=default_ttl_seconds,
            clock=clock,
        )

    @staticmethod
    def _compute_signature_for_key(key: bytes, payload: str) -> str:
        digest = hmac.new(key, payload.encode("ascii"), hashlib.sha256).digest()
        return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")

    def _compute_signature(self, session_id: str, *, expires_at: int | None = None) -> str:
        payload = (
            f"{_TOKEN_VERSION}.{session_id}.{expires_at}"
            if expires_at is not None
            else f"{_TOKEN_VERSION}.{session_id}"
        )
        return self._compute_signature_for_key(self._key, payload)

    def sign(self, session_id: str, *, expires_at: int | None = None) -> str:
        """Sign an existing 32-char lowercase hex 128-bit session ID (with optional exp epoch)."""
        if _SID_HEX_RE.fullmatch(session_id) is None:
            raise ValueError("session_id must be a 32-character lowercase hex string")
        if expires_at is not None:
            if isinstance(expires_at, bool) or not isinstance(expires_at, int) or expires_at <= 0:
                raise ValueError("expires_at must be a positive Unix timestamp integer")
            sig = self._compute_signature(session_id, expires_at=expires_at)
            return f"{_TOKEN_VERSION}.{session_id}.{expires_at}.{sig}"
        sig = self._compute_signature(session_id)
        return f"{_TOKEN_VERSION}.{session_id}.{sig}"

    def mint(self, *, ttl_seconds: int | None = None) -> tuple[str, str]:
        """Mint a fresh 128-bit CSPRNG session ID and return (session_id, signed_token)."""
        effective_ttl = ttl_seconds if ttl_seconds is not None else self._default_ttl_seconds
        if effective_ttl is not None and effective_ttl <= 0:
            raise ValueError("ttl_seconds must be positive")
        session_id = secrets.token_hex(16)
        expires_at = int(self._clock()) + int(effective_ttl) if effective_ttl is not None else None
        return session_id, self.sign(session_id, expires_at=expires_at)

    def _verify_signature(self, payload: str, signature: str) -> bool:
        expected_active = self._compute_signature_for_key(self._key, payload)
        matched_active = hmac.compare_digest(signature, expected_active)
        if self._previous_key is None:
            return matched_active
        expected_previous = self._compute_signature_for_key(self._previous_key, payload)
        matched_previous = hmac.compare_digest(signature, expected_previous)
        return matched_active or matched_previous

    def verify(self, token: str | None, *, now: float | None = None) -> str | None:
        """Verify active/previous key signature and optional exp in constant time."""
        if not isinstance(token, str) or not token or len(token) > _MAX_TOKEN_LEN:
            return None
        if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in token):
            return None

        parts = token.split(".")
        if len(parts) == 3:
            version, session_id, signature = parts
            expires_at_str: str | None = None
        elif len(parts) == 4:
            version, session_id, expires_at_str, signature = parts
            if _EXP_DIGITS_RE.fullmatch(expires_at_str) is None:
                return None
        else:
            return None

        if version != _TOKEN_VERSION:
            return None
        if _SID_HEX_RE.fullmatch(session_id) is None:
            return None
        if _SIG_B64_RE.fullmatch(signature) is None:
            return None

        payload = (
            f"{_TOKEN_VERSION}.{session_id}.{expires_at_str}"
            if expires_at_str is not None
            else f"{_TOKEN_VERSION}.{session_id}"
        )
        if not self._verify_signature(payload, signature):
            return None

        if expires_at_str is not None:
            current_time = self._clock() if now is None else now
            if current_time > int(expires_at_str):
                return None

        return session_id

    def __repr__(self) -> str:
        return (
            f"SessionTokenSigner(ephemeral={self._ephemeral}, "
            f"has_previous_key={self.has_previous_key})"
        )

    def __str__(self) -> str:
        return repr(self)
