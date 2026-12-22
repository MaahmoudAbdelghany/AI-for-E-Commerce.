"""Offline MockTransport unit & error tests for SerperShoppingProvider and catalog factory."""

import json
import logging
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest
from pydantic import SecretStr

from commerce_ai.adapters.cache.memory import InMemoryTTLCache
from commerce_ai.adapters.catalog import serper_provider as serper_module
from commerce_ai.adapters.catalog.cached_provider import CachedCatalogProvider
from commerce_ai.adapters.catalog.factory import create_catalog_provider
from commerce_ai.adapters.catalog.seed_provider import SeedCatalogProvider
from commerce_ai.adapters.catalog.serper_provider import (
    SERPER_SHOPPING_URL,
    SerperShoppingProvider,
)
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.errors import CatalogProviderError
from commerce_ai.domain.models import (
    CatalogSourceMode,
    CountryCode,
    CurrencyCode,
    SearchIntent,
    StoreFilter,
    StoreId,
)
from commerce_ai.domain.ports import CatalogProvider
from commerce_ai.domain.resilience import (
    CircuitBreaker,
    CircuitBreakerRegistry,
    DeadlineBudget,
    bind_deadline_budget,
    reset_deadline_budget,
)


async def test_serper_sends_single_configured_shopping_request() -> None:
    """T1.7 / F-57 / F-95 — Serper sends 1 POST /shopping with num=10 & regional store target."""
    cases = [
        (
            CountryCode.EG,
            "ar",
            StoreFilter.BOTH,
            "سماعة بلوتوث",
            "eg",
            "سماعة بلوتوث (noon OR amazon.eg)",
        ),
        (CountryCode.SA, "en", StoreFilter.NOON, "Anker earbuds", "sa", "Anker earbuds noon"),
        (CountryCode.AE, "en", StoreFilter.AMAZON, "iPhone 15", "ae", "iPhone 15 amazon.ae"),
    ]
    configured_timeout = 1.5

    for country, language, store_filter, query, expected_gl, expected_q in cases:
        captured: list[httpx.Request] = []

        def handler(
            request: httpx.Request,
            *,
            sink: list[httpx.Request] = captured,
        ) -> httpx.Response:
            sink.append(request)
            return httpx.Response(200, json={"shopping": []})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = SerperShoppingProvider(
                api_key=SecretStr("test-serper-key"),
                timeout_seconds=configured_timeout,
                client=client,
            )
            assert isinstance(provider, CatalogProvider)
            assert provider._num_results == 10
            intent = SearchIntent(
                query=query,
                country=country,
                store=store_filter,
                language=language,  # type: ignore[arg-type]
            )
            result = await provider.search_offers(intent)

        assert result.source_mode == CatalogSourceMode.LIVE
        assert result.cache_hit is False
        assert result.billable_credits == 1
        assert len(captured) == 1

        req = captured[0]
        assert req.method == "POST"
        assert str(req.url) == SERPER_SHOPPING_URL
        assert req.headers["x-api-key"] == "test-serper-key"
        assert req.extensions["timeout"]["read"] == configured_timeout
        assert req.extensions["timeout"]["connect"] == configured_timeout

        body = json.loads(req.content.decode("utf-8"))
        assert body == {
            "q": expected_q,
            "gl": expected_gl,
            "hl": language,
            "num": 10,
        }


