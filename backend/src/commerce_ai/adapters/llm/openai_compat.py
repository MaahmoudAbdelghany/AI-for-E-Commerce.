"""Async httpx adapter for OpenAI-compatible chat completions (Groq, OpenAI, OpenRouter, custom)."""

import logging
import time
from typing import Any

import httpx
from pydantic import SecretStr

from commerce_ai.adapters.llm._resilience import (
    NonCircuitBreakingLLMError,
    execute_bounded_llm_call,
    validate_json_response_content,
)
from commerce_ai.domain.errors import LLMProviderError
from commerce_ai.domain.models import LLMCallUsage, LLMRequest, LLMResponse
from commerce_ai.domain.resilience import CircuitBreaker

_PROVIDER_DEFAULT_BASE_URLS: dict[str, str] = {
    "groq": "https://api.groq.com/openai/v1",
    "openai": "https://api.openai.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
}
_OPENROUTER_APP_TITLE = "AI for E-Commerce"
_REASONING_MODEL_PREFIXES: tuple[str, ...] = (
    "openai/gpt-oss",
    "gpt-oss",
    "qwen3",
    "o1",
    "o3",
    "o4",
)
_OPENROUTER_MANDATORY_REASONING_PREFIXES: tuple[str, ...] = (
    "o1",
    "o3",
    "o4",
    "deepseek-r1",
    "qwq",
)

logger = logging.getLogger(__name__)


def _resolve_provider_and_model(
    model: str,
    provider: str | None,
    base_url: str | None,
) -> tuple[str, str, str]:
    cleaned_model = model.strip()
    if not cleaned_model:
        raise LLMProviderError(
            provider=provider or "openai",
            retriable=False,
            reason="LLM model identifier must not be empty",
        )

    explicit_provider = provider.strip().lower() if provider is not None else None
    resolved_provider = explicit_provider
    model_id = cleaned_model

    if "/" in cleaned_model:
        prefix, remainder = cleaned_model.split("/", 1)
        norm_prefix = prefix.strip().lower()
        stripped_remainder = remainder.strip()
        if norm_prefix in _PROVIDER_DEFAULT_BASE_URLS and (
            explicit_provider is None or explicit_provider == norm_prefix
        ):
            resolved_provider = norm_prefix
            # OpenRouter meta-routers (e.g. "openrouter/free", "openrouter/auto") are single-slash
            # model IDs whose leading "openrouter/" must remain part of the wire model ID.
            if norm_prefix == "openrouter" and "/" not in stripped_remainder:
                model_id = f"openrouter/{stripped_remainder}" if stripped_remainder else ""
            else:
                model_id = stripped_remainder
        elif explicit_provider is not None and norm_prefix == explicit_provider:
            model_id = stripped_remainder

    if not model_id:
        raise LLMProviderError(
            provider=resolved_provider or "openai",
            retriable=False,
            reason="LLM model identifier must not be empty",
        )

    if resolved_provider is None:
        resolved_provider = "openai"
    elif resolved_provider == "openrouter" and "/" not in model_id:
        model_id = f"openrouter/{model_id}"

    if base_url is not None:
        resolved_base_url = base_url.strip().rstrip("/")
    elif resolved_provider in _PROVIDER_DEFAULT_BASE_URLS:
        resolved_base_url = _PROVIDER_DEFAULT_BASE_URLS[resolved_provider]
    else:
        raise LLMProviderError(
            provider=resolved_provider,
            retriable=False,
            reason=f"base_url is required for OpenAI-compatible provider {resolved_provider!r}",
        )

    if not resolved_base_url:
        raise LLMProviderError(
            provider=resolved_provider,
            retriable=False,
            reason="base_url must not be empty",
        )

    return resolved_provider, model_id, resolved_base_url


def _extract_non_neg_int(mapping: dict[str, Any], key: str) -> int:
    raw = mapping.get(key, 0)
    if isinstance(raw, int) and not isinstance(raw, bool):
        return max(0, raw)
    return 0


def _matches_model_prefix(candidate: str, prefix: str) -> bool:
    return candidate == prefix or candidate.startswith(
        (f"{prefix}-", f"{prefix}:", f"{prefix}.", f"{prefix}_")
    )


def _matches_any_prefix(model_id: str, prefixes: tuple[str, ...]) -> bool:
    normalized = model_id.strip().lower()
    leaf = normalized.rsplit("/", 1)[-1]
    return any(
        _matches_model_prefix(normalized, prefix) or _matches_model_prefix(leaf, prefix)
        for prefix in prefixes
    )


