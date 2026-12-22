"""Pure stdlib telemetry pseudonymization and incidental PII masking (INV-02, INV-09)."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from typing import Any, Final, Protocol, runtime_checkable

_DERIVED_KEY_INFO: Final[bytes] = b"commerce-ai:telemetry-key:v1"
_SESSION_HASH_PREFIX: Final[str] = "tel-sid:v1:"
_SESSION_HASH_HEX_LEN: Final[int] = 32
_EPHEMERAL_FALLBACK_KEY: Final[bytes] = secrets.token_bytes(32)

REDACTED_EMAIL_TOKEN: Final[str] = "[REDACTED_EMAIL]"
REDACTED_PHONE_TOKEN: Final[str] = "[REDACTED_PHONE]"

_DIGIT_TRANS: Final[dict[int, int]] = str.maketrans(
    "٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹",
    "01234567890123456789",
)
_ARABIC_OR_ASCII_DIGIT: Final[str] = r"[0-9\u0660-\u0669\u06F0-\u06F9]"
_PHONE_GROUP: Final[str] = (
    rf"(?:\(\s*{_ARABIC_OR_ASCII_DIGIT}{{1,4}}\s*\)\s*{_ARABIC_OR_ASCII_DIGIT}*"
    rf"|{_ARABIC_OR_ASCII_DIGIT}+)"
)

_EMAIL_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)(?<![A-Za-z0-9._%+-])(?:mailto:)?"
    r"[A-Za-z0-9._%+-]+@(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}"
    r"(?![A-Za-z0-9._%+-])"
)
_PHONE_CANDIDATE_RE: Final[re.Pattern[str]] = re.compile(
    rf"(?<![A-Za-z0-9\u0660-\u0669\u06F0-\u06F9._])"
    rf"(?:\+\s*)?{_PHONE_GROUP}(?:[\s.-]+{_PHONE_GROUP})*"
    rf"(?![A-Za-z0-9\u0660-\u0669\u06F0-\u06F9])"
)
_TRAILING_UNIT_OR_CURRENCY_RE: Final[re.Pattern[str]] = re.compile(
    r"^\s*(?:egp|sar|aed|usd|gb|tb|mb|kb|mah|hz|ghz|mhz|mm|cm|kg|w|mp|"
    r"جنيه(?:ات|ا)?|ريال(?:ات|ا)?|درهم(?:ا)?|دراهم)(?![A-Za-z0-9\u0621-\u064A])",
    re.IGNORECASE,
)
_SPACE_ONLY_STANDARD_SHAPES: Final[frozenset[tuple[int, ...]]] = frozenset(
    {
        (3, 3, 3),
        (3, 3, 4),
        (1, 3, 3, 4),
        (3, 4, 4),
    }
)


@runtime_checkable
class _SecretValue(Protocol):
    def get_secret_value(self) -> str: ...


SecretInput = str | _SecretValue | None


def _extract_secret_str(value: SecretInput) -> str | None:
    if value is None:
        return None
    raw = value.get_secret_value() if isinstance(value, _SecretValue) else value
    if not isinstance(raw, str):
        return None
    stripped = raw.strip()
    return stripped if stripped else None


def derive_telemetry_hmac_key(
    telemetry_hmac_key: SecretInput = None,
    session_signing_secret: SecretInput = None,
) -> bytes:
    """Derive the keyed HMAC secret for telemetry pseudonymization.

    Priority:
    1. Explicit ``telemetry_hmac_key`` (UTF-8 bytes) when non-empty.
    2. Domain-separated key ``HMAC-SHA256(session_signing_secret, "commerce-ai:telemetry-key:v1")``
       so telemetry hashes NEVER collide with bearer token signatures in ``session_tokens.py``.
    3. Process-local ephemeral 32-byte CSPRNG fallback (never unsalted SHA-256).
    """
    explicit = _extract_secret_str(telemetry_hmac_key)
    if explicit is not None:
        return explicit.encode("utf-8")

    signing = _extract_secret_str(session_signing_secret)
    if signing is not None:
        return hmac.new(signing.encode("utf-8"), _DERIVED_KEY_INFO, hashlib.sha256).digest()

    return _EPHEMERAL_FALLBACK_KEY


def derive_telemetry_hmac_key_from_settings(settings: object | None) -> bytes:
    """Resolve telemetry HMAC key cleanly from an optional settings-like object."""
    if settings is None:
        return _EPHEMERAL_FALLBACK_KEY
    raw_tel_key: SecretInput = getattr(settings, "telemetry_hmac_key", None)
    raw_signing: SecretInput = getattr(settings, "session_signing_secret", None)
    return derive_telemetry_hmac_key(raw_tel_key, raw_signing)


def pseudonymize_session_id(session_id: str, *, key: bytes) -> str:
    """Return a 32-hex domain-separated keyed HMAC pseudonym for ``session_id``."""
    cleaned = session_id.strip()
    if not cleaned:
        raise ValueError("session_id must not be empty")
    if not key:
        raise ValueError("telemetry HMAC key must not be empty")
    payload = f"{_SESSION_HASH_PREFIX}{cleaned}".encode()
    return hmac.new(key, payload, hashlib.sha256).hexdigest()[:_SESSION_HASH_HEX_LEN]


def pseudonymize_session_id_with_secrets(
    session_id: str,
    *,
    telemetry_hmac_key: SecretInput = None,
    session_signing_secret: SecretInput = None,
) -> str:
    """Pseudonymize ``session_id`` directly from optional secret inputs."""
    key = derive_telemetry_hmac_key(telemetry_hmac_key, session_signing_secret)
    return pseudonymize_session_id(session_id, key=key)


def pseudonymize_session_id_for_settings(
    session_id: str,
    settings: object | None = None,
) -> str:
    """Pseudonymize ``session_id`` using ``settings`` (or ephemeral process key when absent)."""
    key = derive_telemetry_hmac_key_from_settings(settings)
    return pseudonymize_session_id(session_id, key=key)


def _inside_http_url(text: str, start: int) -> bool:
    token_start = start
    while token_start > 0 and not text[token_start - 1].isspace():
        token_start -= 1
    token_prefix = text[token_start:start].lower()
    return "http://" in token_prefix or "https://" in token_prefix


def _is_phone_candidate(raw_match: str, full_text: str, start: int, end: int) -> bool:
    if _inside_http_url(full_text, start):
        return False

    normalized = raw_match.translate(_DIGIT_TRANS)
    digits = "".join(ch for ch in normalized if ch.isdigit())
    digit_count = len(digits)
    starts_with_plus = normalized.lstrip().startswith("+")
    starts_with_00 = digits.startswith("00")
    max_digits = 17 if starts_with_00 else 15
    if digit_count < 9 or digit_count > max_digits:
        return False

    has_explicit_prefix = starts_with_plus or starts_with_00
    is_regional_local = digits.startswith(("010", "011", "012", "015", "05"))
    trailing_text = full_text[end:]
    if (
        not has_explicit_prefix
        and not is_regional_local
        and _TRAILING_UNIT_OR_CURRENCY_RE.match(trailing_text) is not None
    ):
        return False

    groups = re.findall(r"\d+", normalized)
    if len(groups) == 1:
        # Contiguous 9-15 digit sequence (e.g. 01012345678, 0501234567, +201012345678, 123456789).
        return True

    has_phone_punct = any(ch in normalized for ch in ("-", "(", ")", "."))
    if has_explicit_prefix or has_phone_punct or digits.startswith("0"):
        return True

    # Space-only multi-group sequence without '+', '00', leading '0', or phone punctuation:
    # accept regional country codes (20/966/971), UAE/SA 9-digit mobile (5X ...), or standard
    # phone chunking (e.g. 415 555 2671) while rejecting specs like "16 256 5000".
    if digits.startswith("20") and 11 <= digit_count <= 12:
        return True
    if digits.startswith("966") and digit_count == 12:
        return True
    if digits.startswith("971") and 11 <= digit_count <= 12:
        return True
    if digits.startswith("5") and digit_count == 9:
        return True

    shape = tuple(len(g) for g in groups)
    return shape in _SPACE_ONLY_STANDARD_SHAPES


def mask_telemetry_pii(text: str) -> str:
    """Mask incidental email addresses and regional/international phone numbers for telemetry."""
    if not text:
        return text

    masked = _EMAIL_RE.sub(REDACTED_EMAIL_TOKEN, text)

    def _replace_phone(match: re.Match[str]) -> str:
        raw = match.group(0)
        if _is_phone_candidate(raw, masked, match.start(), match.end()):
            return REDACTED_PHONE_TOKEN
        return raw

    return _PHONE_CANDIDATE_RE.sub(_replace_phone, masked)


def mask_telemetry_pii_in_obj(value: Any) -> Any:
    """Recursively mask incidental email/phone PII across string leaves in JSON-like payloads."""
    if isinstance(value, str):
        return mask_telemetry_pii(value)
    if isinstance(value, dict):
        return {k: mask_telemetry_pii_in_obj(v) for k, v in value.items()}
    if isinstance(value, list):
        return [mask_telemetry_pii_in_obj(item) for item in value]
    if isinstance(value, tuple):
        return tuple(mask_telemetry_pii_in_obj(item) for item in value)
    return value
