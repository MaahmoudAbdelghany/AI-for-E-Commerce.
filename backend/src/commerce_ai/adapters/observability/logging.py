"""Structured structlog JSON logging setup, request_id contextvars, and secret scrubbing."""

import logging
import sys
from collections.abc import MutableMapping
from typing import Any, TextIO

import structlog
from structlog.types import EventDict, Processor

from commerce_ai.config.settings import AppSettings, scrub_sensitive_text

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
        "langfuse_public_key",
        "langfuse_secret_key",
        "session_signing_secret",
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


def configure_logging(
    settings: AppSettings,
    *,
    stream: TextIO | None = None,
) -> None:
    """Configure structlog and stdlib logging with JSON/console output and secret scrubbing."""
    target_level = getattr(logging, settings.log_level, logging.INFO)
    scrub_processor = _build_secret_scrubbing_processor(settings)

    shared_pre_chain: list[Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True, key="timestamp"),
        scrub_processor,
    ]

    renderer: Processor = (
        structlog.processors.JSONRenderer(ensure_ascii=False)
        if settings.log_json
        else structlog.dev.ConsoleRenderer(colors=False)
    )

    structlog.configure(
        processors=[
            *shared_pre_chain,
            structlog.stdlib.PositionalArgumentsFormatter(),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,
    )

    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared_pre_chain,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            renderer,
        ],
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