def _supports_reasoning_effort(model_id: str) -> bool:
    """Return True only for reasoning-capable models accepting reasoning_effort."""
    return _matches_any_prefix(model_id, _REASONING_MODEL_PREFIXES)


class OpenAICompatibleLLMClient:
    """Async httpx LLMClient targeting OpenAI-compatible /chat/completions endpoints."""

    def __init__(
        self,
        api_key: SecretStr,
        *,
        model: str = "gpt-4o-mini",
        provider: str | None = None,
        base_url: str | None = None,
        timeout_seconds: float = 1.2,
        http_client: httpx.AsyncClient | None = None,
        circuit_breaker: CircuitBreaker | None = None,
    ) -> None:
        resolved_provider, model_id, resolved_base_url = _resolve_provider_and_model(
            model=model,
            provider=provider,
            base_url=base_url,
        )
        if not api_key.get_secret_value().strip():
            raise LLMProviderError(
                provider=resolved_provider,
                retriable=False,
                reason=f"API key for provider {resolved_provider!r} must not be empty",
            )
        if timeout_seconds <= 0:
            raise LLMProviderError(
                provider=resolved_provider,
                retriable=False,
                reason="timeout_seconds must be positive",
            )

        self._api_key = api_key
        self._provider = resolved_provider
        self._model_id = model_id
        self._base_url = resolved_base_url
        self._timeout_seconds = timeout_seconds
        self._client = http_client
        self._owns_client = http_client is None
        self._circuit_breaker = circuit_breaker

    def _redact(self, text: str) -> str:
        secret = self._api_key.get_secret_value()
        return text.replace(secret, "***") if secret else text

    async def _post_chat_completions(
        self,
        payload: dict[str, Any],
        *,
        timeout_seconds: float | None = None,
    ) -> httpx.Response:
        effective_timeout = (
            timeout_seconds if timeout_seconds is not None else self._timeout_seconds
        )
        url = f"{self._base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self._api_key.get_secret_value()}",
            "Content-Type": "application/json",
        }
        if self._provider == "openrouter":
            headers["X-OpenRouter-Title"] = _OPENROUTER_APP_TITLE
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=effective_timeout)
            self._owns_client = True
        return await self._client.post(
            url,
            json=payload,
            headers=headers,
            timeout=effective_timeout,
        )

    async def aclose(self) -> None:
        """Close internally owned httpx.AsyncClient if created."""
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    async def complete(self, request: LLMRequest) -> LLMResponse:
        """Execute one bounded /chat/completions request."""
        payload: dict[str, Any] = {
            "model": self._model_id,
            "messages": [
                {"role": message.role, "content": message.content} for message in request.messages
            ],
            "max_tokens": request.max_tokens,
            "temperature": request.temperature,
        }
        if request.json_mode:
            payload["response_format"] = {"type": "json_object"}
        if self._provider == "openrouter":
            if _matches_any_prefix(self._model_id, _OPENROUTER_MANDATORY_REASONING_PREFIXES):
                payload["reasoning"] = {"effort": "low", "exclude": True}
            else:
                payload["reasoning"] = {"enabled": False}
        elif _supports_reasoning_effort(self._model_id):
            payload["reasoning_effort"] = "low"

        async def _send(effective_timeout: float) -> LLMResponse:
            started = time.perf_counter()
            try:
                response = await self._post_chat_completions(
                    payload,
                    timeout_seconds=effective_timeout,
                )
            except httpx.TimeoutException as exc:
                reason = self._redact(f"{self._provider} request timed out: {exc}")
                logger.warning("%s", reason)
                raise LLMProviderError(
                    provider=self._provider,
                    retriable=True,
                    reason=reason,
                ) from exc
            except httpx.TransportError as exc:
                reason = self._redact(f"{self._provider} transport error: {exc}")
                logger.warning("%s", reason)
                raise LLMProviderError(
                    provider=self._provider,
                    retriable=True,
                    reason=reason,
                ) from exc
            except httpx.HTTPError as exc:
                reason = self._redact(f"{self._provider} HTTP error: {exc}")
                logger.warning("%s", reason)
                raise LLMProviderError(
                    provider=self._provider,
                    retriable=False,
                    reason=reason,
                ) from exc

            latency_ms = max(0.0, (time.perf_counter() - started) * 1000.0)

            if response.status_code < 200 or response.status_code >= 300:
                retriable = response.status_code == 429 or 500 <= response.status_code < 600
                reason = self._redact(f"{self._provider} API returned HTTP {response.status_code}")
                logger.warning("%s (retriable=%s)", reason, retriable)
                if 400 <= response.status_code < 500 and response.status_code not in {408, 429}:
                    raise NonCircuitBreakingLLMError(
                        provider=self._provider,
                        retriable=False,
                        reason=reason,
                    )
                raise LLMProviderError(
                    provider=self._provider,
                    retriable=retriable,
                    reason=reason,
                )

            try:
                body: Any = response.json()
            except ValueError as exc:
                raise LLMProviderError(
                    provider=self._provider,
                    retriable=False,
                    reason=f"{self._provider} API returned malformed JSON",
                ) from exc

            if not isinstance(body, dict):
                raise LLMProviderError(
                    provider=self._provider,
                    retriable=False,
                    reason=f"{self._provider} API response must be a JSON object",
                )

            rounded_latency_ms = round(latency_ms, 2)
            raw_model = body.get("model")
            model_used = (
                raw_model.strip()
                if isinstance(raw_model, str) and raw_model.strip()
                else self._model_id
            )

            usage = body.get("usage")
            has_usage = isinstance(usage, dict) and bool(usage)
            input_tokens = (
                _extract_non_neg_int(usage, "prompt_tokens") if isinstance(usage, dict) else 0
            )
            prompt_details = usage.get("prompt_tokens_details") if isinstance(usage, dict) else None
            raw_cached_tokens = (
                _extract_non_neg_int(prompt_details, "cached_tokens")
                if isinstance(prompt_details, dict)
                else 0
            )
            cached_input_tokens = min(raw_cached_tokens, input_tokens)
            # OpenAI/Groq completion_tokens ALREADY includes reasoning_tokens; NEVER add twice.
            output_tokens = (
                _extract_non_neg_int(usage, "completion_tokens") if isinstance(usage, dict) else 0
            )
            completion_details = (
                usage.get("completion_tokens_details") if isinstance(usage, dict) else None
            )
            reasoning_tokens = (
                _extract_non_neg_int(completion_details, "reasoning_tokens")
                if isinstance(completion_details, dict)
                else 0
            )
            error_usage = (
                LLMCallUsage(
                    task_name=request.task_name,
                    provider=self._provider,
                    model=model_used,
                    input_tokens=input_tokens,
                    cached_input_tokens=cached_input_tokens,
                    output_tokens=output_tokens,
                    reasoning_tokens=reasoning_tokens,
                    latency_ms=rounded_latency_ms,
                    used_fallback_model=False,
                )
                if has_usage
                else None
            )

            choices = body.get("choices")
            if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                raise LLMProviderError(
                    provider=self._provider,
                    retriable=False,
                    reason=f"{self._provider} API response missing valid 'choices' list",
                    usage=error_usage,
                )

            finish_reason = choices[0].get("finish_reason")
            is_content_filter = (
                isinstance(finish_reason, str) and finish_reason.strip().lower() == "content_filter"
            )
            message_obj = choices[0].get("message")
            raw_content = message_obj.get("content") if isinstance(message_obj, dict) else None
            if not isinstance(raw_content, str) or not raw_content.strip():
                if is_content_filter:
                    raise NonCircuitBreakingLLMError(
                        provider=self._provider,
                        retriable=False,
                        reason=(
                            f"{self._provider} API blocked content (finish_reason=content_filter)"
                        ),
                        usage=error_usage,
                    )
                raise LLMProviderError(
                    provider=self._provider,
                    retriable=False,
                    reason=f"{self._provider} API response missing text message content",
                    usage=error_usage,
                )

            if request.json_mode or request.json_schema is not None:
                validate_json_response_content(
                    raw_content,
                    provider=self._provider,
                    json_mode=request.json_mode,
                    json_schema=request.json_schema,
                    task_name=request.task_name,
                    usage=error_usage,
                )

            return LLMResponse(
                content=raw_content,
                provider=self._provider,
                model=model_used,
                input_tokens=input_tokens,
                cached_input_tokens=cached_input_tokens,
                output_tokens=output_tokens,
                reasoning_tokens=reasoning_tokens,
                latency_ms=rounded_latency_ms,
                used_fallback_model=False,
            )

        return await execute_bounded_llm_call(
            provider=self._provider,
            default_timeout_seconds=self._timeout_seconds,
            circuit_breaker=self._circuit_breaker,
            call_fn=_send,
            operation=request.task_name,
            json_mode=request.json_mode,
            json_schema=request.json_schema,
        )
