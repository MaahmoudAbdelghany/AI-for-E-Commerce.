"""Typed runtime configuration loaded safely via pydantic-settings."""

import ipaddress
import json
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
_QUERY_SECRET_RE = re.compile(
    r"([?&](?:password|passwd|pwd|pass|token|secret|api[_-]?key)=)([^&#\s]+)",
    re.IGNORECASE,
)
_EMBEDDED_URL_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*://[^\s\"'<>]+")
_KV_SECRET_RE = re.compile(
    r"\b(password|passwd|pwd|secret|token|api[_-]?key|session_signing_secret|x[_-]session[_-]token)"
    r"\b(\s*[:=]\s*)([^\s,;'\"]+)",
    re.IGNORECASE,
)
_SESSION_TOKEN_RE = re.compile(r"\bv1\.[0-9a-fA-F]{32}\.[A-Za-z0-9_-]{16,}\b")
_BEARER_RE = re.compile(r"\b(Bearer)\s+([^\s,;'\"]+)", re.IGNORECASE)
API_KEY_PREFIX_RE = re.compile(
    r"\b(?:AIza[0-9A-Za-z_-]{10,}|pk-lf-[0-9A-Za-z_-]{3,}|sk-lf-[0-9A-Za-z_-]{3,}"
    r"|sk-[0-9A-Za-z_-]{10,}|gsk_[0-9A-Za-z_-]{10,})\b"
)
_CATALOG_VERSION_RE = re.compile(r"^[A-Za-z0-9._-]{1,32}$")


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


def _redact_fallback_url(url: str) -> str:
    return _mask_query_secrets(_FALLBACK_URL_SECRET_RE.sub(r"\1:***@", url))


def _strip_inline_comment(raw: str) -> str:
    """Strip inline '# ...' comments (preceded by whitespace or at start) and outer spaces."""
    if raw.lstrip().startswith("#"):
        return ""
    return _INLINE_COMMENT_RE.split(raw, maxsplit=1)[0].strip()


def redact_url_password(url: str | None) -> str | None:
    """Mask any password component or sensitive query parameter in a connection URL."""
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
    if raw_password is None:
        if masked_query == raw_query:
            return url
        return urlunsplit((raw_scheme, raw_netloc, raw_path, masked_query, raw_fragment))

    if raw_hostname is None:
        return _redact_fallback_url(url)

    user_part = raw_username or ""
    host_part = f"[{raw_hostname}]" if ":" in raw_hostname else raw_hostname
    port_part = f":{raw_port}" if raw_port is not None else ""
    masked_netloc = f"{user_part}:***@{host_part}{port_part}"
    return urlunsplit((raw_scheme, masked_netloc, raw_path, masked_query, raw_fragment))


def collect_settings_secrets(settings: "AppSettings | None") -> tuple[str, ...]:
    """Collect non-empty secret strings and URL passwords from AppSettings for scrubbing."""
    if settings is None:
        return ()
    secrets: list[str] = []
    for attr in (
        "serper_api_key",
        "gemini_api_key",
        "groq_api_key",
        "openai_api_key",
        "langfuse_public_key",
        "langfuse_secret_key",
        "session_signing_secret",
    ):
        secret_obj = getattr(settings, attr, None)
        if secret_obj is not None:
            raw = secret_obj.get_secret_value()
            if raw:
                secrets.append(raw)
    for url_attr in ("redis_url", "database_url", "langfuse_host"):
        raw_url = getattr(settings, url_attr, None)
        if isinstance(raw_url, str) and raw_url:
            try:
                parsed = urlsplit(raw_url)
                if parsed.password:
                    secrets.append(parsed.password)
                    decoded = unquote(parsed.password)
                    if decoded:
                        secrets.append(decoded)
            except ValueError:
                pass
    return tuple(secrets)


def scrub_sensitive_text(
    text: str,
    *,
    settings: "AppSettings | None" = None,
    extra_secrets: tuple[str, ...] = (),
    strip_traceback: bool = False,
) -> str:
    """Redact URL passwords, key-value tokens, Bearer headers, API keys, and configured secrets."""
    if not text:
        return ""

    def _mask_url(match: re.Match[str]) -> str:
        raw_url = match.group(0)
        return redact_url_password(raw_url) or "***"

    sanitized = text
    for url_attr in ("redis_url", "database_url"):
        raw_url = getattr(settings, url_attr, None) if settings is not None else None
        if isinstance(raw_url, str) and raw_url:
            redacted = redact_url_password(raw_url)
            if redacted:
                sanitized = sanitized.replace(raw_url, redacted)

    sanitized = _EMBEDDED_URL_RE.sub(_mask_url, sanitized)
    sanitized = _KV_SECRET_RE.sub(r"\1\2***", sanitized)
    sanitized = _SESSION_TOKEN_RE.sub("***", sanitized)
    sanitized = _BEARER_RE.sub(r"\1 ***", sanitized)
    sanitized = API_KEY_PREFIX_RE.sub("***", sanitized)

    for secret in (*collect_settings_secrets(settings), *extra_secrets):
        if secret:
            sanitized = sanitized.replace(secret, "***")

    if strip_traceback and "Traceback (most recent call last):" in sanitized:
        sanitized = sanitized.split("Traceback (most recent call last):", 1)[0].strip()

    return sanitized.strip()


