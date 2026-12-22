"""Async httpx adapter for Google Gemini generateContent API."""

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

GEMINI_DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
_GEMINI_SAFETY_FINISH_REASONS = frozenset(
    {
        "SAFETY",
        "RECITATION",
        "BLOCKLIST",
        "PROHIBITED_CONTENT",
        "SPII",
        "IMAGE_SAFETY",
        "LANGUAGE",
    }
)

logger = logging.getLogger(__name__)


def _normalize_gemini_model_id(model: str) -> str:
    cleaned = model.strip()
    if cleaned.startswith("gemini/"):
        cleaned = cleaned.split("/", 1)[1].strip()
    if not cleaned:
        raise LLMProviderError(
            provider="gemini",
            retriable=False,
            reason="Gemini model identifier must not be empty",
        )
    return cleaned


def _extract_non_neg_int(mapping: dict[str, Any], key: str) -> int:
    raw = mapping.get(key, 0)
    if isinstance(raw, int) and not isinstance(raw, bool):
        return max(0, raw)
    return 0


def _supports_zero_thinking_budget(model_id: str) -> bool:
    """Return True only for Gemini 2.5 Flash variants that accept thinkingBudget=0.

    Gemini 2.5 Pro rejects thinkingBudget=0 and Gemini 3 uses thinkingLevel instead.
    """
    normalized = model_id.strip().lower()
    if normalized.startswith("gemini/"):
        normalized = normalized.split("/", 1)[1].strip()
    if normalized.startswith("models/"):
        normalized = normalized.split("/", 1)[1].strip()
    return normalized == "gemini-2.5-flash" or normalized.startswith(
        ("gemini-2.5-flash-", "gemini-2.5-flash:", "gemini-2.5-flash.")
    )


