"""Honest catalog provider factory honoring AppSettings.catalog_mode without silent fallback."""

import httpx

from commerce_ai.adapters.catalog.cached_provider import CachedCatalogProvider
from commerce_ai.adapters.catalog.seed_provider import SeedCatalogProvider
from commerce_ai.adapters.catalog.serper_provider import SerperShoppingProvider
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.errors import CatalogProviderError
from commerce_ai.domain.ports import CacheStore, CatalogProvider, DistributedLock
from commerce_ai.domain.resilience import CircuitBreakerRegistry


def create_catalog_provider(
    settings: AppSettings,
    *,
    cache: CacheStore | None = None,
    http_client: httpx.AsyncClient | None = None,
    circuit_breakers: CircuitBreakerRegistry | None = None,
    distributed_lock: DistributedLock | None = None,
) -> CatalogProvider:
    """Resolve SeedCatalogProvider or SerperShoppingProvider and optionally wrap with cache."""
    api_key = settings.serper_api_key
    has_api_key = api_key is not None and bool(api_key.get_secret_value().strip())
    serper_breaker = circuit_breakers.get("serper") if circuit_breakers is not None else None

    serper_num_results = settings.serper_num_results

    provider: CatalogProvider
    if settings.catalog_mode == "seed":
        provider = SeedCatalogProvider()
    elif settings.catalog_mode == "serper":
        if not has_api_key or api_key is None:
            raise CatalogProviderError(
                provider="serper",
                retriable=False,
                reason="SERPER_API_KEY is required when catalog_mode is 'serper'",
            )
        provider = SerperShoppingProvider(
            api_key=api_key,
            timeout_seconds=settings.serper_timeout_seconds,
            max_retries=settings.serper_max_retries,
            num_results=serper_num_results,
            circuit_breaker=serper_breaker,
            client=http_client,
        )
    elif settings.catalog_mode == "auto":
        if has_api_key and api_key is not None:
            provider = SerperShoppingProvider(
                api_key=api_key,
                timeout_seconds=settings.serper_timeout_seconds,
                max_retries=settings.serper_max_retries,
                num_results=serper_num_results,
                circuit_breaker=serper_breaker,
                client=http_client,
            )
        else:
            provider = SeedCatalogProvider()
    else:
        raise CatalogProviderError(
            provider="catalog",
            retriable=False,
            reason=f"Unsupported catalog_mode: {settings.catalog_mode!r}",
        )

    if cache is not None:
        raw_reserve = getattr(settings, "distributed_lock_waiter_reserve_seconds", None)
        if isinstance(raw_reserve, (int, float)) and raw_reserve > 0.0:
            waiter_fetch_reserve_seconds = float(raw_reserve)
        else:
            # Decouple waiter poll reserve from larger Serper timeouts (e.g. 2.2s) so
            # waiters retain an adequate coalescing poll window inside request_deadline_seconds.
            waiter_fetch_reserve_seconds = min(float(settings.serper_timeout_seconds), 1.2)
        # Bound upstream fetch + fast-fail retry cleanly so full-timeout attempts do not fire
        # wasted background retries, while fast failures (e.g. quick 503) retain a full retry.
        upstream_fetch_timeout_seconds = min(
            float(settings.request_deadline_seconds),
            float(settings.serper_timeout_seconds) + 0.14,
        )
        return CachedCatalogProvider(
            provider=provider,
            cache=cache,
            ttl_seconds=settings.effective_cache_ttl_seconds,
            catalog_version=settings.catalog_version,
            distributed_lock=distributed_lock,
            lock_ttl_ms=settings.distributed_lock_ttl_ms,
            lock_poll_interval_ms=settings.distributed_lock_poll_interval_ms,
            lock_operation_timeout_seconds=settings.distributed_lock_operation_timeout_seconds,
            lock_key_prefix=settings.distributed_lock_key_prefix,
            waiter_fetch_reserve_seconds=waiter_fetch_reserve_seconds,
            fetch_budget_seconds=float(settings.request_deadline_seconds),
            upstream_fetch_timeout_seconds=upstream_fetch_timeout_seconds,
        )
    return provider