async def test_serper_parses_official_and_attributed_google_shopping_offers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T1.8 — Serper parses official regional URLs & attributed Google Shopping links."""
    validation_calls: list[tuple[str, CountryCode, StoreId, str | None, bool]] = []
    real_validator = serper_module.validate_regional_offer_url

    def spy_validator(
        url: str,
        *,
        country: CountryCode,
        store: StoreId,
        merchant_attribution: str | None = None,
        local_currency_verified: bool = False,
    ) -> str:
        validation_calls.append(
            (url, country, store, merchant_attribution, local_currency_verified)
        )
        return real_validator(
            url,
            country=country,
            store=store,
            merchant_attribution=merchant_attribution,
            local_currency_verified=local_currency_verified,
        )

    monkeypatch.setattr(serper_module, "validate_regional_offer_url", spy_validator)

    payload = {
        "shopping": [
            {
                "title": "Anker Soundcore Liberty 4 NC",
                "source": "Amazon.eg",
                "link": "https://www.amazon.eg/dp/B0C1234567",
                "price": "EGP 3,499.00",
                "rating": 4.7,
                "ratingCount": 420,
                "imageUrl": "https://m.media-amazon.com/images/I/example.jpg",
                "productId": "eg-amz-1",
            },
            {
                "title": "سماعة بلوتوث أنكر ساوندكور",
                "source": "noon.com",
                "link": "https://www.noon.com/egypt-ar/anker-earbuds/N123/p/",
                "price": "٣٬٢٩٩٫٥٠ ج.م",
                "rating": 4.6,
                "ratingCount": "1,150",
                "imageUrl": "https://f.nooncdn.com/p/example.jpg",
                "productId": "eg-noon-1",
            },
            {
                "title": "Anker Soundcore R50i",
                "source": "Amazon.eg",
                "link": "https://www.google.com/shopping/product/123456",
                "price": "1,199 EGP",
                "rating": 4.5,
                "ratingCount": 210,
            },
            {
                "title": "Anker Soundcore Space A40",
                "source": "Noon Egypt",
                "link": "https://www.google.com.eg/shopping/product/654321",
                "price": "3650.256",
                "rating": None,
                "productId": "dup-1",
            },
            {
                "title": "Anker Soundcore Duplicate ID",
                "source": "Amazon.eg",
                "link": "https://www.amazon.eg/dp/B0DUPID001",
                "price": 1999,
                "rating": 5.5,
                "productId": "dup-1",
            },
            {
                "title": "Anker Soundcore Decimal Price",
                "source": "Amazon.eg",
                "link": "https://www.amazon.eg/dp/B0DEC00001",
                "price": 199.5,
                "rating": -1.0,
            },
        ]
    }

    transport = httpx.MockTransport(lambda _req: httpx.Response(200, json=payload))
    async with httpx.AsyncClient(transport=transport) as client:
        provider = SerperShoppingProvider(api_key=SecretStr("key-123"), client=client)
        result = await provider.search_offers(
            SearchIntent(query="Anker earbuds", country=CountryCode.EG)
        )

    assert result.source_mode == CatalogSourceMode.LIVE
    assert result.cache_hit is False
    assert len(result.offers) == 6
    assert len(validation_calls) == 6

    assert result.offers[0].store == StoreId.AMAZON
    assert result.offers[0].currency == CurrencyCode.EGP
    assert result.offers[0].price == Decimal("3499.00")
    assert result.offers[0].rating == 4.7
    assert result.offers[0].review_count == 420

    assert result.offers[1].store == StoreId.NOON
    assert result.offers[1].price == Decimal("3299.50")
    assert result.offers[1].review_count == 1150

    assert result.offers[2].store == StoreId.AMAZON
    assert str(result.offers[2].url) == "https://www.google.com/shopping/product/123456"
    assert result.offers[2].price == Decimal("1199.00")

    assert result.offers[3].store == StoreId.NOON
    assert result.offers[3].offer_id == "serper-noon-dup-1"
    assert result.offers[3].price == Decimal("3650.26")
    assert result.offers[3].rating is None
    assert result.offers[3].review_count == 0

    assert result.offers[4].offer_id == "serper-amazon-dup-1"
    assert result.offers[4].price == Decimal("1999.00")
    assert result.offers[4].rating is None

    assert result.offers[5].price == Decimal("199.50")
    assert result.offers[5].rating is None

    # Duplicate same-store productId gets -2 suffix and Arabic SAR text parses cleanly.
    sa_payload = {
        "shopping": [
            {
                "title": "Anker SA First",
                "source": "Amazon.sa",
                "link": "https://www.amazon.sa/dp/B0SAR1",
                "price": "199 ر.س",
                "productId": "same-1",
            },
            {
                "title": "Anker SA Second",
                "source": "Amazon.sa",
                "link": "https://www.amazon.sa/dp/B0SAR2",
                "price": "SAR 250",
                "productId": "same-1",
            },
        ]
    }
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _req: httpx.Response(200, json=sa_payload))
    ) as client:
        sa_provider = SerperShoppingProvider(api_key=SecretStr("key-123"), client=client)
        sa_res = await sa_provider.search_offers(
            SearchIntent(query="Anker", country=CountryCode.SA)
        )
    assert [o.offer_id for o in sa_res.offers] == [
        "serper-amazon-same-1",
        "serper-amazon-same-1-2",
    ]
    assert sa_res.offers[0].price == Decimal("199.00")


async def test_serper_filters_out_cross_country_and_third_party_offers() -> None:
    """T1.9 — Serper rejects cross-country, non-HTTPS, unattributed, and third-party items."""
    payload = {
        "shopping": [
            {
                "title": "Valid Amazon Egypt Offer",
                "source": "Amazon.eg",
                "link": "https://www.amazon.eg/dp/B0VALID1",
                "price": "EGP 2,500.00",
                "rating": 4.7,
                "ratingCount": 150,
            },
            {
                "title": "Valid Noon Egypt via Google Shopping",
                "source": "Noon Egypt",
                "link": "https://www.google.com.eg/shopping/product/99901",
                "price": "EGP 2,400.00",
            },
            {
                "title": "US Amazon Cross-Country Offer",
                "source": "Amazon.com",
                "link": "https://www.amazon.com/dp/B0US123",
                "price": "EGP 2,100.00",
            },
            {
                "title": "Saudi Amazon Wrong Country Offer",
                "source": "Amazon.sa",
                "link": "https://www.amazon.sa/dp/B0SA123",
                "price": "EGP 2,100.00",
            },
            {
                "title": "Insecure HTTP Amazon Egypt Offer",
                "source": "Amazon.eg",
                "link": "http://www.amazon.eg/dp/B0HTTP",
                "price": "EGP 2,100.00",
            },
            {
                "title": "Unattributed Google Shopping Link",
                "source": "",
                "link": "https://www.google.com/shopping/product/11111",
                "price": "EGP 2,100.00",
            },
            {
                "title": "Third-Party B.TECH on Google Shopping",
                "source": "B.TECH",
                "link": "https://www.google.com/shopping/product/22222",
                "price": "EGP 2,100.00",
            },
            {
                "title": "Foreign Amazon.com on Google Shopping",
                "source": "Amazon.com",
                "link": "https://www.google.com/shopping/product/33333",
                "price": "EGP 2,100.00",
            },
            {
                "title": "Third-Party Jumia Direct URL",
                "source": "Jumia",
                "link": "https://www.jumia.com.eg/product/123",
                "price": "EGP 2,100.00",
            },
            {
                "title": "Foreign USD Symbol Price on Amazon Egypt Google Link",
                "source": "Amazon.eg",
                "link": "https://www.google.com/shopping/product/44444",
                "price": "$199.99",
            },
            {
                "title": "Foreign USD Code Price on Amazon Egypt Google Link",
                "source": "Amazon.eg",
                "link": "https://www.google.com/shopping/product/55555",
                "price": "USD 199.99",
            },
            {
                "title": "Ambiguous Price Range on Amazon Egypt",
                "source": "Amazon.eg",
                "link": "https://www.amazon.eg/dp/B0RANGE",
                "price": "EGP 100 - 200",
            },
        ]
    }

    transport = httpx.MockTransport(lambda _req: httpx.Response(200, json=payload))
    async with httpx.AsyncClient(transport=transport) as client:
        provider = SerperShoppingProvider(api_key=SecretStr("key-123"), client=client)
        both_res = await provider.search_offers(
            SearchIntent(query="earbuds", country=CountryCode.EG, store=StoreFilter.BOTH)
        )
        noon_only = await provider.search_offers(
            SearchIntent(query="earbuds", country=CountryCode.EG, store=StoreFilter.NOON)
        )
        amazon_only = await provider.search_offers(
            SearchIntent(query="earbuds", country=CountryCode.EG, store=StoreFilter.AMAZON)
        )

    assert [o.title for o in both_res.offers] == [
        "Valid Amazon Egypt Offer",
        "Valid Noon Egypt via Google Shopping",
    ]
    assert [o.title for o in noon_only.offers] == ["Valid Noon Egypt via Google Shopping"]
    assert [o.title for o in amazon_only.offers] == ["Valid Amazon Egypt Offer"]


async def _noop_sleep(_seconds: float) -> None:
    return None


async def test_serper_timeout_raises_retriable_error_without_seed_fallback() -> None:
    """T3.1 — Request timeout raises retriable CatalogProviderError with zero seed fallback."""

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("read timed out at 2.0s", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(timeout_handler)) as client:
        provider = SerperShoppingProvider(
            api_key=SecretStr("key-123"),
            timeout_seconds=2.0,
            client=client,
            sleep=_noop_sleep,
        )
        with pytest.raises(CatalogProviderError) as exc_info:
            await provider.search_offers(SearchIntent(query="Anker", country=CountryCode.EG))

    assert exc_info.value.provider == "serper"
    assert exc_info.value.retriable is True
    assert "timed out" in exc_info.value.reason.lower()


async def test_serper_http_and_schema_errors_raise_typed_error() -> None:
    """T3.2 — Non-2xx statuses and malformed JSON/schemas raise accurate CatalogProviderError."""
    error_cases: list[tuple[httpx.Response, bool]] = [
        (httpx.Response(401, json={"message": "Unauthorized"}), False),
        (httpx.Response(403, json={"message": "Forbidden"}), False),
        (httpx.Response(400, json={"message": "Bad Request"}), False),
        (httpx.Response(404, json={"message": "Not Found"}), False),
        (httpx.Response(429, json={"message": "Rate limit"}), True),
        (httpx.Response(500, json={"message": "Internal error"}), True),
        (httpx.Response(503, json={"message": "Service unavailable"}), True),
        (httpx.Response(200, content=b"{invalid-json"), False),
        (httpx.Response(200, json=["not", "an", "object"]), False),
        (httpx.Response(200, json={"searchParameters": {}}), False),
        (httpx.Response(200, json={"shopping": {"not": "a-list"}}), False),
    ]

    for fake_response, expected_retriable in error_cases:
        transport = httpx.MockTransport(lambda _req, resp=fake_response: resp)
        async with httpx.AsyncClient(transport=transport) as client:
            provider = SerperShoppingProvider(
                api_key=SecretStr("key-123"),
                client=client,
                sleep=_noop_sleep,
            )
            with pytest.raises(CatalogProviderError) as exc_info:
                await provider.search_offers(SearchIntent(query="iPhone", country=CountryCode.SA))
        assert exc_info.value.provider == "serper"
        assert exc_info.value.retriable is expected_retriable


async def test_serper_never_logs_or_leaks_api_key(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """T3.3 — SERPER_API_KEY never leaks in raised errors or logs."""
    secret = "serper-secret-test-999"

    def failing_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(
            f"connection failed with X-API-KEY={secret}",
            request=request,
        )

    with caplog.at_level(logging.DEBUG):
        async with httpx.AsyncClient(transport=httpx.MockTransport(failing_handler)) as client:
            provider = SerperShoppingProvider(
                api_key=SecretStr(secret),
                client=client,
                sleep=_noop_sleep,
            )
            with pytest.raises(CatalogProviderError) as exc_info:
                await provider.search_offers(SearchIntent(query="laptop", country=CountryCode.AE))

    assert exc_info.value.retriable is True
    assert secret not in exc_info.value.reason
    assert secret not in str(exc_info.value)
    assert secret not in caplog.text

    def decoding_error_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.DecodingError(
            f"failed to decode response body (X-API-KEY={secret})",
            request=request,
        )

    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(decoding_error_handler)
        ) as client:
            provider = SerperShoppingProvider(api_key=SecretStr(secret), client=client)
            with pytest.raises(CatalogProviderError) as dec_exc:
                await provider.search_offers(SearchIntent(query="laptop", country=CountryCode.AE))

    assert dec_exc.value.provider == "serper"
    assert dec_exc.value.retriable is False
    assert secret not in dec_exc.value.reason
    assert secret not in caplog.text


async def test_serper_skips_malformed_items_and_handles_empty_results() -> None:
    """T3.4 — Invalid Serper entries are skipped cleanly and empty lists return empty LIVE."""
    mixed_payload = {
        "shopping": [
            "not-a-dict",
            {
                "title": "Missing URL Item",
                "source": "Amazon.ae",
                "price": "AED 199.00",
            },
            {
                "title": "Invalid N/A Price",
                "source": "Amazon.ae",
                "link": "https://www.amazon.ae/dp/B0NA",
                "price": "N/A",
            },
            {
                "title": "   ",
                "source": "Amazon.ae",
                "link": "https://www.amazon.ae/dp/B0BLANK",
                "price": "AED 199.00",
            },
            {
                "title": "Malformed IPv6 URL Item",
                "source": "Amazon.ae",
                "link": "https://[::1/bad",
                "price": "AED 199.00",
            },
            {
                "title": "Valid UAE Offer with Insecure Thumbnail Stripped",
                "source": "Amazon.ae",
                "link": "https://www.amazon.ae/dp/B0GOOD1",
                "price": "AED 499.00",
                "imageUrl": "http://insecure.example.com/img.jpg",
            },
            {
                "title": "Valid UAE Offer with Malformed IPv6 Thumbnail Stripped",
                "source": "Amazon.ae",
                "link": "https://www.amazon.ae/dp/B0GOOD2",
                "price": "AED 599.00",
                "imageUrl": "https://[::1/bad",
            },
        ]
    }

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _req: httpx.Response(200, json=mixed_payload))
    ) as client:
        provider = SerperShoppingProvider(api_key=SecretStr("key-123"), client=client)
        mixed_res = await provider.search_offers(
            SearchIntent(query="air fryer", country=CountryCode.AE)
        )

    assert mixed_res.source_mode == CatalogSourceMode.LIVE
    assert mixed_res.cache_hit is False
    assert len(mixed_res.offers) == 2
    assert mixed_res.offers[0].title == "Valid UAE Offer with Insecure Thumbnail Stripped"
    assert mixed_res.offers[0].image_url is None
    assert mixed_res.offers[1].title == "Valid UAE Offer with Malformed IPv6 Thumbnail Stripped"
    assert mixed_res.offers[1].image_url is None

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _req: httpx.Response(200, json={"shopping": []}))
    ) as client:
        provider = SerperShoppingProvider(api_key=SecretStr("key-123"), client=client)
        empty_res = await provider.search_offers(
            SearchIntent(query="air fryer", country=CountryCode.AE)
        )

    assert empty_res.offers == []
    assert empty_res.source_mode == CatalogSourceMode.LIVE
    assert empty_res.cache_hit is False


def test_catalog_factory_mode_resolution() -> None:
    """T1.10 — Catalog factory deterministically resolves Seed vs Serper based on catalog_mode."""
    seed_with_key = AppSettings(
        _env_file=None,
        catalog_mode="seed",
        serper_api_key=SecretStr("live-key"),
    )
    assert isinstance(create_catalog_provider(seed_with_key), SeedCatalogProvider)

    auto_without_key = AppSettings(_env_file=None, catalog_mode="auto", serper_api_key=None)
    assert isinstance(create_catalog_provider(auto_without_key), SeedCatalogProvider)

    auto_with_key = AppSettings(
        _env_file=None,
        catalog_mode="auto",
        serper_api_key=SecretStr("live-key"),
    )
    assert isinstance(create_catalog_provider(auto_with_key), SerperShoppingProvider)

    serper_with_key = AppSettings(
        _env_file=None,
        catalog_mode="serper",
        serper_api_key=SecretStr("live-key"),
    )
    assert isinstance(create_catalog_provider(serper_with_key), SerperShoppingProvider)

    wrapped = create_catalog_provider(auto_without_key, cache=InMemoryTTLCache())
    assert isinstance(wrapped, CachedCatalogProvider)


def test_catalog_factory_serper_mode_requires_api_key() -> None:
    """T3.10 — Explicit catalog_mode='serper' without key raises non-retriable error."""
    for bad_key in (None, SecretStr(""), SecretStr("   ")):
        settings = AppSettings(_env_file=None, catalog_mode="serper", serper_api_key=bad_key)
        with pytest.raises(CatalogProviderError) as exc_info:
            create_catalog_provider(settings)
        assert exc_info.value.provider == "serper"
        assert exc_info.value.retriable is False


class _SerperClock:
    def __init__(self, start: float = 50.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


async def test_serper_single_in_budget_retry_breaker_and_non_retriable() -> None:
    """T1.9, T3.3, T3.4 — Single in-budget retry, 0 retries on 4xx/half-open, open breaker skip."""
    clock = _SerperClock()
    intent = SearchIntent(query="Anker earbuds", country=CountryCode.EG)

    # 1. Closed breaker + budget available -> 1 retry on 503 succeeds (2 HTTP calls total)
    attempts = 0

    def flaky_once_handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            clock.advance(0.4)
            return httpx.Response(503, json={"message": "temporary"})
        return httpx.Response(200, json={"shopping": []})

    breaker = CircuitBreaker("serper", consecutive_failures=2, open_seconds=30.0, clock=clock)
    async with httpx.AsyncClient(transport=httpx.MockTransport(flaky_once_handler)) as client:
        provider = SerperShoppingProvider(
            api_key=SecretStr("key-123"),
            timeout_seconds=1.0,
            max_retries=1,
            circuit_breaker=breaker,
            client=client,
            sleep=_noop_sleep,
        )
        budget = DeadlineBudget(3.0, clock=clock)
        token = bind_deadline_budget(budget)
        try:
            res = await provider.search_offers(intent)
        finally:
            reset_deadline_budget(token)
        assert res.source_mode == CatalogSourceMode.LIVE
        assert attempts == 2
        assert breaker.snapshot() == "closed"

    # 2. Non-retriable 401 -> 0 retries (strictly 1 HTTP call) (T3.4)
    non_retriable_calls = 0

    def unauthorized_handler(request: httpx.Request) -> httpx.Response:
        nonlocal non_retriable_calls
        non_retriable_calls += 1
        return httpx.Response(401, json={"message": "Unauthorized"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(unauthorized_handler)) as client:
        provider_401 = SerperShoppingProvider(
            api_key=SecretStr("key-123"),
            max_retries=1,
            client=client,
        )
        with pytest.raises(CatalogProviderError) as exc_401:
            await provider_401.search_offers(intent)
        assert exc_401.value.retriable is False
        assert non_retriable_calls == 1

    # 3. Exhausted budget (< 0.15s) skips retry cleanly (T3.3)
    low_budget_calls = 0

    def timeout_with_low_budget(request: httpx.Request) -> httpx.Response:
        nonlocal low_budget_calls
        low_budget_calls += 1
        clock.advance(2.9)
        return httpx.Response(503, json={"message": "unavailable"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(timeout_with_low_budget)) as client:
        provider_low = SerperShoppingProvider(
            api_key=SecretStr("key-123"),
            timeout_seconds=1.0,
            max_retries=1,
            circuit_breaker=breaker,
            client=client,
        )
        budget_low = DeadlineBudget(3.0, clock=clock)
        tok_low = bind_deadline_budget(budget_low)
        try:
            with pytest.raises(CatalogProviderError):
                await provider_low.search_offers(intent)
        finally:
            reset_deadline_budget(tok_low)
        assert low_budget_calls == 1
        assert breaker.snapshot() == "closed"  # 1 failure < consecutive_failures=2

    # 4. Trip breaker open -> next call makes 0 HTTP calls; after 30s half-open allows 1 probe
    always_503_calls = 0

    def always_503(request: httpx.Request) -> httpx.Response:
        nonlocal always_503_calls
        always_503_calls += 1
        return httpx.Response(503, json={"message": "down"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(always_503)) as client:
        provider_trip = SerperShoppingProvider(
            api_key=SecretStr("key-123"),
            max_retries=1,
            circuit_breaker=breaker,
            client=client,
            sleep=_noop_sleep,
        )
        with pytest.raises(CatalogProviderError):
            await provider_trip.search_offers(intent)
        assert breaker.snapshot() == "open"
        calls_when_opened = always_503_calls

        # Breaker open -> 0 HTTP calls
        with pytest.raises(CatalogProviderError, match="circuit breaker is open"):
            await provider_trip.search_offers(intent)
        assert always_503_calls == calls_when_opened

        # Advance 30s -> half-open probe suppresses retries (strictly 1 HTTP call)
        clock.advance(30.0)
        with pytest.raises(CatalogProviderError):
            await provider_trip.search_offers(intent)
        assert always_503_calls == calls_when_opened + 1
        assert breaker.snapshot() == "open"

    # Factory wires serper CircuitBreaker from registry
    registry = CircuitBreakerRegistry.from_settings(AppSettings(_env_file=None))
    wired = create_catalog_provider(
        AppSettings(_env_file=None, catalog_mode="serper", serper_api_key=SecretStr("live-k")),
        circuit_breakers=registry,
    )
    assert isinstance(wired, SerperShoppingProvider)
    assert wired._circuit_breaker is registry.get("serper")


async def test_serper_provider_stamps_utc_fetched_at_on_receipt() -> None:
    """T1.4 — SerperShoppingProvider stamps UTC fetched_at on all parsed offers."""
    fixed_ts = datetime(2026, 6, 1, 15, 45, tzinfo=UTC)

    def ok_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "shopping": [
                    {
                        "title": "Anker Soundcore Liberty 4 NC",
                        "source": "Amazon.eg",
                        "link": "https://www.amazon.eg/dp/B099TEST1",
                        "price": "EGP 2,499.00",
                        "rating": 4.8,
                        "ratingCount": 410,
                        "productId": "eg-1",
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)) as client:
        provider = SerperShoppingProvider(
            api_key=SecretStr("key-123"),
            client=client,
            clock=lambda: fixed_ts,
        )
        res = await provider.search_offers(
            SearchIntent(query="Anker earbuds", country=CountryCode.EG)
        )
    assert len(res.offers) == 1
    assert res.offers[0].fetched_at == fixed_ts
    assert res.offers[0].fetched_at is not None and res.offers[0].fetched_at.tzinfo == UTC


async def test_serper_credits_parsing_num_results_and_retry_failure_accumulation() -> None:
    """F-08, F-57 — Serper meters response credits, configurable num_results, retries, failures."""
    intent = SearchIntent(query="Anker earbuds", country=CountryCode.EG)

    # 1. Configurable num_results + exact response credits (2, 1, missing/invalid -> 1).
    captured_nums: list[int] = []
    credit_responses: list[dict[str, object]] = [
        {"shopping": [], "credits": 2},
        {"shopping": [], "credits": 1},
        {"shopping": []},
        {"shopping": [], "credits": 0},
        {"shopping": [], "credits": True},
        {"shopping": [], "credits": "2"},
    ]
    resp_iter = iter(credit_responses)

    def credits_handler(request: httpx.Request) -> httpx.Response:
        captured_nums.append(json.loads(request.content.decode("utf-8"))["num"])
        return httpx.Response(200, json=next(resp_iter))

    async with httpx.AsyncClient(transport=httpx.MockTransport(credits_handler)) as client:
        p10 = SerperShoppingProvider(api_key=SecretStr("k"), num_results=10, client=client)
        r_two = await p10.search_offers(intent)
        assert r_two.billable_credits == 2

        p40 = SerperShoppingProvider(api_key=SecretStr("k"), num_results=40, client=client)
        r_one = await p40.search_offers(intent)
        assert r_one.billable_credits == 1

        for _ in range(4):
            fallback_res = await p40.search_offers(intent)
            assert fallback_res.billable_credits == 1

    assert captured_nums[0] == 10
    assert captured_nums[1] == 40

    with pytest.raises(CatalogProviderError):
        SerperShoppingProvider(api_key=SecretStr("k"), num_results=0)

    # Factory forwards getattr(settings, "serper_num_results", 20).
    class _SettingsWithNum:
        catalog_mode = "serper"
        serper_api_key = SecretStr("k")
        serper_timeout_seconds = 1.0
        serper_max_retries = 1
        serper_num_results = 15

    wired_custom = create_catalog_provider(_SettingsWithNum())  # type: ignore[arg-type]
    assert isinstance(wired_custom, SerperShoppingProvider)
    assert wired_custom._num_results == 15

    # 2. Retry success accumulates credits across attempts: 503 (1) + 200 credits=2 (2) -> 3.
    retry_attempts = 0

    def retry_ok_handler(_req: httpx.Request) -> httpx.Response:
        nonlocal retry_attempts
        retry_attempts += 1
        if retry_attempts == 1:
            return httpx.Response(503, json={"message": "temporary"})
        return httpx.Response(200, json={"shopping": [], "credits": 2})

    async with httpx.AsyncClient(transport=httpx.MockTransport(retry_ok_handler)) as client:
        provider_retry = SerperShoppingProvider(
            api_key=SecretStr("k"),
            max_retries=1,
            client=client,
            sleep=_noop_sleep,
        )
        retry_res = await provider_retry.search_offers(intent)
        assert retry_attempts == 2
        assert retry_res.billable_credits == 3

    # 3. Total failure after retry accumulates billable_credits onto CatalogProviderError.
    def always_503(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"message": "down"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(always_503)) as client:
        provider_503 = SerperShoppingProvider(
            api_key=SecretStr("k"),
            max_retries=1,
            client=client,
            sleep=_noop_sleep,
        )
        with pytest.raises(CatalogProviderError) as fail_503:
            await provider_503.search_offers(intent)
        assert fail_503.value.billable_credits == 2

    def always_timeout(req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout", request=req)

    async with httpx.AsyncClient(transport=httpx.MockTransport(always_timeout)) as client:
        provider_to = SerperShoppingProvider(
            api_key=SecretStr("k"),
            max_retries=1,
            client=client,
            sleep=_noop_sleep,
        )
        with pytest.raises(CatalogProviderError) as fail_to:
            await provider_to.search_offers(intent)
        assert fail_to.value.billable_credits == 2

    # 4. HTTP 200 malformed JSON -> 1 credit; missing shopping with credits=2 -> 2 credits.
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, content=b"{bad"))
    ) as client:
        provider_bad_json = SerperShoppingProvider(api_key=SecretStr("k"), client=client)
        with pytest.raises(CatalogProviderError) as bad_json_exc:
            await provider_bad_json.search_offers(intent)
        assert bad_json_exc.value.billable_credits == 1

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"credits": 2}))
    ) as client:
        provider_bad_shape = SerperShoppingProvider(api_key=SecretStr("k"), client=client)
        with pytest.raises(CatalogProviderError) as bad_shape_exc:
            await provider_bad_shape.search_offers(intent)
        assert bad_shape_exc.value.billable_credits == 2

    # 5. Auth failure (401) and open breaker incur 0 billable_credits.
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(401, json={"message": "no"}))
    ) as client:
        provider_401 = SerperShoppingProvider(api_key=SecretStr("k"), client=client)
        with pytest.raises(CatalogProviderError) as exc_401:
            await provider_401.search_offers(intent)
        assert exc_401.value.billable_credits == 0

    open_breaker = CircuitBreaker("serper", consecutive_failures=1, open_seconds=30.0)
    open_breaker.record_failure()
    provider_open = SerperShoppingProvider(
        api_key=SecretStr("k"),
        circuit_breaker=open_breaker,
    )
    with pytest.raises(CatalogProviderError) as exc_open:
        await provider_open.search_offers(intent)
    assert exc_open.value.billable_credits == 0


async def test_f95_query_cleaning_regional_targeting_and_dedupe() -> None:
    """F-95 / F-57 — Strips bilingual budget phrases, targets regional stores, keeps num=10."""
    from commerce_ai.config.markets import MARKET_REGISTRY

    provider = SerperShoppingProvider(api_key=SecretStr("test-key"))
    assert provider._num_results == 10

    cases = [
        (
            SearchIntent(
                query="سماعات بلوتوث اقل من 2000 جنيه",
                country=CountryCode.EG,
                store=StoreFilter.BOTH,
                language="ar",
            ),
            "سماعات بلوتوث (noon OR amazon.eg)",
        ),
        (
            SearchIntent(
                query="laptop under 3000 SAR",
                country=CountryCode.SA,
                store=StoreFilter.BOTH,
                language="en",
            ),
            "laptop (noon OR amazon.sa)",
        ),
        (
            SearchIntent(
                query="smartwatch under 1000 AED",
                country=CountryCode.AE,
                store=StoreFilter.BOTH,
                language="en",
            ),
            "smartwatch (noon OR amazon.ae)",
        ),
        (
            SearchIntent(
                query="شاشة ألعاب تحت ١٥٠٠ ريال",
                country=CountryCode.SA,
                store=StoreFilter.BOTH,
                language="ar",
            ),
            "شاشة ألعاب (noon OR amazon.sa)",
        ),
        (
            SearchIntent(
                query="Anker earbuds noon",
                country=CountryCode.SA,
                store=StoreFilter.NOON,
                language="en",
            ),
            "Anker earbuds noon",
        ),
        (
            SearchIntent(
                query="iPhone 15 amazon.ae",
                country=CountryCode.AE,
                store=StoreFilter.AMAZON,
                language="en",
            ),
            "iPhone 15 amazon.ae",
        ),
        (
            SearchIntent(
                query="قهوة عربية 500 جم",
                country=CountryCode.SA,
                store=StoreFilter.NOON,
                language="ar",
            ),
            "قهوة عربية 500 جم noon",
        ),
        # Budget-only fallback never collapses to an empty query.
        (
            SearchIntent(
                query="under 3000 SAR",
                country=CountryCode.SA,
                store=StoreFilter.BOTH,
                language="en",
            ),
            "under 3000 SAR (noon OR amazon.sa)",
        ),
    ]
    for intent, expected_q in cases:
        built = provider._build_query(intent, MARKET_REGISTRY[intent.country])
        assert built == expected_q


async def test_f95_f48_bare_merchants_oshop_links_and_security_traps() -> None:
    """F-95 / F-48 / #8 Trap #2 — Bare Amazon/Noon + ibp=oshop pass ONLY with local currency."""
    from pydantic import ValidationError

    from commerce_ai.config.markets import MARKET_REGISTRY, validate_regional_offer_url
    from commerce_ai.domain.errors import OfferValidationError
    from commerce_ai.domain.models import ProductOffer

    # Standalone URL validator keeps local_currency_verified=False by default (never weakens).
    with pytest.raises(OfferValidationError):
        validate_regional_offer_url(
            "https://www.google.com/shopping/product/123",
            country=CountryCode.AE,
            store=StoreId.AMAZON,
            merchant_attribution="Amazon",
        )
    with pytest.raises(OfferValidationError):
        validate_regional_offer_url(
            "https://www.google.com/shopping/product/123",
            country=CountryCode.AE,
            store=StoreId.NOON,
            merchant_attribution="Noon",
        )

    # F-48 Arabic Hamza / ة->ه folding in merchant labels (same market passes, cross-market fails).
    assert MARKET_REGISTRY[CountryCode.AE].matches_merchant_attribution(
        StoreId.NOON, "نون الامارات"
    )
    assert MARKET_REGISTRY[CountryCode.SA].matches_merchant_attribution(
        StoreId.AMAZON, "امازون السعوديه"
    )
    assert MARKET_REGISTRY[CountryCode.EG].matches_merchant_attribution(
        StoreId.AMAZON, "أمازون مصر"
    )
    assert not MARKET_REGISTRY[CountryCode.AE].matches_merchant_attribution(
        StoreId.NOON, "نون السعوديه", local_currency_verified=True
    )
    assert not MARKET_REGISTRY[CountryCode.AE].matches_merchant_attribution(
        StoreId.AMAZON, "Amazon - ThirdParty", local_currency_verified=True
    )
    assert not MARKET_REGISTRY[CountryCode.AE].matches_merchant_attribution(
        StoreId.AMAZON, "Amazon - ", local_currency_verified=True
    )

    ae_payload = {
        "shopping": [
            # VALID AE bare Amazon & Noon with explicit AED markers and modern Google links
            {
                "title": "AE Bare Amazon Product Path AED",
                "source": "Amazon",
                "link": "https://www.google.com/shopping/product/1001",
                "price": "AED 499.00",
                "productId": "ae-ok-1",
            },
            {
                "title": "AE Bare Arabic Amazon ibp=oshop Dirham",
                "source": "أمازون",
                "link": "https://www.google.ae/search?ibp=oshop&q=smartwatch&gl=ae",
                "price": "499 درهم",
                "productId": "ae-ok-2",
            },
            {
                "title": "AE Bare Amazon tbm=shop Arabic AED",
                "source": "Amazon",
                "link": "https://www.google.com/search?tbm=shop&q=smartwatch",
                "price": "\u200f499.00 د.إ",
                "productId": "ae-ok-3",
            },
            {
                "title": "AE Bare Amazon udm=28 DHS",
                "source": "Amazon",
                "link": "https://www.google.com/search?udm=28&q=smartwatch",
                "price": "DHS 499",
                "productId": "ae-ok-4",
            },
            {
                "title": "AE Bare Noon ibp=oshop AED",
                "source": "Noon",
                "link": "https://www.google.com/search?ibp=oshop&q=smartwatch",
                "price": "AED 399.00",
                "productId": "ae-ok-5",
            },
            {
                "title": "AE Arabic Noon Hamza Folded",
                "source": "نون الامارات",
                "link": "https://www.google.ae/shopping/product/1006",
                "price": "399 درهم",
                "productId": "ae-ok-6",
            },
            # NEGATIVE TRAPS — EVERY SINGLE ONE BELOW MUST BE HARD REJECTED!
            {
                "title": "TRAP Bare Amazon Unmarked Price",
                "source": "Amazon",
                "link": "https://www.google.com/shopping/product/2001",
                "price": "499",
            },
            {
                "title": "TRAP Bare Noon Unmarked Price",
                "source": "Noon",
                "link": "https://www.google.com/shopping/product/2002",
                "price": "499.00",
            },
            {
                "title": "TRAP Bare Amazon Numeric Without Currency Field",
                "source": "Amazon",
                "link": "https://www.google.com/shopping/product/2003",
                "price": 499,
            },
            {
                "title": "TRAP Dollar Price",
                "source": "Amazon",
                "link": "https://www.google.com/shopping/product/2004",
                "price": "$199.00",
            },
            {
                "title": "TRAP JOD Arabic Dinar Without Hamza Below",
                "source": "Amazon",
                "link": "https://www.google.com/shopping/product/2005",
                "price": "50 د.ا",
            },
            {
                "title": "TRAP Amazon.com Source",
                "source": "Amazon.com",
                "link": "https://www.google.com/shopping/product/2006",
                "price": "AED 499.00",
            },
            {
                "title": "TRAP eBay Source",
                "source": "eBay",
                "link": "https://www.google.com/shopping/product/2007",
                "price": "AED 499.00",
            },
            {
                "title": "TRAP Amazon Sub-Seller",
                "source": "Amazon - ThirdParty",
                "link": "https://www.google.com/shopping/product/2008",
                "price": "AED 499.00",
            },
            {
                "title": "TRAP Amazon.com Direct Link",
                "source": "Amazon",
                "link": "https://www.amazon.com/dp/B0US999",
                "price": "AED 499.00",
            },
            {
                "title": "TRAP Google /url Open Redirect",
                "source": "Amazon.ae",
                "link": "https://www.google.com/url?q=https://evil.example/phish",
                "price": "AED 499.00",
            },
            {
                "title": "TRAP Google /aclk Ad Redirect",
                "source": "Amazon.ae",
                "link": "https://www.google.com/aclk?sa=l&adurl=https://evil.example/phish",
                "price": "AED 499.00",
            },
            {
                "title": "TRAP Google /imgres Redirect",
                "source": "Amazon.ae",
                "link": "https://www.google.com/imgres?imgurl=https://evil.example/a.jpg",
                "price": "AED 499.00",
            },
            {
                "title": "TRAP Plain Google /search Without Shopping Overlay",
                "source": "Amazon.ae",
                "link": "https://www.google.com/search?q=smartwatch",
                "price": "AED 499.00",
            },
            {
                "title": "TRAP Google ibp=oshop With url= Redirect Param",
                "source": "Amazon.ae",
                "link": "https://www.google.com/search?ibp=oshop&url=https://evil.example",
                "price": "AED 499.00",
            },
            {
                "title": "TRAP Google ibp=oshop With adurl= Redirect Param",
                "source": "Amazon.ae",
                "link": "https://www.google.com/search?ibp=oshop&adurl=https://evil.example",
                "price": "AED 499.00",
            },
            {
                "title": "TRAP Google ibp=oshop With Semicolon url= Smuggling",
                "source": "Amazon.ae",
                "link": "https://www.google.com/search?ibp=oshop;url=https://evil.example",
                "price": "AED 499.00",
            },
            {
                "title": "TRAP Google ibp=oshop With URL Inside q=",
                "source": "Amazon.ae",
                "link": "https://www.google.com/search?ibp=oshop&q=https://evil.example",
                "price": "AED 499.00",
            },
            {
                "title": "TRAP Google /shopping/product With url= Redirect Param",
                "source": "Amazon.ae",
                "link": "https://www.google.com/shopping/product/999?url=https://evil.example",
                "price": "AED 499.00",
            },
            {
                "title": "TRAP Google /shopping Without /product/<id>",
                "source": "Amazon.ae",
                "link": "https://www.google.com/shopping",
                "price": "AED 499.00",
            },
        ]
    }

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json=ae_payload))
    ) as client:
        provider = SerperShoppingProvider(api_key=SecretStr("k"), client=client)
        result = await provider.search_offers(
            SearchIntent(query="smartwatch under 1000 AED", country=CountryCode.AE, language="en")
        )

    assert [o.offer_id for o in result.offers] == [
        "serper-amazon-ae-ok-1",
        "serper-amazon-ae-ok-2",
        "serper-amazon-ae-ok-3",
        "serper-amazon-ae-ok-4",
        "serper-noon-ae-ok-5",
        "serper-noon-ae-ok-6",
    ]

    # Cache round-trip preserves valid /search?ibp=oshop while still rejecting tampered /url.
    oshop_json = result.offers[1].model_dump_json()
    restored = ProductOffer.model_validate_json(
        oshop_json,
        context={"allow_verified_google_shopping_from_cache": True},
    )
    assert restored.url == "https://www.google.ae/search?ibp=oshop&q=smartwatch&gl=ae"
    tampered = oshop_json.replace("/search?ibp=oshop&q=smartwatch&gl=ae", "/url?q=https://evil.io")
    with pytest.raises(ValidationError):
        ProductOffer.model_validate_json(
            tampered,
            context={"allow_verified_google_shopping_from_cache": True},
        )


