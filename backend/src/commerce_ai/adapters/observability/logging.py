"""Structured structlog JSON logging setup, request_id contextvars, and secret scrubbing."""

import json
import logging
import sys
from collections.abc import MutableMapping
from typing import Any, TextIO

import structlog
from structlog.types import EventDict, Processor

from commerce_ai.config.settings import (
    MIN_EXACT_SECRET_LENGTH,
    AppSettings,
    collect_settings_secrets,
    scrub_sensitive_text,
)

_SENSITIVE_KEY_NAMES = frozenset(
    {
        "password",
        "passwd",
        "pwd",
        "secret",
        "api_key",
        "apikey",
        "authorization",
        "auth_token",
        "access_token",
        "refresh_token",
        "serper_api_key",
        "gemini_api_key",
        "groq_api_key",
        "openai_api_key",
        "openrouter_api_key",
        "llm_custom_api_key",
        "langfuse_public_key",
        "langfuse_secret_key",
        "session_signing_secret",
        "telemetry_hmac_key",
        "x-session-token",
        "x_session_token",
        "session_token",
    }
)


class _ManagedStreamHandler(logging.StreamHandler[Any]):
    """Tagged stream handler replaced cleanly when logging is reconfigured."""

    _commerce_ai_managed: bool = True


class _DynamicStdout:
    """Proxy stdout so uvicorn CLI output and pytest capsys capture both see live writes."""

    def write(self, data: str) -> int:
        return sys.stdout.write(data)

    def flush(self) -> None:
        sys.stdout.flush()

    def isatty(self) -> bool:
        isatty_fn = getattr(sys.stdout, "isatty", None)
        return bool(isatty_fn()) if callable(isatty_fn) else False

    @property
    def encoding(self) -> str:
        return str(getattr(sys.stdout, "encoding", "utf-8"))


def bind_request_id(request_id: str) -> None:
    """Bind request_id into task-local structlog contextvars."""
    structlog.contextvars.bind_contextvars(request_id=request_id)


def clear_request_context() -> None:
    """Clear task-local structlog contextvars."""
    structlog.contextvars.clear_contextvars()


def scrub_log_value(
    value: Any,
    *,
    settings: AppSettings | None = None,
    extra_secrets: tuple[str, ...] = (),
) -> Any:
    """Recursively scrub credentials, URL passwords, and API key prefixes in log values."""
    if isinstance(value, str):
        return scrub_sensitive_text(value, settings=settings, extra_secrets=extra_secrets)
    if isinstance(value, BaseException):
        return scrub_sensitive_text(
            f"{type(value).__name__}: {value}",
            settings=settings,
            extra_secrets=extra_secrets,
        )
    if isinstance(value, dict):
        cleaned: dict[Any, Any] = {}
        for key, item in value.items():
            if isinstance(key, str) and key.lower() in _SENSITIVE_KEY_NAMES and item is not None:
                cleaned[key] = "***"
            else:
                cleaned[key] = scrub_log_value(
                    item,
                    settings=settings,
                    extra_secrets=extra_secrets,
                )
        return cleaned
    if isinstance(value, list):
        return [
            scrub_log_value(item, settings=settings, extra_secrets=extra_secrets) for item in value
        ]
    if isinstance(value, tuple):
        return tuple(
            scrub_log_value(item, settings=settings, extra_secrets=extra_secrets) for item in value
        )
    return value


def _build_secret_scrubbing_processor(settings: AppSettings | None) -> Processor:
    def _scrub_processor(
        _logger: Any,
        _method_name: str,
        event_dict: MutableMapping[str, Any],
    ) -> EventDict:
        for key in list(event_dict.keys()):
            if isinstance(key, str) and key.lower() in _SENSITIVE_KEY_NAMES:
                if event_dict[key] is not None:
                    event_dict[key] = "***"
            else:
                event_dict[key] = scrub_log_value(event_dict[key], settings=settings)
        return event_dict

    return _scrub_processor


