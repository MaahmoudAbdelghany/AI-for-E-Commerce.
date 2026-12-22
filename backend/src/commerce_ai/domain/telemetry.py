"""Pure stdlib telemetry pseudonymization and incidental PII masking (INV-02, INV-09)."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from typing import Any, Final, Protocol, runtime_checkable

_DERIVED_KEY_INFO: Final[bytes] = b"commerce-ai:telemetry-key:v1"
_SESSION_HASH_PREFIX: Final[str] = "tel-sid:v1:"
_QUOTA_SESSION_HASH_PREFIX: Final[str] = "tel-quota-sid:v1:"
_CLIENT_IP_HASH_PREFIX: Final[str] = "tel-ip"
_HMAC_TAG_PREFIX: Final[str] = "hmac:"
_HEX32_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{32}\Z")
_HEX_GROUP_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-fA-F]{1,4}\Z")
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


def _resolve_key_bytes(secret: SecretInput | bytes = None) -> bytes:
    """Resolve explicit bytes/SecretStr/str secret or fall back to process ephemeral key."""
    if isinstance(secret, (bytes, bytearray)):
        raw = bytes(secret)
        if not raw:
            raise ValueError("HMAC secret must not be empty")
        return raw
    return derive_telemetry_hmac_key(secret, None)


def _parse_ipv4_octets(text: str) -> tuple[int, int, int, int] | None:
    parts = text.split(".")
    if len(parts) != 4:
        return None
    octets: list[int] = []
    for part in parts:
        if not part or not part.isascii() or not part.isdigit():
            return None
        if len(part) > 1 and part.startswith("0"):
            return None
        val = int(part)
        if val < 0 or val > 255:
            return None
        octets.append(val)
    return (octets[0], octets[1], octets[2], octets[3])


def _parse_ipv6_hextets(text: str) -> list[int] | None:
    if ":" not in text or ":::" in text:
        return None
    zone_idx = text.find("%")
    candidate = text[:zone_idx] if zone_idx != -1 else text
    if not candidate:
        return None

    trailing_v4: list[int] = []
    if "." in candidate:
        last_colon = candidate.rfind(":")
        if last_colon == -1:
            return None
        octets = _parse_ipv4_octets(candidate[last_colon + 1 :])
        if octets is None:
            return None
        trailing_v4 = [(octets[0] << 8) | octets[1], (octets[2] << 8) | octets[3]]
        prefix_part = candidate[:last_colon]
        candidate = f"{prefix_part}:" if prefix_part.endswith(":") else prefix_part

    target_groups = 8 - len(trailing_v4)
    if "::" in candidate:
        halves = candidate.split("::")
        if len(halves) != 2:
            return None
        left_raw = halves[0].split(":") if halves[0] else []
        right_raw = halves[1].split(":") if halves[1] else []
        if len(left_raw) + len(right_raw) >= target_groups:
            return None
        left_vals: list[int] = []
        right_vals: list[int] = []
        for grp in left_raw:
            if _HEX_GROUP_RE.fullmatch(grp) is None:
                return None
            left_vals.append(int(grp, 16))
        for grp in right_raw:
            if _HEX_GROUP_RE.fullmatch(grp) is None:
                return None
            right_vals.append(int(grp, 16))
        zeros = [0] * (target_groups - len(left_vals) - len(right_vals))
        return left_vals + zeros + right_vals + trailing_v4

    raw_groups = candidate.split(":")
    if len(raw_groups) != target_groups:
        return None
    vals: list[int] = []
    for grp in raw_groups:
        if _HEX_GROUP_RE.fullmatch(grp) is None:
            return None
        vals.append(int(grp, 16))
    return vals + trailing_v4


def _format_ipv6_hextets(groups: list[int]) -> str:
    best_start = -1
    best_len = 0
    cur_start = -1
    cur_len = 0
    for idx, val in enumerate(groups):
        if val == 0:
            if cur_start == -1:
                cur_start = idx
                cur_len = 1
            else:
                cur_len += 1
            if cur_len > best_len:
                best_start = cur_start
                best_len = cur_len
        else:
            cur_start = -1
            cur_len = 0
    if best_len < 2:
        return ":".join(f"{val:x}" for val in groups)
    left = ":".join(f"{val:x}" for val in groups[:best_start])
    right = ":".join(f"{val:x}" for val in groups[best_start + best_len :])
    return f"{left}::{right}"


def normalize_client_ip_bucket(ip: str) -> str:
    """Canonicalize client IP strings, bucketing IPv6 addresses to their /64 network prefix.

    - IPv4 addresses normalize to canonical dotted-quad form (e.g. ``203.0.113.42``).
    - IPv4-mapped IPv6 addresses (e.g. ``::ffff:203.0.113.42``) normalize to their IPv4 address.
    - Native IPv6 addresses normalize to their ``/64`` network prefix (e.g. ``2001:db8:1:2::/64``)
      to prevent trivial ``/128`` quota and rate-limit evasion (F-85, #8 N-2).
    - Empty or whitespace-only inputs normalize to ``"unknown"``.
    """
    cleaned = ip.strip()
    if not cleaned:
        return "unknown"
    v4 = _parse_ipv4_octets(cleaned)
    if v4 is not None:
        return f"{v4[0]}.{v4[1]}.{v4[2]}.{v4[3]}"
    v6 = _parse_ipv6_hextets(cleaned)
    if v6 is not None:
        if v6[:5] == [0, 0, 0, 0, 0] and v6[5] == 0xFFFF:
            return f"{v6[6] >> 8}.{v6[6] & 0xFF}.{v6[7] >> 8}.{v6[7] & 0xFF}"
        prefix_64 = [*v6[:4], 0, 0, 0, 0]
        return f"{_format_ipv6_hextets(prefix_64)}/64"
    return cleaned.lower()


def hash_client_ip(
    ip: str,
    secret: SecretInput | bytes = None,
    *,
    namespace: str = "rl",
    day_key: str | None = None,
) -> str:
    """Return a 32-hex domain-separated keyed HMAC digest for a normalized client IP bucket.

    Always normalizes IPv6 addresses to ``/64`` first and NEVER uses unsalted SHA-256 (F-85).
    """
    bucket = normalize_client_ip_bucket(ip)
    key = _resolve_key_bytes(secret)
    ns = namespace.strip().lower() or "rl"
    if day_key is not None and day_key.strip():
        payload = f"{_CLIENT_IP_HASH_PREFIX}:{ns}:v1:{day_key.strip()}:{bucket}".encode()
    else:
        payload = f"{_CLIENT_IP_HASH_PREFIX}:{ns}:v1:{bucket}".encode()
    return hmac.new(key, payload, hashlib.sha256).hexdigest()[:_SESSION_HASH_HEX_LEN]


def hash_client_ip_for_settings(
    ip: str,
    settings: object | None = None,
    *,
    namespace: str = "rl",
    day_key: str | None = None,
) -> str:
    """Hash client IP using the telemetry HMAC key derived from ``settings``."""
    key = derive_telemetry_hmac_key_from_settings(settings)
    return hash_client_ip(ip, key, namespace=namespace, day_key=day_key)


def hash_quota_session_id(
    session_id: str,
    secret: SecretInput | bytes = None,
) -> str:
    """Return a 32-hex domain-separated keyed HMAC digest for daily session quota keys."""
    cleaned = session_id.strip()
    if not cleaned:
        raise ValueError("session_id must not be empty")
    key = _resolve_key_bytes(secret)
    payload = f"{_QUOTA_SESSION_HASH_PREFIX}{cleaned}".encode()
    return hmac.new(key, payload, hashlib.sha256).hexdigest()[:_SESSION_HASH_HEX_LEN]


def hash_quota_session_id_for_settings(
    session_id: str,
    settings: object | None = None,
) -> str:
    """Hash quota session_id using the telemetry HMAC key derived from ``settings``."""
    key = derive_telemetry_hmac_key_from_settings(settings)
    return hash_quota_session_id(session_id, key)


def tag_hmac_digest(digest: str) -> str:
    """Wrap a validated 32-hex HMAC digest so adapters avoid double-hashing pre-hashed keys."""
    if _HEX32_RE.fullmatch(digest) is None:
        raise ValueError("digest must be a 32-character lowercase hex string")
    return f"{_HMAC_TAG_PREFIX}{digest}"


def unwrap_hmac_tag(identifier: str) -> str | None:
    """Return inner 32-hex digest when identifier carries the internal ``hmac:`` tag."""
    if identifier.startswith(_HMAC_TAG_PREFIX):
        candidate = identifier[len(_HMAC_TAG_PREFIX) :]
        if _HEX32_RE.fullmatch(candidate) is not None:
            return candidate
    return None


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