class GeminiLLMClient:
    """Async httpx LLMClient calling Gemini generateContent with header-only API key auth."""

    def __init__(
        self,
        api_key: SecretStr,
        *,
        model: str = "gemini-2.5-flash",
        timeout_seconds: float = 1.2,
        base_url: str = GEMINI_DEFAULT_BASE_URL,
        http_client: httpx.AsyncClient | None = None,
        circuit_breaker: CircuitBreaker | None = None,
    ) -> None:
        if not api_key.get_secret_value().strip():
            raise LLMProviderError(
                provider="gemini",
                retriable=False,
                reason="GEMINI_API_KEY must not be empty",
            )
        if timeout_seconds <= 0:
            raise LLMProviderError(
                provider="gemini",
                retriable=False,
                reason="timeout_seconds must be positive",
            )
        self._api_key = api_key
        self._model_id = _normalize_gemini_model_id(model)
        self._timeout_seconds = timeout_seconds
        self._base_url = base_url.rstrip("/")
        self._client = http_client
        self._owns_client = http_client is None
        self._circuit_breaker = circuit_breaker

    def _redact(self, text: str) -> str:
        secret = self._api_key.get_secret_value()
        return text.replace(secret, "***") if secret else text

    async def _post_generate_content(
        self,
        payload: dict[str, Any],
        *,
        timeout_seconds: float | None = None,
    ) -> httpx.Response:
        effective_timeout = (
            timeout_seconds if timeout_seconds is not None else self._timeout_seconds
        )
        url = f"{self._base_url}/models/{self._model_id}:generateContent"
        headers = {
            "x-goog-api-key": self._api_key.get_secret_value(),
            "Content-Type": "application/json",
        }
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
        """Execute one bounded Gemini generateContent request."""
        system_parts: list[dict[str, str]] = []
        contents: list[dict[str, Any]] = []
        for message in request.messages:
            if message.role == "system":
                if message.content.strip():
                    system_parts.append({"text": message.content})
                continue
            gemini_role = "model" if message.role == "assistant" else "user"
            contents.append({"role": gemini_role, "parts": [{"text": message.content}]})

        if not contents and system_parts:
            contents.append({"role": "user", "parts": system_parts})
            system_parts = []

        generation_config: dict[str, Any] = {
            "maxOutputTokens": request.max_tokens,
            "temperature": request.temperature,
        }
        if _supports_zero_thinking_budget(self._model_id):
            generation_config["thinkingConfig"] = {"thinkingBudget": 0}
        if request.json_mode:
            generation_config["responseMimeType"] = "application/json"

        payload: dict[str, Any] = {
            "contents": contents,
            "generationConfig": generation_config,
        }
        if system_parts:
            payload["systemInstruction"] = {"parts": system_parts}

        async def _send(effective_timeout: float) -> LLMResponse:
            started = time.perf_counter()
            try:
                response = await self._post_generate_content(
                    payload,
                    timeout_seconds=effective_timeout,
                )
            except httpx.TimeoutException as exc:
                reason = self._redact(f"Gemini request timed out: {exc}")
                logger.warning("%s", reason)
                raise LLMProviderError(provider="gemini", retriable=True, reason=reason) from exc
            except httpx.TransportError as exc:
                reason = self._redact(f"Gemini transport error: {exc}")
                logger.warning("%s", reason)
                raise LLMProviderError(provider="gemini", retriable=True, reason=reason) from exc
            except httpx.HTTPError as exc:
                reason = self._redact(f"Gemini HTTP error: {exc}")
                logger.warning("%s", reason)
                raise LLMProviderError(provider="gemini", retriable=False, reason=reason) from exc

            latency_ms = max(0.0, (time.perf_counter() - started) * 1000.0)

            if response.status_code < 200 or response.status_code >= 300:
                retriable = response.status_code == 429 or 500 <= response.status_code < 600
                reason = self._redact(f"Gemini API returned HTTP {response.status_code}")
                logger.warning("%s (retriable=%s)", reason, retriable)
                if 400 <= response.status_code < 500 and response.status_code not in {408, 429}:
                    raise NonCircuitBreakingLLMError(
                        provider="gemini",
                        retriable=False,
                        reason=reason,
                    )
                raise LLMProviderError(provider="gemini", retriable=retriable, reason=reason)

            try:
                body: Any = response.json()
            except ValueError as exc:
                raise LLMProviderError(
                    provider="gemini",
                    retriable=False,
                    reason="Gemini API returned malformed JSON",
                ) from exc

            if not isinstance(body, dict):
                raise LLMProviderError(
                    provider="gemini",
                    retriable=False,
                    reason="Gemini API response must be a JSON object",
                )

            rounded_latency_ms = round(latency_ms, 2)
            usage = body.get("usageMetadata")
            has_usage = isinstance(usage, dict) and bool(usage)
            input_tokens = (
                _extract_non_neg_int(usage, "promptTokenCount") if isinstance(usage, dict) else 0
            )
            raw_cached_tokens = (
                _extract_non_neg_int(usage, "cachedContentTokenCount")
                if isinstance(usage, dict)
                else 0
            )
            cached_input_tokens = min(raw_cached_tokens, input_tokens)
            candidates_tokens = (
                _extract_non_neg_int(usage, "candidatesTokenCount")
                if isinstance(usage, dict)
                else 0
            )
            thoughts_tokens = (
                _extract_non_neg_int(usage, "thoughtsTokenCount") if isinstance(usage, dict) else 0
            )
            # Google bills thoughtsTokenCount at output rate separately from candidatesTokenCount.
            # reasoning_tokens is informational only (already included in output_tokens).
            output_tokens = candidates_tokens + thoughts_tokens
            reasoning_tokens = thoughts_tokens
            error_usage = (
                LLMCallUsage(
                    task_name=request.task_name,
                    provider="gemini",
                    model=self._model_id,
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

            prompt_feedback = body.get("promptFeedback")
            has_block_reason = isinstance(prompt_feedback, dict) and bool(
                prompt_feedback.get("blockReason")
            )
            candidates = body.get("candidates")
            if isinstance(candidates, list) and not candidates:
                raise NonCircuitBreakingLLMError(
                    provider="gemini",
                    retriable=False,
                    reason="Gemini API response returned empty 'candidates' list",
                    usage=error_usage,
                )
            if (
                not isinstance(candidates, list)
                or not candidates
                or not isinstance(candidates[0], dict)
            ):
                if has_block_reason:
                    raise NonCircuitBreakingLLMError(
                        provider="gemini",
                        retriable=False,
                        reason="Gemini API blocked prompt via promptFeedback",
                        usage=error_usage,
                    )
                raise LLMProviderError(
                    provider="gemini",
                    retriable=False,
                    reason="Gemini API response missing valid 'candidates' list",
                    usage=error_usage,
                )

            finish_reason = candidates[0].get("finishReason")
            is_safety_finish = (
                isinstance(finish_reason, str)
                and finish_reason.strip().upper() in _GEMINI_SAFETY_FINISH_REASONS
            )

            content_obj = candidates[0].get("content")
            parts = content_obj.get("parts") if isinstance(content_obj, dict) else None
            if not isinstance(parts, list):
                if is_safety_finish:
                    raise NonCircuitBreakingLLMError(
                        provider="gemini",
                        retriable=False,
                        reason=f"Gemini API candidate blocked (finishReason={finish_reason})",
                        usage=error_usage,
                    )
                raise LLMProviderError(
                    provider="gemini",
                    retriable=False,
                    reason="Gemini API candidate missing 'content.parts'",
                    usage=error_usage,
                )

            text_segments = [
                part["text"]
                for part in parts
                if isinstance(part, dict)
                and part.get("thought") is not True
                and isinstance(part.get("text"), str)
            ]
            combined_text = "".join(text_segments)
            if not combined_text.strip():
                if is_safety_finish:
                    raise NonCircuitBreakingLLMError(
                        provider="gemini",
                        retriable=False,
                        reason=f"Gemini API returned empty text (finishReason={finish_reason})",
                        usage=error_usage,
                    )
                raise LLMProviderError(
                    provider="gemini",
                    retriable=False,
                    reason="Gemini API returned empty text content",
                    usage=error_usage,
                )

            if request.json_mode or request.json_schema is not None:
                validate_json_response_content(
                    combined_text,
                    provider="gemini",
                    json_mode=request.json_mode,
                    json_schema=request.json_schema,
                    task_name=request.task_name,
                    usage=error_usage,
                )

            return LLMResponse(
                content=combined_text,
                provider="gemini",
                model=self._model_id,
                input_tokens=input_tokens,
                cached_input_tokens=cached_input_tokens,
                output_tokens=output_tokens,
                reasoning_tokens=reasoning_tokens,
                latency_ms=rounded_latency_ms,
                used_fallback_model=False,
            )

        return await execute_bounded_llm_call(
            provider="gemini",
            default_timeout_seconds=self._timeout_seconds,
            circuit_breaker=self._circuit_breaker,
            call_fn=_send,
            operation=request.task_name,
            json_mode=request.json_mode,
            json_schema=request.json_schema,
        )
