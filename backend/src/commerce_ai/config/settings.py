"""Typed runtime configuration loaded safely via pydantic-settings."""

import base64
import hashlib
import ipaddress
import json
import os
import re
from collections.abc import Iterator
from decimal import Decimal
from typing import Annotated, Any, Literal, Self
from urllib.parse import unquote, urlsplit, urlunsplit

from pydantic import (
    Field,
    SecretStr,
    ValidationInfo,
    field_serializer,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from commerce_ai.config.scoring import ScoringConfig

_INLINE_COMMENT_RE = re.compile(r"\s+#")
_FALLBACK_URL_SECRET_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://[^:/?#\s]*):([^\s/?#]+)@")
_FALLBACK_REDIS_USER_TOKEN_RE = re.compile(r"(rediss?://)([^:/?#\s]+)@", re.IGNORECASE)
_QUERY_SECRET_RE = re.compile(
    r"([?&](?:password|passwd|pwd|pass|sslpassword|token|secret|api[_-]?key|key|"
    r"x-amz-signature)=)([^&#\s\"'<>\\]+)",
    re.IGNORECASE,
)
_EMBEDDED_URL_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*://[^\s\"'<>\\]+")
_KV_SECRET_KEY_PATTERN = (
    r"(?:password|passwd|pwd|sslpassword|secret|token|api[_-]?key|apikey|"
    r"x[_-]api[_-]key|auth[_-]?token|access[_-]?token|refresh[_-]?token|"
    r"session[_-]?token|session_signing_secret|session_signing_previous_secret|"
    r"telemetry_hmac_key|beta_invite_codes|x[_-]session[_-]token|x[_-]beta[_-]access[_-]token|"
    r"serper_api_key|gemini_api_key|groq_api_key|openai_api_key|"
    r"openrouter_api_key|llm_custom_api_key|"
    r"langfuse_public_key|langfuse_secret_key|x[_-]amz[_-]signature)"
)
_QUOTED_KV_SECRET_KEY_PATTERN = rf"(?:{_KV_SECRET_KEY_PATTERN}|authorization)"
_ESCAPED_QUOTED_KV_SECRET_RE = re.compile(
    rf'(\\")({_QUOTED_KV_SECRET_KEY_PATTERN})(\\")(\s*[:=]\s*)(\\")'
    r'((?:\\\\|\\(?!")|[^"\\])+)(\\")',
    re.IGNORECASE,
)
_QUOTED_KV_DOUBLE_VAL_RE = re.compile(
    rf'(["\'])({_QUOTED_KV_SECRET_KEY_PATTERN})\1(\s*[:=]\s*)"((?:\\.|[^"\\])+)"',
    re.IGNORECASE,
)
_QUOTED_KV_SINGLE_VAL_RE = re.compile(
    rf"""(["'])({_QUOTED_KV_SECRET_KEY_PATTERN})\1(\s*[:=]\s*)'((?:\\.|[^'\\])+)'""",
    re.IGNORECASE,
)
_UNQUOTED_KEY_DOUBLE_VAL_RE = re.compile(
    rf'\b({_KV_SECRET_KEY_PATTERN})\b(\s*[:=]\s*)"((?:\\.|[^"\\])+)"',
    re.IGNORECASE,
)
_UNQUOTED_KEY_SINGLE_VAL_RE = re.compile(
    rf"""\b({_KV_SECRET_KEY_PATTERN})\b(\s*[:=]\s*)'((?:\\.|[^'\\])+)'""",
    re.IGNORECASE,
)
_KV_SECRET_RE = re.compile(
    rf"""\b({_KV_SECRET_KEY_PATTERN})\b(\s*[:=]\s*)([^\s,;'"\\}}\]]+)""",
    re.IGNORECASE,
)
_SESSION_TOKEN_RE = re.compile(r"\bv1\.[0-9a-fA-F]{32}\.[A-Za-z0-9_-]{16,}\b")
_BEARER_RE = re.compile(r"""\b(Bearer)\s+([^\s,;'"\\}\]]+)""", re.IGNORECASE)
_AUTH_BASIC_RE = re.compile(
    r"""\b(Authorization\s*[:=]\s*["']?Basic)\s+([A-Za-z0-9+/=_-]+)""",
    re.IGNORECASE,
)
_STANDALONE_BASIC_RE = re.compile(
    r"\b(Basic)\s+([A-Za-z0-9+/=]{4,})(?![A-Za-z0-9+/=])",
    re.IGNORECASE,
)
API_KEY_PREFIX_RE = re.compile(
    r"\b(?:AIza[0-9A-Za-z_-]{10,}|pk-lf-[0-9A-Za-z_-]{3,}|sk-lf-[0-9A-Za-z_-]{3,}"
    r"|sk-[0-9A-Za-z_-]{10,}|gsk_[0-9A-Za-z_-]{10,}|csk-[0-9A-Za-z_-]{10,})\b"
)
_CATALOG_VERSION_RE = re.compile(r"^[A-Za-z0-9._-]{1,32}$")
MIN_EXACT_SECRET_LENGTH = 8
_MIN_REDIS_USER_TOKEN_LENGTH = 16
_DISTRIBUTED_LOCK_TTL_MAX_MS = 10000
_ENV_SECRET_KEYS = (
    "SERPER_API_KEY",
    "GEMINI_API_KEY",
    "GROQ_API_KEY",
    "OPENAI_API_KEY",
    "OPENROUTER_API_KEY",
    "LLM_CUSTOM_API_KEY",
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
    "SESSION_SIGNING_SECRET",
    "SESSION_SIGNING_PREVIOUS_SECRET",
    "TELEMETRY_HMAC_KEY",
    "BETA_INVITE_CODES",
)
_ENV_URL_KEYS = ("REDIS_URL", "DATABASE_URL", "LANGFUSE_HOST", "LLM_CUSTOM_BASE_URL")


def _parse_string_list_setting(value: Any, *, field_name: str) -> Any:
    """Parse comma-separated strings, JSON arrays, or sequences while stripping '#' comments."""
    if isinstance(value, str):
        cleaned = _strip_inline_comment(value)
        if not cleaned:
            return []
        if cleaned.startswith("["):
            try:
                parsed = json.loads(cleaned)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{field_name} must be valid JSON or CSV") from exc
            if not isinstance(parsed, list) or not all(isinstance(item, str) for item in parsed):
                raise ValueError(f"{field_name} JSON must be a list of strings")
            return [item.strip() for item in parsed if item.strip()]
        return [part.strip() for part in cleaned.split(",") if part.strip()]
    if isinstance(value, (list, tuple)):
        items: list[str] = []
        for item in value:
            if not isinstance(item, str):
                raise ValueError(f"{field_name} items must be strings")
            cleaned_item = _strip_inline_comment(item)
            if cleaned_item:
                items.append(cleaned_item)
        return items
    return value


def _mask_query_secrets(text: str) -> str:
    return _QUERY_SECRET_RE.sub(r"\1***", text)


def _mask_fallback_redis_user(match: re.Match[str]) -> str:
    scheme_prefix, username = match.group(1), match.group(2)
    if username.lower() == "default" or len(username) < _MIN_REDIS_USER_TOKEN_LENGTH:
        return match.group(0)
    return f"{scheme_prefix}***@"


def _redact_fallback_url(url: str) -> str:
    redacted = _FALLBACK_URL_SECRET_RE.sub(r"\1:***@", url)
    redacted = _FALLBACK_REDIS_USER_TOKEN_RE.sub(_mask_fallback_redis_user, redacted)
    return _mask_query_secrets(redacted)


def _looks_like_basic_b64(token: str) -> bool:
    if token.endswith("=") and len(token) >= 4:
        return True
    if len(token) % 4 != 0:
        return False
    try:
        decoded = base64.b64decode(token.encode("ascii"), validate=True)
    except (ValueError, UnicodeEncodeError):
        return False
    if not decoded:
        return False
    try:
        text = decoded.decode("utf-8")
    except UnicodeDecodeError:
        return False
    if ":" in text and all(ch.isprintable() for ch in text):
        return True
    return len(token) >= 12 and all(0x20 <= byte <= 0x7E for byte in decoded)


def _mask_standalone_basic(match: re.Match[str]) -> str:
    scheme, token = match.group(1), match.group(2)
    if _looks_like_basic_b64(token):
        return f"{scheme} ***"
    return match.group(0)


def _is_disallowed_production_cors_origin(origin: str) -> bool:
    """Return True if a CORS origin is a wildcard, localhost, loopback, or malformed."""
    cleaned = origin.strip()
    if not cleaned or "*" in cleaned:
        return True
    candidate = cleaned if "://" in cleaned else f"http://{cleaned}"
    try:
        parsed = urlsplit(candidate)
        _ = parsed.port
    except ValueError:
        return True
    hostname = (parsed.hostname or "").lower().rstrip(".")
    if not hostname:
        return True
    if hostname == "localhost" or hostname.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError:
        return False
    if ip.is_loopback or ip.is_unspecified:
        return True
    mapped_v4 = getattr(ip, "ipv4_mapped", None)
    return bool(mapped_v4 is not None and (mapped_v4.is_loopback or mapped_v4.is_unspecified))


def _strip_inline_comment(raw: str) -> str:
    """Strip inline '# ...' comments (preceded by whitespace or at start) and outer spaces."""
    if raw.lstrip().startswith("#"):
        return ""
    return _INLINE_COMMENT_RE.split(raw, maxsplit=1)[0].strip()


def _extract_url_secrets(raw_url: str) -> list[str]:
    found: list[str] = []
    try:
        parsed = urlsplit(raw_url)
        if parsed.password:
            found.append(parsed.password)
            decoded = unquote(parsed.password)
            if decoded:
                found.append(decoded)
        elif (
            parsed.scheme.lower() in {"redis", "rediss"}
            and parsed.username
            and parsed.username.lower() != "default"
            and len(parsed.username) >= _MIN_REDIS_USER_TOKEN_LENGTH
        ):
            found.append(parsed.username)
            decoded_user = unquote(parsed.username)
            if decoded_user and len(decoded_user) >= MIN_EXACT_SECRET_LENGTH:
                found.append(decoded_user)
    except ValueError:
        pass
    return found


def _expand_secret_variants(secrets: tuple[str, ...]) -> tuple[str, ...]:
    """Expand >=8-char secrets to include JSON-escaped and repr-escaped forms, longest-first."""
    variants: set[str] = set()
    for secret in secrets:
        if not secret or len(secret) < MIN_EXACT_SECRET_LENGTH:
            continue
        variants.add(secret)
        json_utf8 = json.dumps(secret, ensure_ascii=False)[1:-1]
        if json_utf8:
            variants.add(json_utf8)
        json_ascii = json.dumps(secret, ensure_ascii=True)[1:-1]
        if json_ascii:
            variants.add(json_ascii)
        repr_inner = repr(secret)[1:-1]
        if repr_inner:
            variants.add(repr_inner)
    return tuple(sorted(variants, key=len, reverse=True))


def redact_url_password(url: str | None) -> str | None:
    """Mask any password component, Redis username token, or sensitive query parameter in a URL."""
    if url is None:
        return None
    try:
        parsed = urlsplit(url)
        raw_password = parsed.password
        raw_username = parsed.username
        raw_hostname = parsed.hostname
        raw_port = parsed.port
        raw_scheme = parsed.scheme
        raw_netloc = parsed.netloc
        raw_path = parsed.path
        raw_query = parsed.query
        raw_fragment = parsed.fragment
    except ValueError:
        return _redact_fallback_url(url)

    masked_query = _mask_query_secrets(f"?{raw_query}")[1:] if raw_query else raw_query
    is_redis_user_token = (
        raw_scheme.lower() in {"redis", "rediss"}
        and raw_password is None
        and raw_username is not None
        and len(raw_username) >= _MIN_REDIS_USER_TOKEN_LENGTH
        and raw_username.lower() != "default"
    )
    if raw_password is None and not is_redis_user_token:
        if masked_query == raw_query:
            return url
        return urlunsplit((raw_scheme, raw_netloc, raw_path, masked_query, raw_fragment))

    if raw_hostname is None:
        return _redact_fallback_url(url)

    host_part = f"[{raw_hostname}]" if ":" in raw_hostname else raw_hostname
    port_part = f":{raw_port}" if raw_port is not None else ""
    if is_redis_user_token:
        masked_netloc = f"***@{host_part}{port_part}"
    else:
        user_part = raw_username or ""
        masked_netloc = f"{user_part}:***@{host_part}{port_part}"
    return urlunsplit((raw_scheme, masked_netloc, raw_path, masked_query, raw_fragment))


def collect_env_secrets() -> tuple[str, ...]:
    """Collect non-empty secret values from process environment without reading .env files."""
    secrets: list[str] = []
    for env_key in _ENV_SECRET_KEYS:
        raw = os.environ.get(env_key)
        if raw:
            cleaned = _strip_inline_comment(raw)
            if cleaned:
                secrets.append(cleaned)
                if env_key == "BETA_INVITE_CODES":
                    secrets.extend(part.strip() for part in cleaned.split(",") if part.strip())
    for url_key in _ENV_URL_KEYS:
        raw_url = os.environ.get(url_key)
        if raw_url:
            cleaned_url = _strip_inline_comment(raw_url)
            if cleaned_url:
                secrets.extend(_extract_url_secrets(cleaned_url))
    return tuple(secrets)


def collect_settings_secrets(settings: "AppSettings | None") -> tuple[str, ...]:
    """Collect non-empty secret strings and URL credentials from AppSettings for scrubbing."""
    if settings is None:
        return ()
    secrets: list[str] = []
    for attr in (
        "serper_api_key",
        "gemini_api_key",
        "groq_api_key",
        "openai_api_key",
        "openrouter_api_key",
        "llm_custom_api_key",
        "langfuse_public_key",
        "langfuse_secret_key",
        "session_signing_secret",
        "session_signing_previous_secret",
        "telemetry_hmac_key",
        "beta_invite_codes",
    ):
        secret_obj = getattr(settings, attr, None)
        if secret_obj is not None:
            raw = secret_obj.get_secret_value()
            if raw:
                secrets.append(raw)
                if attr == "beta_invite_codes":
                    secrets.extend(part.strip() for part in raw.split(",") if part.strip())
    for url_attr in ("redis_url", "database_url", "langfuse_host", "llm_custom_base_url"):
        raw_url = getattr(settings, url_attr, None)
        if isinstance(raw_url, str) and raw_url:
            secrets.extend(_extract_url_secrets(raw_url))
    return tuple(secrets)


def scrub_sensitive_text(
    text: str,
    *,
    settings: "AppSettings | None" = None,
    extra_secrets: tuple[str, ...] = (),
    strip_traceback: bool = False,
) -> str:
    """Redact URL passwords, key-value tokens, Bearer/Basic auth, API keys, and secrets."""
    if not text:
        return ""

    def _mask_url(match: re.Match[str]) -> str:
        raw_url = match.group(0)
        return redact_url_password(raw_url) or "***"

    sanitized = text
    for url_attr in ("redis_url", "database_url", "langfuse_host", "llm_custom_base_url"):
        raw_url = getattr(settings, url_attr, None) if settings is not None else None
        if isinstance(raw_url, str) and raw_url:
            redacted = redact_url_password(raw_url)
            if redacted:
                sanitized = sanitized.replace(raw_url, redacted)

    sanitized = _EMBEDDED_URL_RE.sub(_mask_url, sanitized)
    sanitized = _mask_query_secrets(sanitized)
    sanitized = _BEARER_RE.sub(r"\1 ***", sanitized)
    sanitized = _AUTH_BASIC_RE.sub(r"\1 ***", sanitized)
    sanitized = _STANDALONE_BASIC_RE.sub(_mask_standalone_basic, sanitized)
    sanitized = _ESCAPED_QUOTED_KV_SECRET_RE.sub(r"\1\2\3\4\5***\7", sanitized)
    sanitized = _QUOTED_KV_DOUBLE_VAL_RE.sub(r'\1\2\1\3"***"', sanitized)
    sanitized = _QUOTED_KV_SINGLE_VAL_RE.sub(r"\1\2\1\3'***'", sanitized)
    sanitized = _UNQUOTED_KEY_DOUBLE_VAL_RE.sub(r'\1\2"***"', sanitized)
    sanitized = _UNQUOTED_KEY_SINGLE_VAL_RE.sub(r"\1\2'***'", sanitized)
    sanitized = _KV_SECRET_RE.sub(r"\1\2***", sanitized)
    sanitized = _SESSION_TOKEN_RE.sub("***", sanitized)
    sanitized = API_KEY_PREFIX_RE.sub("***", sanitized)

    for secret in _expand_secret_variants((*collect_settings_secrets(settings), *extra_secrets)):
        sanitized = sanitized.replace(secret, "***")

    if strip_traceback and "Traceback (most recent call last):" in sanitized:
        sanitized = sanitized.split("Traceback (most recent call last):", 1)[0].strip()

    return sanitized.strip()


class AppSettings(BaseSettings):
    """Application settings loaded from environment variables or .env without secret leaks."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_nested_delimiter="__",
        extra="ignore",
        hide_input_in_errors=True,
    )

    app_env: Literal["development", "staging", "production"] = "development"
    app_release: str = "0.1.0-rc3"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    serper_api_key: SecretStr | None = None
    redis_url: str | None = None
    catalog_mode: Literal["auto", "seed", "serper"] = "auto"
    cache_ttl_seconds: int = Field(default=1800, gt=0)
    sale_mode: bool = False
    sale_mode_cache_ttl_seconds: int = Field(default=600, gt=0)
    catalog_version: str = "1"
    response_cache_enabled: bool = True
    serper_timeout_seconds: float = Field(default=2.2, gt=0.0, allow_inf_nan=False)
    serper_max_retries: int = Field(default=1, ge=0, le=1)
    scoring: ScoringConfig = Field(default_factory=ScoringConfig)

    gemini_api_key: SecretStr | None = None
    groq_api_key: SecretStr | None = None
    openai_api_key: SecretStr | None = None
    openrouter_api_key: SecretStr | None = None
    llm_custom_base_url: str | None = None
    llm_custom_api_key: SecretStr | None = None
    llm_mode: Literal["auto", "fake", "live"] = "auto"
    explain_mode: Literal["auto", "llm", "template"] = "template"
    llm_primary_model: str = "groq/openai/gpt-oss-20b"
    llm_fallback_model: str | None = "gemini/gemini-2.5-flash-lite"
    llm_timeout_seconds: float = Field(default=0.85, gt=0.0, allow_inf_nan=False)
    llm_fallback_timeout_seconds: float = Field(default=0.75, gt=0.0, allow_inf_nan=False)
    request_deadline_seconds: float = Field(default=3.0, gt=0.0, allow_inf_nan=False)
    circuit_breaker_consecutive_failures: int = Field(default=5, ge=1)
    circuit_breaker_error_rate_threshold: float = Field(
        default=0.5, gt=0.0, le=1.0, allow_inf_nan=False
    )
    circuit_breaker_window_seconds: float = Field(default=30.0, gt=0.0, allow_inf_nan=False)
    circuit_breaker_open_seconds: float = Field(default=30.0, gt=0.0, allow_inf_nan=False)
    circuit_breaker_min_samples: int = Field(default=5, ge=1)
    guardrail_max_chars: int = Field(default=1000, ge=50, le=4000)

    database_url: str = "sqlite+aiosqlite:///./commerce_ai.db"
    session_ttl_seconds: int = Field(default=86400, gt=0)
    session_max_turns: int = Field(default=10, ge=2, le=50)
    cors_allowed_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:3000"]
    )
    rate_limit_rpm: int = Field(default=60, ge=0)
    rate_limit_key_prefix: str = "commerce_ai:rl"
    rate_limit_redis_cooldown_seconds: float = Field(default=30.0, gt=0.0, allow_inf_nan=False)
    trusted_proxy_cidrs: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["127.0.0.1/32", "::1/128"]
    )
    session_signing_secret: SecretStr | None = None
    session_signing_previous_secret: SecretStr | None = None
    telemetry_hmac_key: SecretStr | None = None
    beta_access_enabled: bool = False
    beta_invite_codes: SecretStr | None = None
    daily_session_quota: int = Field(default=150, ge=0)
    daily_ip_quota: int = Field(default=500, ge=0)
    quota_key_prefix: str = "commerce_ai:quota"
    quota_redis_cooldown_seconds: float = Field(default=30.0, gt=0.0, allow_inf_nan=False)
    daily_spend_cap_usd: Decimal = Field(
        default=Decimal("5.00"),
        ge=Decimal("0"),
        allow_inf_nan=False,
    )
    spend_cap_enabled: bool = True
    spend_ledger_key_prefix: str = "commerce_ai:spend"
    serper_cost_per_call_usd: Decimal = Field(
        default=Decimal("0.0010"),
        ge=Decimal("0"),
        allow_inf_nan=False,
    )
    serper_num_results: int = Field(default=10, ge=10, le=40)

    observability_mode: Literal["auto", "noop", "langfuse"] = "auto"
    langfuse_public_key: SecretStr | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_host: str = "https://cloud.langfuse.com"
    langfuse_timeout_seconds: float = Field(default=1.5, gt=0.0, allow_inf_nan=False)
    langfuse_sample_rate: float = Field(default=1.0, ge=0.0, le=1.0, allow_inf_nan=False)
    log_json: bool = True
    feedback_binding_ttl_seconds: int = Field(default=86400, gt=0)
    feedback_key_prefix: str = "commerce_ai:feedback"
    distributed_lock_enabled: bool = True
    distributed_lock_ttl_ms: int = Field(default=3500, ge=500, le=_DISTRIBUTED_LOCK_TTL_MAX_MS)
    distributed_lock_poll_interval_ms: int = Field(default=50, ge=10, le=500)
    distributed_lock_operation_timeout_seconds: float = Field(
        default=0.25, gt=0.0, le=1.0, allow_inf_nan=False
    )
    distributed_lock_redis_cooldown_seconds: float = Field(
        default=30.0, gt=0.0, allow_inf_nan=False
    )
    distributed_lock_key_prefix: str = "commerce_ai:lock:catalog"

    @field_validator(
        "serper_api_key",
        "gemini_api_key",
        "groq_api_key",
        "openai_api_key",
        "openrouter_api_key",
        "llm_custom_api_key",
        "langfuse_public_key",
        "langfuse_secret_key",
        "session_signing_secret",
        "session_signing_previous_secret",
        "telemetry_hmac_key",
        "beta_invite_codes",
        mode="before",
    )
    @classmethod
    def _clean_optional_secret(cls, value: Any) -> Any:
        if isinstance(value, SecretStr):
            return None if not value.get_secret_value().strip() else value
        if isinstance(value, str):
            cleaned = _strip_inline_comment(value)
            return None if cleaned == "" else cleaned
        return value

    @field_validator("redis_url", "llm_fallback_model", mode="before")
    @classmethod
    def _clean_optional_str(cls, value: Any) -> Any:
        if isinstance(value, str):
            cleaned = _strip_inline_comment(value)
            return None if cleaned == "" else cleaned
        return value

    @field_validator(
        "app_release",
        "database_url",
        "llm_primary_model",
        "rate_limit_key_prefix",
        "quota_key_prefix",
        "spend_ledger_key_prefix",
        "feedback_key_prefix",
        "distributed_lock_key_prefix",
        mode="before",
    )
    @classmethod
    def _clean_required_non_empty_str(cls, value: Any, info: ValidationInfo) -> Any:
        if isinstance(value, str):
            cleaned = _strip_inline_comment(value)
            if not cleaned:
                raise ValueError(f"{info.field_name} must not be empty")
            return cleaned
        return value

    @field_validator("cors_allowed_origins", mode="before")
    @classmethod
    def _clean_cors_allowed_origins(cls, value: Any) -> Any:
        return _parse_string_list_setting(value, field_name="cors_allowed_origins")

    @field_validator("trusted_proxy_cidrs", mode="before")
    @classmethod
    def _clean_trusted_proxy_cidrs(cls, value: Any) -> Any:
        parsed = _parse_string_list_setting(value, field_name="trusted_proxy_cidrs")
        if not isinstance(parsed, list):
            return parsed
        validated: list[str] = []
        for entry in parsed:
            try:
                network = ipaddress.ip_network(entry, strict=False)
            except ValueError as exc:
                raise ValueError(f"Invalid CIDR in trusted_proxy_cidrs: {entry!r}") from exc
            validated.append(str(network))
        return validated

    @field_validator("langfuse_host", mode="before")
    @classmethod
    def _clean_and_validate_langfuse_host(cls, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        cleaned = _strip_inline_comment(value)
        if not cleaned:
            raise ValueError("langfuse_host must not be empty")
        if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
            raise ValueError("langfuse_host must not contain whitespace or control characters")
        try:
            parsed = urlsplit(cleaned)
            _ = parsed.port
        except ValueError as exc:
            raise ValueError("langfuse_host must be a valid HTTP(S) URL") from exc
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            raise ValueError("langfuse_host must be a valid http:// or https:// URL")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("langfuse_host must not contain embedded credentials")
        if parsed.query or parsed.fragment:
            raise ValueError("langfuse_host must not contain query parameters or fragments")
        return cleaned.rstrip("/")

    @field_validator("llm_custom_base_url", mode="before")
    @classmethod
    def _clean_and_validate_llm_custom_base_url(cls, value: Any) -> Any:
        if value is None or not isinstance(value, str):
            return value
        cleaned = _strip_inline_comment(value)
        if not cleaned:
            return None
        if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
            raise ValueError(
                "llm_custom_base_url must not contain whitespace or control characters"
            )
        try:
            parsed = urlsplit(cleaned)
            _ = parsed.port
        except ValueError as exc:
            raise ValueError("llm_custom_base_url must be a valid HTTP(S) URL") from exc
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            raise ValueError("llm_custom_base_url must be a valid http:// or https:// URL")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("llm_custom_base_url must not contain embedded credentials")
        if parsed.query or parsed.fragment:
            raise ValueError("llm_custom_base_url must not contain query parameters or fragments")
        return cleaned.rstrip("/")

    @field_validator("catalog_version")
    @classmethod
    def _validate_catalog_version(cls, value: str) -> str:
        cleaned = value.strip()
        if not _CATALOG_VERSION_RE.fullmatch(cleaned):
            raise ValueError("catalog_version must match ^[A-Za-z0-9._-]{1,32}$")
        return cleaned

    @field_validator("distributed_lock_key_prefix")
    @classmethod
    def _validate_distributed_lock_key_prefix(cls, value: str) -> str:
        cleaned = value.strip().rstrip(":")
        if not cleaned:
            raise ValueError("distributed_lock_key_prefix must not be empty")
        return cleaned

    @field_validator(
        "app_env",
        "log_level",
        "catalog_mode",
        "llm_mode",
        "explain_mode",
        "cache_ttl_seconds",
        "sale_mode",
        "sale_mode_cache_ttl_seconds",
        "catalog_version",
        "response_cache_enabled",
        "serper_timeout_seconds",
        "serper_max_retries",
        "llm_timeout_seconds",
        "llm_fallback_timeout_seconds",
        "request_deadline_seconds",
        "circuit_breaker_consecutive_failures",
        "circuit_breaker_error_rate_threshold",
        "circuit_breaker_window_seconds",
        "circuit_breaker_open_seconds",
        "circuit_breaker_min_samples",
        "guardrail_max_chars",
        "session_ttl_seconds",
        "session_max_turns",
        "rate_limit_rpm",
        "rate_limit_redis_cooldown_seconds",
        "daily_session_quota",
        "daily_ip_quota",
        "quota_redis_cooldown_seconds",
        "daily_spend_cap_usd",
        "spend_cap_enabled",
        "serper_cost_per_call_usd",
        "serper_num_results",
        "beta_access_enabled",
        "observability_mode",
        "langfuse_timeout_seconds",
        "langfuse_sample_rate",
        "log_json",
        "feedback_binding_ttl_seconds",
        "distributed_lock_enabled",
        "distributed_lock_ttl_ms",
        "distributed_lock_poll_interval_ms",
        "distributed_lock_operation_timeout_seconds",
        "distributed_lock_redis_cooldown_seconds",
        mode="before",
    )
    @classmethod
    def _clean_scalar_env_str(cls, value: Any) -> Any:
        if isinstance(value, str):
            return _strip_inline_comment(value)
        return value

    @model_validator(mode="after")
    def _validate_production_secrets(self) -> Self:
        min_lock_ttl_ms = int(self.serper_timeout_seconds * 1000)
        if (
            self.distributed_lock_ttl_ms < min_lock_ttl_ms
            and "distributed_lock_ttl_ms" not in self.model_fields_set
        ):
            self.distributed_lock_ttl_ms = min(
                _DISTRIBUTED_LOCK_TTL_MAX_MS,
                max(min_lock_ttl_ms, min_lock_ttl_ms + 1000),
            )
        if self.distributed_lock_ttl_ms < min_lock_ttl_ms:
            raise ValueError(
                "distributed_lock_ttl_ms must be >= int(serper_timeout_seconds * 1000) "
                f"({self.distributed_lock_ttl_ms} < {min_lock_ttl_ms})"
            )
        if self.beta_access_enabled:
            raw_codes = (
                self.beta_invite_codes.get_secret_value()
                if self.beta_invite_codes is not None
                else ""
            )
            parsed_codes = [part.strip() for part in raw_codes.split(",") if part.strip()]
            if not parsed_codes:
                raise ValueError(
                    "beta_invite_codes must contain at least one non-empty invite code "
                    "when beta_access_enabled is True"
                )
        if self.app_env in {"staging", "production"}:
            if self.session_signing_secret is None:
                raise ValueError(
                    f"session_signing_secret must be configured when app_env is '{self.app_env}'"
                )
            if len(self.session_signing_secret.get_secret_value().encode("utf-8")) < 32:
                raise ValueError(
                    f"session_signing_secret must be at least 32 bytes in {self.app_env}"
                )
            if (
                self.session_signing_previous_secret is not None
                and len(self.session_signing_previous_secret.get_secret_value().encode("utf-8"))
                < 32
            ):
                raise ValueError(
                    f"session_signing_previous_secret must be at least 32 bytes in {self.app_env}"
                )
        if self.app_env == "production":
            if self.catalog_mode in {"auto", "seed"}:
                raise ValueError(
                    "catalog_mode must be 'serper' (cannot be 'auto' or 'seed') "
                    "when app_env is 'production'"
                )
            if self.llm_mode in {"auto", "fake"}:
                raise ValueError(
                    "llm_mode must be 'live' (cannot be 'auto' or 'fake') "
                    "when app_env is 'production'"
                )
            if self.observability_mode == "auto":
                raise ValueError(
                    "observability_mode must be explicitly 'langfuse' or 'noop' "
                    "(cannot be 'auto') when app_env is 'production'"
                )
            if self.serper_api_key is None:
                raise ValueError("serper_api_key must be configured when app_env is 'production'")
            primary_provider = self.llm_primary_model.split("/", 1)[0].strip().lower()
            provider_keys = {
                "gemini": ("gemini_api_key", self.gemini_api_key),
                "groq": ("groq_api_key", self.groq_api_key),
                "openai": ("openai_api_key", self.openai_api_key),
                "openrouter": ("openrouter_api_key", self.openrouter_api_key),
                "custom": ("llm_custom_api_key", self.llm_custom_api_key),
            }
            if primary_provider in provider_keys:
                key_name, key_val = provider_keys[primary_provider]
                if key_val is None:
                    raise ValueError(
                        f"{key_name} must be configured for llm_primary_model "
                        "when app_env is 'production'"
                    )
            elif (
                self.gemini_api_key is None
                and self.groq_api_key is None
                and self.openai_api_key is None
                and self.openrouter_api_key is None
                and self.llm_custom_api_key is None
            ):
                raise ValueError("An LLM API key must be configured when app_env is 'production'")
            if primary_provider == "custom" and self.llm_custom_base_url is None:
                raise ValueError(
                    "llm_custom_base_url must be configured for custom llm_primary_model "
                    "when app_env is 'production'"
                )
            if self.llm_custom_base_url is not None:
                parsed_custom = urlsplit(self.llm_custom_base_url)
                if parsed_custom.scheme.lower() != "https" or _is_disallowed_production_cors_origin(
                    self.llm_custom_base_url
                ):
                    raise ValueError(
                        "llm_custom_base_url must be a non-loopback https:// URL "
                        "when app_env is 'production'"
                    )
            if self.observability_mode == "langfuse" and (
                self.langfuse_public_key is None or self.langfuse_secret_key is None
            ):
                raise ValueError(
                    "langfuse_public_key and langfuse_secret_key must be configured "
                    "when observability_mode is 'langfuse' in production"
                )
            db_lower = self.database_url.strip().lower()
            if not db_lower.startswith("postgresql+asyncpg://") or len(db_lower) <= len(
                "postgresql+asyncpg://"
            ):
                raise ValueError(
                    "database_url must start with 'postgresql+asyncpg://' "
                    "when app_env is 'production'"
                )
            if self.redis_url is None or not self.redis_url.strip():
                raise ValueError("redis_url must be configured when app_env is 'production'")
            if any(
                _is_disallowed_production_cors_origin(origin)
                for origin in self.cors_allowed_origins
            ):
                raise ValueError(
                    "cors_allowed_origins must not contain wildcard or localhost/loopback "
                    "origins when app_env is 'production'"
                )
        return self

    @field_serializer("redis_url", "database_url", "llm_custom_base_url", when_used="always")
    def _serialize_redacted_url(self, value: str | None) -> str | None:
        return redact_url_password(value)

    def __repr_args__(self) -> Iterator[tuple[str | None, Any]]:
        for name, value in super().__repr_args__():
            if name in {"redis_url", "database_url", "llm_custom_base_url"} and isinstance(
                value, str
            ):
                yield name, redact_url_password(value)
            else:
                yield name, value

    @property
    def effective_cache_ttl_seconds(self) -> int:
        """Return active catalog/response TTL, shortened when sale_mode is enabled."""
        if self.sale_mode:
            return min(self.sale_mode_cache_ttl_seconds, self.cache_ttl_seconds)
        return self.cache_ttl_seconds

    @property
    def scoring_fingerprint(self) -> str:
        """Return deterministic SHA-256 hex digest of active scoring configuration."""
        canonical = json.dumps(
            self.scoring.model_dump(mode="json"),
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(canonical).hexdigest()

    def secret_values(self) -> tuple[str, ...]:
        """Return non-empty secret strings and URL credentials configured on this instance."""
        return collect_settings_secrets(self)

    def safe_summary(self) -> dict[str, Any]:
        """Return a credential-redacted configuration dictionary safe for diagnostics/logs."""
        return {
            "app_env": self.app_env,
            "app_release": self.app_release,
            "log_level": self.log_level,
            "serper_api_key": "***" if self.serper_api_key is not None else None,
            "gemini_api_key": "***" if self.gemini_api_key is not None else None,
            "groq_api_key": "***" if self.groq_api_key is not None else None,
            "openai_api_key": "***" if self.openai_api_key is not None else None,
            "openrouter_api_key": "***" if self.openrouter_api_key is not None else None,
            "llm_custom_base_url": redact_url_password(self.llm_custom_base_url),
            "llm_custom_api_key": "***" if self.llm_custom_api_key is not None else None,
            "redis_url": redact_url_password(self.redis_url),
            "database_url": redact_url_password(self.database_url),
            "catalog_mode": self.catalog_mode,
            "llm_mode": self.llm_mode,
            "explain_mode": self.explain_mode,
            "llm_primary_model": self.llm_primary_model,
            "llm_fallback_model": self.llm_fallback_model,
            "llm_timeout_seconds": self.llm_timeout_seconds,
            "llm_fallback_timeout_seconds": self.llm_fallback_timeout_seconds,
            "request_deadline_seconds": self.request_deadline_seconds,
            "guardrail_max_chars": self.guardrail_max_chars,
            "cache_ttl_seconds": self.cache_ttl_seconds,
            "sale_mode": self.sale_mode,
            "sale_mode_cache_ttl_seconds": self.sale_mode_cache_ttl_seconds,
            "effective_cache_ttl_seconds": self.effective_cache_ttl_seconds,
            "catalog_version": self.catalog_version,
            "response_cache_enabled": self.response_cache_enabled,
            "serper_timeout_seconds": self.serper_timeout_seconds,
            "serper_max_retries": self.serper_max_retries,
            "circuit_breaker_consecutive_failures": self.circuit_breaker_consecutive_failures,
            "circuit_breaker_error_rate_threshold": self.circuit_breaker_error_rate_threshold,
            "circuit_breaker_window_seconds": self.circuit_breaker_window_seconds,
            "circuit_breaker_open_seconds": self.circuit_breaker_open_seconds,
            "circuit_breaker_min_samples": self.circuit_breaker_min_samples,
            "session_ttl_seconds": self.session_ttl_seconds,
            "session_max_turns": self.session_max_turns,
            "cors_allowed_origins": list(self.cors_allowed_origins),
            "rate_limit_rpm": self.rate_limit_rpm,
            "rate_limit_key_prefix": self.rate_limit_key_prefix,
            "rate_limit_redis_cooldown_seconds": self.rate_limit_redis_cooldown_seconds,
            "trusted_proxy_cidrs": list(self.trusted_proxy_cidrs),
            "session_signing_secret": "***" if self.session_signing_secret is not None else None,
            "session_signing_previous_secret": (
                "***" if self.session_signing_previous_secret is not None else None
            ),
            "telemetry_hmac_key": "***" if self.telemetry_hmac_key is not None else None,
            "beta_access_enabled": self.beta_access_enabled,
            "beta_invite_codes": "***" if self.beta_invite_codes is not None else None,
            "daily_session_quota": self.daily_session_quota,
            "daily_ip_quota": self.daily_ip_quota,
            "quota_key_prefix": self.quota_key_prefix,
            "quota_redis_cooldown_seconds": self.quota_redis_cooldown_seconds,
            "daily_spend_cap_usd": str(self.daily_spend_cap_usd),
            "spend_cap_enabled": self.spend_cap_enabled,
            "spend_ledger_key_prefix": self.spend_ledger_key_prefix,
            "serper_cost_per_call_usd": str(self.serper_cost_per_call_usd),
            "serper_num_results": self.serper_num_results,
            "observability_mode": self.observability_mode,
            "langfuse_public_key": "***" if self.langfuse_public_key is not None else None,
            "langfuse_secret_key": "***" if self.langfuse_secret_key is not None else None,
            "langfuse_host": redact_url_password(self.langfuse_host),
            "langfuse_timeout_seconds": self.langfuse_timeout_seconds,
            "langfuse_sample_rate": self.langfuse_sample_rate,
            "log_json": self.log_json,
            "feedback_binding_ttl_seconds": self.feedback_binding_ttl_seconds,
            "feedback_key_prefix": self.feedback_key_prefix,
            "distributed_lock_enabled": self.distributed_lock_enabled,
            "distributed_lock_ttl_ms": self.distributed_lock_ttl_ms,
            "distributed_lock_poll_interval_ms": self.distributed_lock_poll_interval_ms,
            "distributed_lock_operation_timeout_seconds": (
                self.distributed_lock_operation_timeout_seconds
            ),
            "distributed_lock_redis_cooldown_seconds": (
                self.distributed_lock_redis_cooldown_seconds
            ),
            "distributed_lock_key_prefix": self.distributed_lock_key_prefix,
            "scoring": self.scoring.model_dump(),
            "scoring_fingerprint": self.scoring_fingerprint,
        }