async def test_f30_strict_currency_allowlist_and_rating_review_parsing() -> None:
    """F-30 — Valid EG/SA/AE currencies & ratings/reviews pass; foreign currencies drop."""
    eg_payload = {
        "shopping": [
            {
                "title": "EG E£ Price + Compact 1.2K Reviews + Arabic Rating",
                "source": "Amazon.eg",
                "link": "https://www.amazon.eg/dp/B0EG1",
                "price": "E£ 1,200.00",
                "rating": "٤٫٧",
                "ratingCount": "1.2K",
                "productId": "eg-1",
            },
            {
                "title": "EG £E Price + Parenthesized Reviews + Fraction Rating",
                "source": "Amazon.eg",
                "link": "https://www.amazon.eg/dp/B0EG2",
                "price": "£E 1,350",
                "rating": "4.7/5",
                "ratingCount": "(420)",
                "productId": "eg-2",
            },
            {
                "title": "EG Arabic Jim Price + Reviews Suffix",
                "source": "Noon Egypt",
                "link": "https://www.noon.com/egypt-ar/item/N1/p/",
                "price": "1500 جم",
                "rating": "4.6 out of 5",
                "ratingCount": "1,200 reviews",
                "productId": "eg-3",
            },
            {
                "title": "EG Numeric With Explicit EGP Currency + Arabic Compact Count",
                "source": "Amazon",
                "link": "https://www.google.com.eg/shopping/product/3004",
                "price": 950,
                "currency": "EGP",
                "rating": "٤٫٨/٥",
                "ratingCount": "١٫٥K",
                "productId": "eg-4",
            },
            # Rejected foreign currencies (including previously non-blocklisted KWD/QAR/BHD/OMR/JOD)
            {
                "title": "REJECT Numeric Price With currency=USD",
                "source": "Amazon.eg",
                "link": "https://www.amazon.eg/dp/B0BAD1",
                "price": 50,
                "currency": "USD",
            },
            {
                "title": "REJECT Standalone GBP Pound Sign",
                "source": "Amazon.eg",
                "link": "https://www.amazon.eg/dp/B0BAD2",
                "price": "£199.00",
            },
            {
                "title": "REJECT KWD",
                "source": "Amazon.eg",
                "link": "https://www.amazon.eg/dp/B0BAD3",
                "price": "KWD 45.00",
            },
            {
                "title": "REJECT QAR",
                "source": "Amazon.eg",
                "link": "https://www.amazon.eg/dp/B0BAD4",
                "price": "QAR 100.00",
            },
            {
                "title": "REJECT BHD",
                "source": "Amazon.eg",
                "link": "https://www.amazon.eg/dp/B0BAD5",
                "price": "BHD 20.00",
            },
            {
                "title": "REJECT OMR",
                "source": "Amazon.eg",
                "link": "https://www.amazon.eg/dp/B0BAD6",
                "price": "OMR 30.00",
            },
            {
                "title": "REJECT JOD",
                "source": "Amazon.eg",
                "link": "https://www.amazon.eg/dp/B0BAD7",
                "price": "JOD 50.00",
            },
            {
                "title": "REJECT Contradictory Currency Field",
                "source": "Amazon.eg",
                "link": "https://www.amazon.eg/dp/B0BAD8",
                "price": "EGP 500.00",
                "currency": "EUR",
            },
        ]
    }
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json=eg_payload))
    ) as client:
        provider = SerperShoppingProvider(api_key=SecretStr("k"), client=client)
        res = await provider.search_offers(SearchIntent(query="earbuds", country=CountryCode.EG))

    assert [o.offer_id for o in res.offers] == [
        "serper-amazon-eg-1",
        "serper-amazon-eg-2",
        "serper-noon-eg-3",
        "serper-amazon-eg-4",
    ]
    assert res.offers[0].price == Decimal("1200.00")
    assert res.offers[0].rating == 4.7
    assert res.offers[0].review_count == 1200

    assert res.offers[1].price == Decimal("1350.00")
    assert res.offers[1].rating == 4.7
    assert res.offers[1].review_count == 420

    assert res.offers[2].price == Decimal("1500.00")
    assert res.offers[2].rating == 4.6
    assert res.offers[2].review_count == 1200

    assert res.offers[3].price == Decimal("950.00")
    assert res.offers[3].rating == 4.8
    assert res.offers[3].review_count == 1500

    # Bare decimal review count without K/M and non-/5 rating fractions stay rejected cleanly.
    assert serper_module._parse_review_count({"ratingCount": "4.7"}) == 0
    assert serper_module._parse_review_count({"ratingCount": "420 تقييم"}) == 420
    assert serper_module._parse_rating("9/10") is None


