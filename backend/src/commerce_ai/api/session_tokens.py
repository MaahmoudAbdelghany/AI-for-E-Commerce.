"""HMAC-SHA256 anonymous session token minting and constant-time verification."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
from typing import Final

from pydantic import SecretStr

from commerce_ai.config.settings import AppSettings

_TOKEN_VERSION: Final[str] = "v1"
_SID_HEX_RE = re.compile(r"^[0-9a-f]{32}$")
_SIG_B64_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")
_MAX_TOKEN_LEN: Final[int] = 128


class SessionTokenSigner:
    """Sign and verify opaque 128-bit anonymous session tokens (v1.<32-hex-sid>.<b64url-hmac>)."""

    def __init__(self, secret: SecretStr | str | bytes | None = None) -> None:
        if secret is None:
            self._key = secrets.token_bytes(32)
            self._ephemeral = True
        else:
            if isinstance(secret, SecretStr):
                raw_bytes = secret.get_secret_value().encode("utf-8")
            elif isinstance(secret, str):
                raw_bytes = secret.encode("utf-8")
            else:
                raw_bytes = bytes(secret)
            if not raw_bytes:
                raise ValueError("session_signing_secret must not be empty")
            self._key = raw_bytes
            self._ephemeral = False

    @property
    def is_ephemeral(self) -> bool:
        """Return True when backed by a process-local CSPRNG key (development default)."""
        return self._ephemeral

    @classmethod
    def from_settings(cls, settings: AppSettings) -> SessionTokenSigner:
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
        return cls(settings.session_signing_secret)

    def _compute_signature(self, session_id: str) -> str:
        payload = f"{_TOKEN_VERSION}.{session_id}".encode("ascii")
        digest = hmac.new(self._key, payload, hashlib.sha256).digest()
        return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")

    def sign(self, session_id: str) -> str:
        """Sign an existing 32-char lowercase hex 128-bit session ID."""
        if _SID_HEX_RE.fullmatch(session_id) is None:
            raise ValueError("session_id must be a 32-character lowercase hex string")
        sig = self._compute_signature(session_id)
        return f"{_TOKEN_VERSION}.{session_id}.{sig}"

    def mint(self) -> tuple[str, str]:
        """Mint a fresh 128-bit CSPRNG session ID and return (session_id, signed_token)."""
        session_id = secrets.token_hex(16)
        return session_id, self.sign(session_id)

    def verify(self, token: str | None) -> str | None:
        """Verify token signature in constant time and return the 32-hex session_id or None."""
        if not isinstance(token, str) or not token or len(token) > _MAX_TOKEN_LEN:
            return None
        if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in token):
            return None

        parts = token.split(".")
        if len(parts) != 3:
            return None
        version, session_id, signature = parts
        if version != _TOKEN_VERSION:
            return None
        if _SID_HEX_RE.fullmatch(session_id) is None:
            return None
        if _SIG_B64_RE.fullmatch(signature) is None:
            return None

        expected_sig = self._compute_signature(session_id)
        if not hmac.compare_digest(signature, expected_sig):
            return None
        return session_id

    def __repr__(self) -> str:
        return f"SessionTokenSigner(ephemeral={self._ephemeral})"

    def __str__(self) -> str:
        return repr(self)