def _collect_rendered_secret_variants(settings: AppSettings | None) -> tuple[str, ...]:
    """Collect >=8-char single- and double-escaped secret variants for rendered log scrubbing."""
    variants: set[str] = set()
    for secret in collect_settings_secrets(settings):
        if not secret or len(secret) < MIN_EXACT_SECRET_LENGTH:
            continue
        json_utf8 = json.dumps(secret, ensure_ascii=False)[1:-1]
        json_ascii = json.dumps(secret, ensure_ascii=True)[1:-1]
        repr_inner = repr(secret)[1:-1]
        for candidate in (
            secret,
            json_utf8,
            json_ascii,
            repr_inner,
            json.dumps(json_utf8, ensure_ascii=False)[1:-1],
            json.dumps(json_ascii, ensure_ascii=True)[1:-1],
            json.dumps(repr_inner, ensure_ascii=False)[1:-1],
        ):
            if candidate:
                variants.add(candidate)
    return tuple(sorted(variants, key=len, reverse=True))


class _ScrubbingProcessorFormatter(structlog.stdlib.ProcessorFormatter):
    """ProcessorFormatter subclass scrubbing the final rendered line as a safety net."""

    def __init__(
        self,
        *args: Any,
        settings: AppSettings | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._settings = settings
        self._rendered_extra_secrets = _collect_rendered_secret_variants(settings)

    def format(self, record: logging.LogRecord) -> str:
        rendered = super().format(record)
        if rendered.lstrip().startswith("{"):
            try:
                parsed = json.loads(rendered)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, dict):
                scrubbed_obj = scrub_log_value(
                    parsed,
                    settings=self._settings,
                    extra_secrets=self._rendered_extra_secrets,
                )
                return json.dumps(scrubbed_obj, ensure_ascii=False)
        return scrub_sensitive_text(
            rendered,
            settings=self._settings,
            extra_secrets=self._rendered_extra_secrets,
        )


def _build_release_context_processor(settings: AppSettings) -> Processor:
    app_env = settings.app_env
    app_release = settings.app_release

    def _release_context_processor(
        _logger: Any,
        _method_name: str,
        event_dict: MutableMapping[str, Any],
    ) -> EventDict:
        event_dict.setdefault("app_env", app_env)
        event_dict.setdefault("release", app_release)
        return event_dict

    return _release_context_processor


def configure_logging(
    settings: AppSettings,
    *,
    stream: TextIO | None = None,
) -> None:
    """Configure structlog and stdlib logging with JSON/console output and secret scrubbing."""
    target_level = getattr(logging, settings.log_level, logging.INFO)
    release_processor = _build_release_context_processor(settings)
    scrub_processor = _build_secret_scrubbing_processor(settings)

    shared_pre_chain: list[Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.PositionalArgumentsFormatter(),
        structlog.processors.TimeStamper(fmt="iso", utc=True, key="timestamp"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]

    renderer: Processor = (
        structlog.processors.JSONRenderer(ensure_ascii=False)
        if settings.log_json
        else structlog.dev.ConsoleRenderer(colors=False)
    )

    structlog.configure(
        processors=[
            *shared_pre_chain,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,
    )

    foreign_pre_chain: list[Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.ExtraAdder(),
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.PositionalArgumentsFormatter(),
        structlog.processors.TimeStamper(fmt="iso", utc=True, key="timestamp"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]

    formatter = _ScrubbingProcessorFormatter(
        foreign_pre_chain=foreign_pre_chain,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            release_processor,
            scrub_processor,
            renderer,
        ],
        settings=settings,
    )

    target_stream: Any = stream if stream is not None else _DynamicStdout()
    handler = _ManagedStreamHandler(target_stream)
    handler.setFormatter(formatter)
    handler.setLevel(target_level)

    root_logger = logging.getLogger()
    preserved_caplog = [
        existing
        for existing in root_logger.handlers
        if type(existing).__name__ == "LogCaptureHandler"
    ]
    root_logger.handlers = [*preserved_caplog, handler]

    if preserved_caplog and root_logger.level != logging.NOTSET:
        root_logger.setLevel(min(root_logger.level, target_level))
    else:
        root_logger.setLevel(target_level)

    for uvicorn_logger_name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uv_logger = logging.getLogger(uvicorn_logger_name)
        uv_logger.handlers.clear()
        uv_logger.propagate = True

    noisy_level = max(logging.WARNING, target_level)
    for noisy_logger_name in ("httpx", "httpcore"):
        logging.getLogger(noisy_logger_name).setLevel(noisy_level)