async def test_f13_f100_title_sanitization_and_image_cdn_allowlist() -> None:
    """F-13 / F-100 — Sanitizes Cc/Cf/bidi/URLs/len in titles and enforces image CDN allowlist."""
    from pydantic import ValidationError

    from commerce_ai.domain.models import ProductOffer

    # Direct ProductOffer sanitization (F-13)
    dirty_title = (
        "Anker \u202eSoundcore\u202c\u200d\x07 R50i\n\t"
        "https://evil.example/phish www.bad.invalid/deal " + ("A" * 250)
    )
    direct = ProductOffer(
        offer_id="direct-f13",
        title=dirty_title,
        price=Decimal("1199.00"),
        currency=CurrencyCode.EGP,
        store=StoreId.AMAZON,
        country=CountryCode.EG,
        url="https://www.amazon.eg/dp/B0F13TEST",
        image_url="https://encrypted-tbn0.gstatic.com/shopping?q=tbn:ANd9Gc123",
    )
    assert "\u202e" not in direct.title
    assert "\u202c" not in direct.title
    assert "\u200d" not in direct.title
    assert "\x07" not in direct.title
    assert "evil.example" not in direct.title
    assert "www.bad.invalid" not in direct.title
    assert len(direct.title) <= 200
    assert direct.title.startswith("Anker Soundcore R50i ")

    # Pure bidi/URL title becomes empty and raises ValidationError on direct construction.
    with pytest.raises(ValidationError):
        ProductOffer(
            offer_id="direct-empty",
            title="\u202e https://evil.example/only-url",
            price=Decimal("100.00"),
            currency=CurrencyCode.EGP,
            store=StoreId.AMAZON,
            country=CountryCode.EG,
            url="https://www.amazon.eg/dp/B0EMPTY",
        )

    # Direct ProductOffer F-100 image CDN allowlist: allowed CDNs pass, arbitrary hosts fail.
    for good_img in (
        "https://f.nooncdn.com/p/pnsku/N1/img.jpg",
        "https://m.media-amazon.com/images/I/img.jpg",
        "https://images-na.ssl-images-amazon.com/images/I/img.jpg",
        "https://images-eu.ssl-images-amazon.com/images/I/img.jpg",
        "https://encrypted-tbn2.gstatic.com/shopping?q=tbn:abc",
        "https://lh3.googleusercontent.com/spp/abc",
        "https://shopping.googleusercontent.com/img/abc",
    ):
        ok = ProductOffer(
            offer_id="img-ok",
            title="Valid Product",
            price=Decimal("100.00"),
            currency=CurrencyCode.EGP,
            store=StoreId.AMAZON,
            country=CountryCode.EG,
            url="https://www.amazon.eg/dp/B0IMGOK",
            image_url=good_img,
        )
        assert ok.image_url == good_img

    for evil_img in (
        "https://evil-tracker.invalid/pixel.png",
        "https://evil-nooncdn.com/pixel.png",
        "https://f.nooncdn.com.evil.com/pixel.png",
        "https://attacker.googleusercontent.com/pixel.png",
        "https://evil.gstatic.com/pixel.png",
        "https://f.nooncdn.com:8443/img.jpg",
    ):
        with pytest.raises(ValidationError):
            ProductOffer(
                offer_id="img-bad",
                title="Valid Product",
                price=Decimal("100.00"),
                currency=CurrencyCode.EGP,
                store=StoreId.AMAZON,
                country=CountryCode.EG,
                url="https://www.amazon.eg/dp/B0IMGBAD",
                image_url=evil_img,
            )

    # Serper _parse_item coerces evil imageUrl to None (or falls back to allowlisted thumbnail).
    payload = {
        "shopping": [
            {
                "title": "Anker \u202eEarbuds https://phish.invalid/x",
                "source": "Amazon.eg",
                "link": "https://www.amazon.eg/dp/B0SERP1",
                "price": "EGP 1,199.00",
                "imageUrl": "https://evil-tracker.invalid/pixel.png",
                "productId": "f100-1",
            },
            {
                "title": "Anker Fallback Thumbnail",
                "source": "Amazon.eg",
                "link": "https://www.amazon.eg/dp/B0SERP2",
                "price": "EGP 1,299.00",
                "imageUrl": "https://evil-tracker.invalid/pixel.png",
                "thumbnail": "https://encrypted-tbn1.gstatic.com/shopping?q=tbn:safe",
                "productId": "f100-2",
            },
            {
                "title": "\u202e https://only-url.invalid",
                "source": "Amazon.eg",
                "link": "https://www.amazon.eg/dp/B0SERP3",
                "price": "EGP 1,399.00",
                "productId": "f100-drop",
            },
        ]
    }
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json=payload))
    ) as client:
        provider = SerperShoppingProvider(api_key=SecretStr("k"), client=client)
        res = await provider.search_offers(SearchIntent(query="earbuds", country=CountryCode.EG))

    assert [o.offer_id for o in res.offers] == ["serper-amazon-f100-1", "serper-amazon-f100-2"]
    assert res.offers[0].title == "Anker Earbuds"
    assert res.offers[0].image_url is None
    assert res.offers[1].image_url == "https://encrypted-tbn1.gstatic.com/shopping?q=tbn:safe"


