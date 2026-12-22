"""Domain and infrastructure boundary exception hierarchy."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from commerce_ai.domain.models import LLMCallUsage


class DomainError(Exception):
    """Base exception for all pure marketplace domain errors."""


class OfferValidationError(DomainError, ValueError):
    """Raised when an offer violates price, currency, or regional store URL rules."""


class CatalogProviderError(DomainError):
    """Raised when an upstream catalog provider fails during offer retrieval."""

    def __init__(
        self,
        provider: str,
        retriable: bool,
        reason: str,
        *,
        billable_credits: int = 0,
    ) -> None:
        self.provider = provider
        self.retriable = retriable
        self.reason = reason
        self.billable_credits = max(0, billable_credits)
        super().__init__(f"[{provider}] (retriable={retriable}): {reason}")


class CacheStoreError(DomainError):
    """Raised when a cache backend encounters a connection or serialization failure."""


class LLMProviderError(DomainError):
    """Raised when an upstream LLM provider call fails or returns invalid output."""

    def __init__(
        self,
        provider: str,
        retriable: bool,
        reason: str,
        *,
        usage: LLMCallUsage | None = None,
        prior_usage: tuple[LLMCallUsage, ...] = (),
    ) -> None:
        self.provider = provider
        self.retriable = retriable
        self.reason = reason
        self.usage = usage
        self.prior_usage: tuple[LLMCallUsage, ...] = tuple(prior_usage)
        super().__init__(f"[{provider}] (retriable={retriable}): {reason}")

    def all_usages(self) -> tuple[LLMCallUsage, ...]:
        """Return all billed LLMCallUsage entries across failed attempts in attempt order."""
        if self.usage is not None:
            return (*self.prior_usage, self.usage)
        return self.prior_usage


class SessionStoreError(DomainError):
    """Raised when a session persistence backend encounters an initialization or I/O failure."""


class DistributedLockError(DomainError):
    """Raised when a distributed lock backend fails during acquire, release, or cleanup."""
