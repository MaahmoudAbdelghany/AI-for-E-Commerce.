"""Single-failover model router implementing the LLMClient port."""

import asyncio
import inspect
import logging

from commerce_ai.adapters.llm._resilience import (
    usage_from_response,
    validate_json_response_content,
)
from commerce_ai.domain.errors import LLMProviderError
from commerce_ai.domain.models import LLMRequest, LLMResponse
from commerce_ai.domain.ports import LLMClient
from commerce_ai.domain.resilience import (
    DeadlineBudget,
    bind_deadline_budget,
    get_current_deadline_budget,
    reset_deadline_budget,
)

logger = logging.getLogger(__name__)


async def _maybe_aclose(client: object | None) -> None:
    if client is None:
        return
    aclose = getattr(client, "aclose", None)
    if callable(aclose):
        result = aclose()
        if inspect.isawaitable(result):
            await result


class ModelRouterLLMClient:
    """LLMClient router executing primary first and failing over at most once to fallback."""

    def __init__(
        self,
        primary: LLMClient,
        fallback: LLMClient | None = None,
        *,
        fallback_timeout_seconds: float = 0.8,
    ) -> None:
        self._primary = primary
        self._fallback = fallback
        self._fallback_timeout_seconds = max(0.05, float(fallback_timeout_seconds))

    @property
    def primary(self) -> LLMClient:
        """Return the configured primary LLM client."""
        return self._primary

    @property
    def fallback(self) -> LLMClient | None:
        """Return the optional fallback LLM client."""
        return self._fallback

    async def complete(self, request: LLMRequest) -> LLMResponse:
        """Complete using primary, falling back at most once within remaining DeadlineBudget."""
        try:
            primary_response = await self._primary.complete(request)
            if request.json_mode or request.json_schema is not None:
                validate_json_response_content(
                    primary_response.content,
                    provider=primary_response.provider,
                    json_mode=request.json_mode,
                    json_schema=request.json_schema,
                    task_name=request.task_name,
                    usage=usage_from_response(primary_response, task_name=request.task_name),
                )
            return primary_response
        except LLMProviderError as exc:
            primary_usages = exc.all_usages()
            if self._fallback is None:
                raise
            parent_budget = get_current_deadline_budget()
            if parent_budget is not None:
                fb_timeout = parent_budget.stage_timeout(self._fallback_timeout_seconds)
                if fb_timeout is None:
                    logger.warning(
                        "Primary LLM failed (%s); skipping fallback due to exhausted deadline",
                        exc,
                    )
                    raise
                fb_budget = DeadlineBudget(fb_timeout, clock=parent_budget.clock)
            else:
                fb_timeout = self._fallback_timeout_seconds
                fb_budget = DeadlineBudget(fb_timeout)

            logger.warning(
                "Primary LLM client failed (%s); falling back once within %.2fs budget",
                exc,
                fb_timeout,
            )
            token = bind_deadline_budget(fb_budget)
            try:
                try:
                    fallback_response = await asyncio.wait_for(
                        self._fallback.complete(request),
                        timeout=fb_timeout + 0.05,
                    )
                    if request.json_mode or request.json_schema is not None:
                        validate_json_response_content(
                            fallback_response.content,
                            provider=fallback_response.provider,
                            json_mode=request.json_mode,
                            json_schema=request.json_schema,
                            task_name=request.task_name,
                            usage=usage_from_response(
                                fallback_response,
                                task_name=request.task_name,
                            ),
                        )
                except TimeoutError as fb_exc:
                    raise LLMProviderError(
                        provider="fallback",
                        retriable=True,
                        reason=f"Fallback LLM timed out after {fb_timeout:.2f}s",
                        prior_usage=primary_usages,
                    ) from fb_exc
                except LLMProviderError as fb_exc:
                    fb_usage = (
                        fb_exc.usage.model_copy(update={"used_fallback_model": True})
                        if fb_exc.usage is not None
                        else None
                    )
                    fb_prior = tuple(
                        usage.model_copy(update={"used_fallback_model": True})
                        for usage in fb_exc.prior_usage
                    )
                    combined_prior = (*primary_usages, *fb_prior)
                    if combined_prior or fb_usage is not None:
                        raise LLMProviderError(
                            provider=fb_exc.provider,
                            retriable=fb_exc.retriable,
                            reason=fb_exc.reason,
                            usage=fb_usage,
                            prior_usage=combined_prior,
                        ) from fb_exc
                    raise
            finally:
                reset_deadline_budget(token)
            combined_failed = (*primary_usages, *fallback_response.failed_attempts_usage)
            return fallback_response.model_copy(
                update={
                    "used_fallback_model": True,
                    "failed_attempts_usage": combined_failed,
                }
            )

    async def aclose(self) -> None:
        """Close underlying primary and fallback clients if they expose aclose()."""
        try:
            await _maybe_aclose(self._primary)
        finally:
            await _maybe_aclose(self._fallback)