async def test_serper_breaker_lease_isolation_and_non_tripping_4xx() -> None:
    """#21 — Serper uses acquire_lease(), ignores stale leases, and keeps 4xx non-tripping."""
    import asyncio

    clock = _SerperClock(start=100.0)
    intent = SearchIntent(query="Anker earbuds", country=CountryCode.EG)

    # 1. 4xx (non-408/non-429) responses NEVER trip the shared breaker even after 5+ errors.
    breaker_4xx = CircuitBreaker("serper", consecutive_failures=3, open_seconds=30.0, clock=clock)
    statuses = [400, 401, 403, 404, 422]
    status_iter = iter(statuses)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(next(status_iter), json={}))
    ) as client:
        provider_4xx = SerperShoppingProvider(
            api_key=SecretStr("k"),
            max_retries=1,
            circuit_breaker=breaker_4xx,
            client=client,
        )
        for _ in statuses:
            with pytest.raises(CatalogProviderError) as exc_info:
                await provider_4xx.search_offers(intent)
            assert exc_info.value.retriable is False
            assert exc_info.value.billable_credits == 0
    assert breaker_4xx.snapshot() == "closed"

    # 2. Stale pre-open in-flight call finishing late with HTTP 200 CANNOT flip open -> closed.
    breaker = CircuitBreaker("serper", consecutive_failures=1, open_seconds=30.0, clock=clock)
    stale_started = asyncio.Event()
    release_stale = asyncio.Event()

    async def _stale_handler(request: httpx.Request) -> httpx.Response:
        stale_started.set()
        await release_stale.wait()
        return httpx.Response(200, json={"shopping": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_stale_handler)) as stale_client:
        stale_provider = SerperShoppingProvider(
            api_key=SecretStr("k"),
            max_retries=0,
            circuit_breaker=breaker,
            client=stale_client,
        )
        stale_task = asyncio.create_task(stale_provider.search_offers(intent))
        await stale_started.wait()

        # Trip breaker open from another failure while stale_task is still in-flight.
        breaker.record_failure()
        assert breaker.snapshot() == "open"

        # Late success on stale generation MUST keep breaker open!
        release_stale.set()
        stale_res = await stale_task
        assert stale_res.source_mode == CatalogSourceMode.LIVE
        assert breaker.snapshot() == "open"

    # 3. Cancelled half-open probe releases its probe lease so the next caller can probe cleanly.
    clock.advance(30.0)
    probe_entered = asyncio.Event()
    probe_hang = asyncio.Event()

    async def _hanging_probe(_req: httpx.Request) -> httpx.Response:
        probe_entered.set()
        await probe_hang.wait()
        return httpx.Response(200, json={"shopping": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_hanging_probe)) as probe_client:
        probe_provider = SerperShoppingProvider(
            api_key=SecretStr("k"),
            max_retries=0,
            circuit_breaker=breaker,
            client=probe_client,
        )
        probe_task = asyncio.create_task(probe_provider.search_offers(intent))
        await probe_entered.wait()
        assert breaker.snapshot() == "half_open"
        probe_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await probe_task

    # Next caller acquires the released half-open probe and closes the breaker on success.
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"shopping": []}))
    ) as ok_client:
        ok_provider = SerperShoppingProvider(
            api_key=SecretStr("k"),
            max_retries=0,
            circuit_breaker=breaker,
            client=ok_client,
        )
        ok_res = await ok_provider.search_offers(intent)
        assert ok_res.source_mode == CatalogSourceMode.LIVE
        assert breaker.snapshot() == "closed"