class AppSettings(BaseSettings):
    """Application settings loaded from environment variables or .env without secret leaks."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: Literal["development", "staging", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    serper_api_key: SecretStr | None = None
    redis_url: str | None = None
    catalog_mode: Literal["auto", "seed", "serper"] = "auto"
    cache_ttl_seconds: int = Field(default=1800, gt=0)
    sale_mode: bool = False
    sale_mode_cache_ttl_seconds: int = Field(default=600, gt=0)
    catalog_version: str = "1"
    response_cache_enabled: bool = True
    serper_timeout_seconds: float = Field(default=1.0, gt=0.0, allow_inf_nan=False)
    serper_max_retries: int = Field(default=1, ge=0, le=1)
    scoring: ScoringConfig = Field(default_factory=ScoringConfig)

    gemini_api_key: SecretStr | None = None
    groq_api_key: SecretStr | None = None
    openai_api_key: SecretStr | None = None
    llm_mode: Literal["auto", "fake", "live"] = "auto"
    explain_mode: Literal["auto", "llm", "template"] = "template"
    llm_primary_model: str = "gemini/gemini-2.5-flash"
    llm_fallback_model: str | None = "groq/llama-3.3-70b-versatile"
    llm_timeout_seconds: float = Field(default=1.2, gt=0.0, allow_inf_nan=False)
    llm_fallback_timeout_seconds: float = Field(default=0.8, gt=0.0, allow_inf_nan=False)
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
        default=Decimal("0.0005"),
        ge=Decimal("0"),
        allow_inf_nan=False,
    )

    observability_mode: Literal["auto", "noop", "langfuse"] = "auto"
    langfuse_public_key: SecretStr | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_host: str = "https://cloud.langfuse.com"
    langfuse_timeout_seconds: float = Field(default=1.5, gt=0.0, allow_inf_nan=False)
    log_json: bool = True
    feedback_binding_ttl_seconds: int = Field(default=86400, gt=0)
    feedback_key_prefix: str = "commerce_ai:feedback"
    distributed_lock_enabled: bool = True
    distributed_lock_ttl_ms: int = Field(default=3000, ge=500, le=10000)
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
        "langfuse_public_key",
        "langfuse_secret_key",
        "session_signing_secret",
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
        "observability_mode",
        "langfuse_timeout_seconds",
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
        if self.app_env == "production":
            if self.session_signing_secret is None:
                raise ValueError(
                    "session_signing_secret must be configured when app_env is 'production'"
                )
            if len(self.session_signing_secret.get_secret_value().encode("utf-8")) < 32:
                raise ValueError("session_signing_secret must be at least 32 bytes in production")
        return self

    @field_serializer("redis_url", "database_url", when_used="always")
    def _serialize_redacted_url(self, value: str | None) -> str | None:
        return redact_url_password(value)

    def __repr_args__(self) -> Iterator[tuple[str | None, Any]]:
        for name, value in super().__repr_args__():
            if name in {"redis_url", "database_url"} and isinstance(value, str):
                yield name, redact_url_password(value)
            else:
                yield name, value

    @property
    def effective_cache_ttl_seconds(self) -> int:
        """Return active catalog/response TTL, shortened when sale_mode is enabled."""
        if self.sale_mode:
            return min(self.sale_mode_cache_ttl_seconds, self.cache_ttl_seconds)
        return self.cache_ttl_seconds

    def safe_summary(self) -> dict[str, Any]:
        """Return a credential-redacted configuration dictionary safe for diagnostics/logs."""
        return {
            "app_env": self.app_env,
            "log_level": self.log_level,
            "serper_api_key": "***" if self.serper_api_key is not None else None,
            "gemini_api_key": "***" if self.gemini_api_key is not None else None,
            "groq_api_key": "***" if self.groq_api_key is not None else None,
            "openai_api_key": "***" if self.openai_api_key is not None else None,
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
            "daily_session_quota": self.daily_session_quota,
            "daily_ip_quota": self.daily_ip_quota,
            "quota_key_prefix": self.quota_key_prefix,
            "quota_redis_cooldown_seconds": self.quota_redis_cooldown_seconds,
            "daily_spend_cap_usd": str(self.daily_spend_cap_usd),
            "spend_cap_enabled": self.spend_cap_enabled,
            "spend_ledger_key_prefix": self.spend_ledger_key_prefix,
            "serper_cost_per_call_usd": str(self.serper_cost_per_call_usd),
            "observability_mode": self.observability_mode,
            "langfuse_public_key": "***" if self.langfuse_public_key is not None else None,
            "langfuse_secret_key": "***" if self.langfuse_secret_key is not None else None,
            "langfuse_host": redact_url_password(self.langfuse_host),
            "langfuse_timeout_seconds": self.langfuse_timeout_seconds,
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
        }