async def test_f61_f92_serper_retry_backoff_retry_after_and_min_viable_gate() -> None:
    """F-61 / F-92 — Jittered 50-150ms backoff, capped Retry-After, and 0.80s min-viable gate."""
    clock = _SerperClock(start=200.0)
    sleeps: list[float] = []

    async def _recording_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock.advance(seconds)

    intent = SearchIntent(query="Anker earbuds", country=CountryCode.EG)

    # 1. Transient 503 with enough budget sleeps in [0.05, 0.15] and retries cleanly.
    calls_1 = 0

    def _flaky_503(_req: httpx.Request) -> httpx.Response:
        nonlocal calls_1
        calls_1 += 1
        if calls_1 == 1:
            clock.advance(0.30)
            return httpx.Response(503, json={"message": "temporary"})
        return httpx.Response(200, json={"shopping": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_flaky_503)) as client:
        provider = SerperShoppingProvider(
            api_key=SecretStr("k"),
            timeout_seconds=2.2,
            max_retries=1,
            client=client,
            sleep=_recording_sleep,
            jitter_fn=lambda lo, hi: (lo + hi) / 2.0,
        )
        tok = bind_deadline_budget(DeadlineBudget(3.0, clock=clock))
        try:
            res = await provider.search_offers(intent)
        finally:
            reset_deadline_budget(tok)
    assert res.source_mode == CatalogSourceMode.LIVE
    assert calls_1 == 2
    assert sleeps == [pytest.approx(0.10)]

    # 2. HTTP 429 with Retry-After: 0.25 honors header; Retry-After: 60 caps at 0.50s.
    sleeps.clear()
    calls_ra = 0

    def _ra_small(_req: httpx.Request) -> httpx.Response:
        nonlocal calls_ra
        calls_ra += 1
        if calls_ra == 1:
            return httpx.Response(429, headers={"Retry-After": "0.25"}, json={})
        return httpx.Response(200, json={"shopping": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_ra_small)) as client:
        provider_ra = SerperShoppingProvider(
            api_key=SecretStr("k"),
            timeout_seconds=2.2,
            max_retries=1,
            client=client,
            sleep=_recording_sleep,
        )
        tok = bind_deadline_budget(DeadlineBudget(3.0, clock=clock))
        try:
            await provider_ra.search_offers(intent)
        finally:
            reset_deadline_budget(tok)
    assert calls_ra == 2
    assert sleeps == [pytest.approx(0.25)]

    sleeps.clear()
    calls_cap = 0

    def _ra_huge(_req: httpx.Request) -> httpx.Response:
        nonlocal calls_cap
        calls_cap += 1
        if calls_cap == 1:
            return httpx.Response(429, headers={"Retry-After": "60"}, json={})
        return httpx.Response(200, json={"shopping": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_ra_huge)) as client:
        provider_cap = SerperShoppingProvider(
            api_key=SecretStr("k"),
            timeout_seconds=2.2,
            max_retries=1,
            max_retry_after_seconds=0.50,
            client=client,
            sleep=_recording_sleep,
        )
        tok = bind_deadline_budget(DeadlineBudget(3.0, clock=clock))
        try:
            await provider_cap.search_offers(intent)
        finally:
            reset_deadline_budget(tok)
    assert calls_cap == 2
    assert sleeps == [pytest.approx(0.50)]

    # 3. Min-viable retry gate (0.80s): remaining 0.75s SKIPS retry (0 sleeps, 1 attempt, 1 credit).
    sleeps.clear()
    calls_low = 0

    def _slow_503(_req: httpx.Request) -> httpx.Response:
        nonlocal calls_low
        calls_low += 1
        clock.advance(2.25)  # Leaves 0.75s < 0.80s min_viable_retry_seconds!
        return httpx.Response(503, json={"message": "slow failure"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_slow_503)) as client:
        provider_gate = SerperShoppingProvider(
            api_key=SecretStr("k"),
            timeout_seconds=2.2,
            max_retries=1,
            client=client,
            sleep=_recording_sleep,
        )
        tok = bind_deadline_budget(DeadlineBudget(3.0, clock=clock))
        try:
            with pytest.raises(CatalogProviderError) as low_exc:
                await provider_gate.search_offers(intent)
        finally:
            reset_deadline_budget(tok)
    assert calls_low == 1
    assert sleeps == []
    assert low_exc.value.billable_credits == 1

    # 4. Remaining 0.85s minus 0.10s backoff = 0.75s < 0.80s -> ALSO skips retry cleanly!
    sleeps.clear()
    calls_edge = 0

    def _edge_503(_req: httpx.Request) -> httpx.Response:
        nonlocal calls_edge
        calls_edge += 1
        clock.advance(2.15)  # Leaves 0.85s; 0.10s backoff would leave 0.75s < 0.80s!
        return httpx.Response(503, json={"message": "edge failure"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_edge_503)) as client:
        provider_edge = SerperShoppingProvider(
            api_key=SecretStr("k"),
            timeout_seconds=2.2,
            max_retries=1,
            client=client,
            sleep=_recording_sleep,
            jitter_fn=lambda lo, hi: 0.10,
        )
        tok = bind_deadline_budget(DeadlineBudget(3.0, clock=clock))
        try:
            with pytest.raises(CatalogProviderError) as edge_exc:
                await provider_edge.search_offers(intent)
        finally:
            reset_deadline_budget(tok)
    assert calls_edge == 1
    assert sleeps == []
    assert edge_exc.value.billable_credits == 1
