"""Single-call asynchronous Serper.dev Shopping catalog adapter."""

import asyncio
import hashlib
import logging
import math
import random
import re
import unicodedata
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit

import httpx
from pydantic import HttpUrl, SecretStr, TypeAdapter, ValidationError

from commerce_ai.adapters.catalog.cached_provider import record_upstream_attempt_dispatched
from commerce_ai.config.markets import (
    MARKET_REGISTRY,
    MarketConfig,
    has_control_or_whitespace,
    validate_image_cdn_url,
    validate_regional_offer_url,
)
from commerce_ai.domain.errors import CatalogProviderError, OfferValidationError
from commerce_ai.domain.models import (
    CatalogSearchResult,
    CatalogSourceMode,
    CountryCode,
    CurrencyCode,
    ProductOffer,
    SearchIntent,
    StoreFilter,
    StoreId,
    sanitize_offer_title,
)
from commerce_ai.domain.resilience import (
    BreakerLease,
    CircuitBreaker,
    get_current_deadline_budget,
    resolve_stage_timeout,
)

SERPER_SHOPPING_URL = "https://google.serper.dev/shopping"
_CENTS = Decimal("0.01")
_PRICE_NUMBER_RE = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?")
_ARABIC_DIGITS_TRANSLATION = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٬٫", "01234567890123456789,.")
_ARABIC_DIACRITICS_RE = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED\u0640]")
_IMAGE_HTTP_URL_ADAPTER: TypeAdapter[HttpUrl] = TypeAdapter(HttpUrl)

# Strict positive per-market local currency allowlist (F-30 / F-95).
# IMPORTANT: Do NOT fold 'إ' -> 'ا' during currency matching so 'د.إ' (AED) stays distinct
# from 'د.ا' / 'د.أ' (Jordanian Dinar / JOD), and standalone '£' (GBP) stays rejected while
# Egyptian 'E£' / '£E' passes cleanly.
_LOCAL_CURRENCY_MARKERS: dict[CurrencyCode, frozenset[str]] = {
    CurrencyCode.EGP: frozenset(
        {
            "egp",
            "e.g.p",
            "e.g.p.",
            "e£",
            "£e",
            "eg£",
            "le",
            "l.e",
            "l.e.",
            "ج.م",
            "ج.م.",
            "ج م",
            "جم",
            "جنيه",
            "جنية",
            "جنيه مصري",
            "جنية مصري",
            "جنيها",
            "جنيهات",
        }
    ),
    CurrencyCode.SAR: frozenset(
        {
            "sar",
            "s.a.r",
            "s.a.r.",
            "sr",
            "s.r",
            "s.r.",
            "ر.س",
            "ر.س.",
            "ر س",
            "ريال",
            "ريال سعودي",
            "ريالات",
            "﷼",
        }
    ),
    CurrencyCode.AED: frozenset(
        {
            "aed",
            "a.e.d",
            "a.e.d.",
            "dhs",
            "dhs.",
            "dh",
            "dh.",
            "د.إ",
            "د.إ.",
            "د إ",
            "درهم",
            "درهم إماراتي",
            "درهم اماراتي",
            "دراهم",
        }
    ),
}

_RATING_STR_RE = re.compile(
    r"^\s*(\d+(?:\.\d+)?)\s*(?:(?:/|out\s+of)\s*5(?:\.0+)?|stars?)?\s*$",
    re.IGNORECASE,
)
_REVIEW_COUNT_RE = re.compile(
    r"^\s*\(?\s*(\d+(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?)\s*([kKmM]|ألف|الف)?\s*\+?\s*"
    r"(?:reviews?|ratings?|تقييم(?:ات)?|مراجع(?:ة|ات))?\s*\)?\s*$",
    re.IGNORECASE,
)

# Bilingual budget/price phrase cleaner for Serper Shopping queries (F-95).
_BUDGET_PHRASE_RE = re.compile(
    r"(?:"
    r"(?:for\s+)?(?:under|below|less\s+than|max(?:imum)?|up\s+to|within|around|"
    r"budget(?:\s+of)?|<=|<)\s*"
    r"(?:(?:egp|sar|aed|le|l\.e\.?|sr|dhs|e£|£e|\$|usd|eur|gbp)\s*)?"
    r"[\d,٬٠-٩۰-۹]+(?:[.,٫][\d٠-٩۰-۹]+)?"
    r"(?:\s*(?:egp|sar|aed|le|l\.e\.?|sr|dhs|e£|£e|usd|eur|gbp|"
    r"pounds?|riyals?|dirhams?|ج\.?م\.?|جنيه(?:\s+مصري)?|جنية|جم|"
    r"ريال(?:\s+سعودي)?|ر\.?س\.?|درهم(?:\s+[إا]ماراتي)?|د\.?إ\.?))?"
    r"|"
    r"(?:بسعر\s+)?(?:[أا]قل\s+من|تحت|بحد\s+[أا]قص[ىي]|لا\s+يزيد\s+عن|"
    r"في\s+حدود|بميزاني[ةه]|ميزاني[ةه])\s*"
    r"(?:(?:egp|sar|aed|ج\.?م\.?|جنيه|جنية|جم|ريال|ر\.?س\.?|درهم|د\.?إ\.?)\s*)?"
    r"[\d,٬٠-٩۰-۹]+(?:[.,٫][\d٠-٩۰-۹]+)?"
    r"(?:\s*(?:egp|sar|aed|ج\.?م\.?|جنيه(?:\s+مصري)?|جنية|جم|"
    r"ريال(?:\s+سعودي)?|ر\.?س\.?|درهم(?:\s+[إا]ماراتي)?|د\.?إ\.?))?"
    r")",
    re.IGNORECASE,
)
_NOON_TOKEN_RE = re.compile(r"(?:\bnoon(?:\.com)?\b|نون)", re.IGNORECASE)
_AMAZON_TOKEN_RE = re.compile(r"(?:\bamazon(?:\.[a-z]{2,3})?\b|[أاإآ]مازون)", re.IGNORECASE)

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class _SerperAttemptError(Exception):
    """Internal attempt error carrying breaker-tripping and Retry-After metadata cleanly."""

    error: CatalogProviderError
    trip_breaker: bool = True
    retry_after_seconds: float | None = None


def _parse_retry_after_seconds(
    raw_header: str | None,
    *,
    now: datetime,
) -> float | None:
    """Parse HTTP Retry-After header (seconds or HTTP-date) into non-negative float seconds."""
    if raw_header is None:
        return None
    cleaned = raw_header.strip()
    if not cleaned:
        return None
    try:
        numeric = float(cleaned)
    except ValueError:
        numeric = math.nan
    if math.isfinite(numeric) and numeric >= 0.0:
        return numeric
    try:
        parsed_dt = parsedate_to_datetime(cleaned)
    except (TypeError, ValueError, IndexError):
        return None
    if parsed_dt.tzinfo is None:
        parsed_dt = parsed_dt.replace(tzinfo=UTC)
    now_utc = now.astimezone(UTC) if now.tzinfo is not None else now.replace(tzinfo=UTC)
    return max(0.0, (parsed_dt.astimezone(UTC) - now_utc).total_seconds())


def _normalize_currency_marker(text: str) -> str:
    """Normalize currency token whitespace/diacritics while preserving Hamza ('إ' vs 'ا')."""
    no_cf = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    no_diacritics = _ARABIC_DIACRITICS_RE.sub("", no_cf)
    return " ".join(no_diacritics.strip().lower().split())


def _is_expected_currency_marker(marker: str, expected_currency: CurrencyCode) -> bool:
    normalized = _normalize_currency_marker(marker)
    if not normalized:
        return False
    return normalized in _LOCAL_CURRENCY_MARKERS[expected_currency]


def _parse_price_and_currency(
    raw_item: dict[str, Any],
    expected_currency: CurrencyCode,
) -> tuple[Decimal | None, bool]:
    """Parse regional price and return ``(quantized_decimal, local_currency_verified)``."""
    field_currency_verified = False
    if "currency" in raw_item and raw_item["currency"] is not None:
        raw_currency = raw_item["currency"]
        if not isinstance(raw_currency, str):
            return None, False
        stripped_currency = raw_currency.strip()
        if stripped_currency:
            if not _is_expected_currency_marker(stripped_currency, expected_currency):
                return None, False
            field_currency_verified = True

    raw_price = raw_item.get("price")
    if raw_price is None or isinstance(raw_price, bool):
        return None, False

    price_currency_verified = False
    if isinstance(raw_price, (int, float, Decimal)):
        try:
            value = Decimal(str(raw_price))
        except InvalidOperation:
            return None, False
    elif isinstance(raw_price, str):
        cleaned = raw_price.strip().translate(_ARABIC_DIGITS_TRANSLATION)
        if not cleaned:
            return None, False
        matches = _PRICE_NUMBER_RE.findall(cleaned)
        if len(matches) != 1:
            return None, False
        remainder = cleaned.replace(matches[0], " ", 1)
        marker_text = _normalize_currency_marker(remainder)
        if marker_text:
            if not _is_expected_currency_marker(marker_text, expected_currency):
                return None, False
            price_currency_verified = True
        try:
            value = Decimal(matches[0].replace(",", ""))
        except InvalidOperation:
            return None, False
    else:
        return None, False

    if not value.is_finite() or value <= Decimal("0"):
        return None, False
    quantized = value.quantize(_CENTS, rounding=ROUND_HALF_UP)
    if quantized <= Decimal("0.00"):
        return None, False
    return quantized, (field_currency_verified or price_currency_verified)


def _parse_price_decimal(raw_price: Any, expected_currency: CurrencyCode) -> Decimal | None:
    """Parse regional price values into quantized positive Decimal, or None if invalid."""
    parsed, _ = _parse_price_and_currency({"price": raw_price}, expected_currency)
    return parsed


def _parse_rating(raw_rating: Any) -> float | None:
    if raw_rating is None or isinstance(raw_rating, bool):
        return None
    if isinstance(raw_rating, (int, float, Decimal)):
        try:
            rating = float(raw_rating)
        except (TypeError, ValueError):
            return None
    elif isinstance(raw_rating, str):
        translated = raw_rating.strip().translate(_ARABIC_DIGITS_TRANSLATION)
        match = _RATING_STR_RE.match(translated)
        if match is None:
            return None
        try:
            rating = float(match.group(1))
        except ValueError:
            return None
    else:
        return None
    if not math.isfinite(rating) or rating < 0.0 or rating > 5.0:
        return None
    return rating


def _parse_review_count(raw_item: dict[str, Any]) -> int:
    raw_count = raw_item.get("ratingCount")
    if raw_count is None:
        raw_count = raw_item.get("reviewCount")
    if raw_count is None:
        raw_count = raw_item.get("reviews")
    if raw_count is None or isinstance(raw_count, bool):
        return 0
    if isinstance(raw_count, int):
        return max(0, raw_count)
    if isinstance(raw_count, float):
        if math.isfinite(raw_count) and raw_count >= 0:
            return int(round(raw_count))
        return 0
    if isinstance(raw_count, str):
        translated = raw_count.strip().translate(_ARABIC_DIGITS_TRANSLATION)
        match = _REVIEW_COUNT_RE.match(translated)
        if match is None:
            return 0
        num_str = match.group(1).replace(",", "")
        suffix = (match.group(2) or "").lower()
        if not suffix:
            if "." in num_str:
                return 0
            return int(num_str)
        multiplier = 1_000_000 if suffix == "m" else 1_000
        try:
            return max(0, int(round(float(num_str) * multiplier)))
        except ValueError:
            return 0
    return 0


def _parse_https_image_url(raw_item: dict[str, Any]) -> str | None:
    for candidate in (
        raw_item.get("imageUrl"),
        raw_item.get("image_url"),
        raw_item.get("thumbnail"),
    ):
        if not isinstance(candidate, str) or not candidate:
            continue
        if has_control_or_whitespace(candidate) or "\\" in candidate:
            continue
        try:
            _IMAGE_HTTP_URL_ADAPTER.validate_python(candidate)
            return validate_image_cdn_url(candidate)
        except (OfferValidationError, ValidationError, ValueError):
            continue
    return None


def _clean_serper_query(raw_query: str) -> str:
    """Strip bilingual budget/price phrases from Serper q with safe non-empty fallback."""
    stripped = raw_query.strip()
    cleaned = _BUDGET_PHRASE_RE.sub(" ", stripped)
    cleaned = re.sub(r"[\s,;:|/-]+$", "", cleaned)
    cleaned = re.sub(r"^[\s,;:|/-]+", "", cleaned)
    cleaned = " ".join(cleaned.split())
    return cleaned if cleaned else stripped


def _resolve_candidate_store(
    link: str,
    *,
    market: MarketConfig,
    merchant_attribution: str | None,
    local_currency_verified: bool = False,
) -> StoreId | None:
    if not link or has_control_or_whitespace(link) or "\\" in link:
        return None
    try:
        parsed = urlsplit(link)
        _ = parsed.port
    except ValueError:
        return None
    if parsed.scheme.lower() != "https":
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        return None
    if host in market.amazon_domains:
        return StoreId.AMAZON
    if host in (market.noon_host, f"www.{market.noon_host}"):
        return StoreId.NOON
    if host in market.google_shopping_domains:
        if market.matches_merchant_attribution(
            StoreId.AMAZON,
            merchant_attribution,
            local_currency_verified=local_currency_verified,
        ):
            return StoreId.AMAZON
        if market.matches_merchant_attribution(
            StoreId.NOON,
            merchant_attribution,
            local_currency_verified=local_currency_verified,
        ):
            return StoreId.NOON
    return None


def _parse_serper_credits(body: Any) -> int:
    """Extract positive integer credit cost from Serper HTTP 200 JSON (fallback 1)."""
    if isinstance(body, dict):
        raw_credits = body.get("credits")
        if isinstance(raw_credits, int) and not isinstance(raw_credits, bool) and raw_credits > 0:
            return raw_credits
    return 1


class SerperShoppingProvider:
    """CatalogProvider executing bounded Serper.dev Shopping POST calls with breaker/retry."""

    source_mode: CatalogSourceMode = CatalogSourceMode.LIVE

    def __init__(
        self,
        api_key: SecretStr,
        *,
        timeout_seconds: float = 1.0,
        max_retries: int = 1,
        num_results: int = 10,
        min_viable_retry_seconds: float = 0.80,
        retry_backoff_min_seconds: float = 0.05,
        retry_backoff_max_seconds: float = 0.15,
        max_retry_after_seconds: float = 0.50,
        circuit_breaker: CircuitBreaker | None = None,
        client: httpx.AsyncClient | None = None,
        http_client: httpx.AsyncClient | None = None,
        clock: Callable[[], datetime] | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        jitter_fn: Callable[[float, float], float] | None = None,
        on_attempt_dispatched: Callable[[], None] | None = None,
    ) -> None:
        if not api_key.get_secret_value().strip():
            raise CatalogProviderError(
                provider="serper",
                retriable=False,
                reason="SERPER_API_KEY must not be empty",
            )
        if timeout_seconds <= 0:
            raise CatalogProviderError(
                provider="serper",
                retriable=False,
                reason="timeout_seconds must be positive",
            )
        if max_retries < 0:
            raise CatalogProviderError(
                provider="serper",
                retriable=False,
                reason="max_retries must be non-negative",
            )
        if num_results < 1 or num_results > 100:
            raise CatalogProviderError(
                provider="serper",
                retriable=False,
                reason="num_results must be between 1 and 100",
            )
        if not math.isfinite(min_viable_retry_seconds) or min_viable_retry_seconds < 0.0:
            raise CatalogProviderError(
                provider="serper",
                retriable=False,
                reason="min_viable_retry_seconds must be finite and non-negative",
            )
        if (
            not math.isfinite(retry_backoff_min_seconds)
            or not math.isfinite(retry_backoff_max_seconds)
            or retry_backoff_min_seconds < 0.0
            or retry_backoff_max_seconds < retry_backoff_min_seconds
        ):
            raise CatalogProviderError(
                provider="serper",
                retriable=False,
                reason="retry backoff bounds must be finite with 0 <= min <= max",
            )
        if not math.isfinite(max_retry_after_seconds) or max_retry_after_seconds < 0.0:
            raise CatalogProviderError(
                provider="serper",
                retriable=False,
                reason="max_retry_after_seconds must be finite and non-negative",
            )
        self._api_key = api_key
        self._timeout_seconds = timeout_seconds
        self._max_retries = min(1, max_retries)
        self._num_results = num_results
        self._min_viable_retry_seconds = float(min_viable_retry_seconds)
        self._retry_backoff_min_seconds = float(retry_backoff_min_seconds)
        self._retry_backoff_max_seconds = float(retry_backoff_max_seconds)
        self._max_retry_after_seconds = float(max_retry_after_seconds)
        self._circuit_breaker = circuit_breaker
        self._client = http_client if http_client is not None else client
        self._clock = clock or (lambda: datetime.now(UTC))
        self._sleep: Callable[[float], Awaitable[None]] = (
            sleep if sleep is not None else asyncio.sleep
        )
        self._jitter_fn: Callable[[float, float], float] = (
            jitter_fn if jitter_fn is not None else random.uniform
        )
        self._on_attempt_dispatched = on_attempt_dispatched

    def _build_query(self, intent: SearchIntent, market: MarketConfig) -> str:
        """Clean budget/currency phrases and apply single-call regional store targeting."""
        clean_q = _clean_serper_query(intent.query)
        amazon_domain = market.amazon_domains[0]
        has_noon = _NOON_TOKEN_RE.search(clean_q) is not None
        has_amazon = _AMAZON_TOKEN_RE.search(clean_q) is not None

        if intent.store == StoreFilter.NOON:
            return clean_q if has_noon else f"{clean_q} noon"
        if intent.store == StoreFilter.AMAZON:
            return clean_q if amazon_domain in clean_q.lower() else f"{clean_q} {amazon_domain}"
        if not has_noon and not has_amazon:
            return f"{clean_q} (noon OR {amazon_domain})"
        if has_noon and not has_amazon:
            return f"{clean_q} {amazon_domain}"
        if has_amazon and not has_noon:
            return f"{clean_q} noon"
        return clean_q

    def _redact_reason(self, message: str) -> str:
        secret = self._api_key.get_secret_value()
        if secret:
            return message.replace(secret, "***")
        return message

    async def _post_shopping(
        self,
        payload: dict[str, Any],
        *,
        timeout_seconds: float | None = None,
    ) -> httpx.Response:
        effective_timeout = (
            timeout_seconds if timeout_seconds is not None else self._timeout_seconds
        )
        headers = {
            "X-API-KEY": self._api_key.get_secret_value(),
            "Content-Type": "application/json",
        }
        if self._client is not None:
            return await self._client.post(
                SERPER_SHOPPING_URL,
                json=payload,
                headers=headers,
                timeout=effective_timeout,
            )
        async with httpx.AsyncClient(timeout=effective_timeout) as client:
            return await client.post(
                SERPER_SHOPPING_URL,
                json=payload,
                headers=headers,
                timeout=effective_timeout,
            )

    def _parse_item(
        self,
        raw_item: Any,
        *,
        country: CountryCode,
        store_filter: StoreFilter,
        market: MarketConfig,
        seen_offer_ids: set[str],
        fetched_at: datetime | None = None,
        drop_counts: dict[str, int] | None = None,
    ) -> ProductOffer | None:
        if not isinstance(raw_item, dict):
            if drop_counts is not None:
                drop_counts["dropped_invalid"] += 1
            return None

        raw_title = raw_item.get("title")
        raw_link = raw_item.get("link")
        if not isinstance(raw_title, str) or not isinstance(raw_link, str) or not raw_link.strip():
            if drop_counts is not None:
                drop_counts["dropped_invalid"] += 1
            return None

        sanitized_title = sanitize_offer_title(raw_title)
        if not sanitized_title:
            if drop_counts is not None:
                drop_counts["dropped_invalid"] += 1
            return None

        parsed_price, local_currency_verified = _parse_price_and_currency(
            raw_item,
            market.currency,
        )
        if parsed_price is None:
            if drop_counts is not None:
                drop_counts["dropped_price_or_currency"] += 1
            return None

        raw_source = raw_item.get("source")
        merchant_attribution = raw_source.strip() if isinstance(raw_source, str) else None

        candidate_store = _resolve_candidate_store(
            raw_link,
            market=market,
            merchant_attribution=merchant_attribution,
            local_currency_verified=local_currency_verified,
        )
        if candidate_store is None:
            if drop_counts is not None:
                drop_counts["dropped_store_or_host"] += 1
            return None
        if store_filter == StoreFilter.NOON and candidate_store != StoreId.NOON:
            if drop_counts is not None:
                drop_counts["dropped_store_or_host"] += 1
            return None
        if store_filter == StoreFilter.AMAZON and candidate_store != StoreId.AMAZON:
            if drop_counts is not None:
                drop_counts["dropped_store_or_host"] += 1
            return None

        raw_product_id = raw_item.get("productId")
        if (
            isinstance(raw_product_id, (str, int))
            and not isinstance(raw_product_id, bool)
            and str(raw_product_id).strip()
        ):
            base_offer_id = f"serper-{candidate_store.value}-{str(raw_product_id).strip()}"
        else:
            digest = hashlib.sha256(f"{candidate_store.value}:{raw_link}".encode()).hexdigest()[:12]
            base_offer_id = f"serper-{candidate_store.value}-{digest}"

        offer_id = base_offer_id
        suffix = 2
        while offer_id in seen_offer_ids:
            offer_id = f"{base_offer_id}-{suffix}"
            suffix += 1

        try:
            validated_url = validate_regional_offer_url(
                raw_link,
                country=country,
                store=candidate_store,
                merchant_attribution=merchant_attribution,
                local_currency_verified=local_currency_verified,
            )
            offer = ProductOffer.model_validate(
                {
                    "offer_id": offer_id,
                    "title": sanitized_title,
                    "price": parsed_price,
                    "currency": market.currency,
                    "store": candidate_store,
                    "country": country,
                    "url": validated_url,
                    "rating": _parse_rating(raw_item.get("rating")),
                    "review_count": _parse_review_count(raw_item),
                    "image_url": _parse_https_image_url(raw_item),
                    "in_stock": True,
                    "fetched_at": fetched_at,
                },
                context={
                    "merchant_attribution": merchant_attribution,
                    "local_currency_verified": local_currency_verified,
                },
            )
        except (OfferValidationError, ValidationError, ValueError):
            if drop_counts is not None:
                drop_counts["dropped_url"] += 1
            return None

        seen_offer_ids.add(offer.offer_id)
        return offer

    async def _execute_single_request(
        self,
        request_payload: dict[str, Any],
        *,
        intent: SearchIntent,
        market: MarketConfig,
        timeout_seconds: float,
    ) -> CatalogSearchResult:
        record_upstream_attempt_dispatched(1)
        if self._on_attempt_dispatched is not None:
            self._on_attempt_dispatched()

        try:
            response = await asyncio.wait_for(
                self._post_shopping(request_payload, timeout_seconds=timeout_seconds),
                timeout=timeout_seconds,
            )
        except TimeoutError as exc:
            reason = self._redact_reason(
                f"Serper Shopping request timed out after {timeout_seconds:.2f}s"
            )
            logger.warning("Serper timeout for country=%s: %s", intent.country.value, reason)
            raise _SerperAttemptError(
                error=CatalogProviderError(
                    provider="serper",
                    retriable=True,
                    reason=reason,
                    billable_credits=1,
                ),
                trip_breaker=True,
            ) from exc
        except httpx.TimeoutException as exc:
            reason = self._redact_reason(f"Serper Shopping request timed out: {exc}")
            logger.warning("Serper timeout for country=%s: %s", intent.country.value, reason)
            raise _SerperAttemptError(
                error=CatalogProviderError(
                    provider="serper",
                    retriable=True,
                    reason=reason,
                    billable_credits=1,
                ),
                trip_breaker=True,
            ) from exc
        except httpx.TransportError as exc:
            reason = self._redact_reason(f"Serper Shopping transport error: {exc}")
            logger.warning("Serper transport failure: %s", reason)
            attempt_credits = 0 if isinstance(exc, httpx.ConnectError) else 1
            raise _SerperAttemptError(
                error=CatalogProviderError(
                    provider="serper",
                    retriable=True,
                    reason=reason,
                    billable_credits=attempt_credits,
                ),
                trip_breaker=True,
            ) from exc
        except httpx.HTTPError as exc:
            reason = self._redact_reason(f"Serper Shopping HTTP error: {exc}")
            logger.warning("Serper HTTP failure: %s", reason)
            raise _SerperAttemptError(
                error=CatalogProviderError(
                    provider="serper",
                    retriable=False,
                    reason=reason,
                    billable_credits=1,
                ),
                trip_breaker=True,
            ) from exc

        if response.status_code < 200 or response.status_code >= 300:
            is_transient = response.status_code in (408, 429) or 500 <= response.status_code < 600
            # Client 4xx errors (other than 408/429) must NOT trip the shared breaker.
            trip_breaker = is_transient or response.status_code >= 500
            reason = f"Serper Shopping API returned HTTP {response.status_code}"
            logger.warning("%s (retriable=%s)", reason, is_transient)
            # 4xx auth/rate-limit rejections happen before search execution (0 credits);
            # 408/5xx failures may have executed upstream (conservatively bill 1 credit).
            attempt_credits = (
                1 if (response.status_code >= 500 or response.status_code == 408) else 0
            )
            retry_after = (
                _parse_retry_after_seconds(
                    response.headers.get("Retry-After"),
                    now=self._clock(),
                )
                if is_transient
                else None
            )
            raise _SerperAttemptError(
                error=CatalogProviderError(
                    provider="serper",
                    retriable=is_transient,
                    reason=reason,
                    billable_credits=attempt_credits,
                ),
                trip_breaker=trip_breaker,
                retry_after_seconds=retry_after,
            )

        try:
            body: Any = response.json()
        except ValueError as exc:
            reason = "Serper Shopping API returned malformed JSON"
            logger.warning("%s", reason)
            raise _SerperAttemptError(
                error=CatalogProviderError(
                    provider="serper",
                    retriable=False,
                    reason=reason,
                    billable_credits=1,
                ),
                trip_breaker=True,
            ) from exc

        attempt_credits = _parse_serper_credits(body)
        if not isinstance(body, dict) or not isinstance(body.get("shopping"), list):
            reason = "Serper Shopping API response missing list 'shopping' field"
            logger.warning("%s", reason)
            raise _SerperAttemptError(
                error=CatalogProviderError(
                    provider="serper",
                    retriable=False,
                    reason=reason,
                    billable_credits=attempt_credits,
                ),
                trip_breaker=True,
            )

        raw_fetched_at = self._clock()
        if raw_fetched_at.tzinfo is None or raw_fetched_at.utcoffset() is None:
            raise _SerperAttemptError(
                error=CatalogProviderError(
                    provider="serper",
                    retriable=False,
                    reason="SerperShoppingProvider clock must return a timezone-aware datetime",
                    billable_credits=attempt_credits,
                ),
                trip_breaker=False,
            )
        fetched_at = raw_fetched_at.astimezone(UTC)

        seen_offer_ids: set[str] = set()
        offers: list[ProductOffer] = []
        drop_counts = {
            "dropped_invalid": 0,
            "dropped_store_or_host": 0,
            "dropped_price_or_currency": 0,
            "dropped_url": 0,
        }
        raw_items = body["shopping"]
        for raw_item in raw_items:
            offer = self._parse_item(
                raw_item,
                country=intent.country,
                store_filter=intent.store,
                market=market,
                seen_offer_ids=seen_offer_ids,
                fetched_at=fetched_at,
                drop_counts=drop_counts,
            )
            if offer is not None:
                offers.append(offer)

        logger.debug(
            "serper_parse_summary",
            extra={
                "country": intent.country.value,
                "store": intent.store.value,
                "raw_items": len(raw_items),
                "parsed_offers": len(offers),
                "credits": attempt_credits,
                **drop_counts,
            },
        )

        return CatalogSearchResult(
            offers=offers,
            source_mode=CatalogSourceMode.LIVE,
            cache_hit=False,
            billable_credits=attempt_credits,
        )

    async def search_offers(self, intent: SearchIntent) -> CatalogSearchResult:
        """Issue Serper Shopping POST with deadline budget, breaker lease, and <=1 retry."""
        viable, attempt1_timeout = resolve_stage_timeout(self._timeout_seconds)
        if not viable:
            raise CatalogProviderError(
                provider="serper",
                retriable=True,
                reason="Serper skipped: request deadline budget exhausted",
                billable_credits=0,
            )

        lease: BreakerLease | None = None
        if self._circuit_breaker is not None:
            lease = self._circuit_breaker.acquire_lease()
            if not lease.allowed:
                raise CatalogProviderError(
                    provider="serper",
                    retriable=True,
                    reason="serper circuit breaker is open",
                    billable_credits=0,
                )
        is_half_open_probe = lease.is_probe if lease is not None else False

        market = MARKET_REGISTRY[intent.country]
        query = self._build_query(intent, market)

        request_payload = {
            "q": query,
            "gl": market.serper_gl,
            "hl": intent.language,
            "num": self._num_results,
        }

        total_credits = 0
        outcome_recorded = False
        try:
            try:
                result = await self._execute_single_request(
                    request_payload,
                    intent=intent,
                    market=market,
                    timeout_seconds=attempt1_timeout,
                )
                total_credits += result.billable_credits
            except _SerperAttemptError as first_attempt:
                first_exc = first_attempt.error
                total_credits += first_exc.billable_credits
                budget = get_current_deadline_budget()
                eligible_for_retry = (
                    first_exc.retriable and self._max_retries >= 1 and not is_half_open_probe
                )
                # Keep full min_viable_retry_seconds (0.80s) for all normal timeouts (>= 0.80s);
                # only scale down when a caller configures a smaller stage timeout so
                # stage_timeout(timeout_seconds, min_viable) remains mathematically feasible.
                effective_min_viable = (
                    self._min_viable_retry_seconds
                    if self._timeout_seconds >= self._min_viable_retry_seconds
                    else min(self._min_viable_retry_seconds, self._timeout_seconds * 0.5)
                )
                backoff_delay = 0.0
                if eligible_for_retry:
                    if first_attempt.retry_after_seconds is not None:
                        backoff_delay = min(
                            first_attempt.retry_after_seconds,
                            self._max_retry_after_seconds,
                        )
                    else:
                        backoff_delay = self._jitter_fn(
                            self._retry_backoff_min_seconds,
                            self._retry_backoff_max_seconds,
                        )
                        if self._timeout_seconds < self._min_viable_retry_seconds:
                            backoff_delay = min(backoff_delay, self._timeout_seconds * 0.25)
                    backoff_delay = max(0.0, float(backoff_delay))

                retry_budget_viable = True
                if eligible_for_retry and budget is not None:
                    remaining_now = budget.remaining()
                    if (
                        remaining_now < effective_min_viable
                        or (remaining_now - backoff_delay) < effective_min_viable
                    ):
                        retry_budget_viable = False

                if not (eligible_for_retry and retry_budget_viable):
                    if self._circuit_breaker is not None and first_attempt.trip_breaker:
                        self._circuit_breaker.record_failure(lease)
                        outcome_recorded = True
                    raise first_exc from first_attempt.__cause__

                if backoff_delay > 0.0:
                    await self._sleep(backoff_delay)

                retry_timeout = (
                    budget.stage_timeout(
                        self._timeout_seconds,
                        min_viable_seconds=effective_min_viable,
                    )
                    if budget is not None
                    else self._timeout_seconds
                )
                if retry_timeout is None:
                    if self._circuit_breaker is not None and first_attempt.trip_breaker:
                        self._circuit_breaker.record_failure(lease)
                        outcome_recorded = True
                    raise first_exc from first_attempt.__cause__

                logger.warning(
                    "Serper call failed (%s); retrying once after %.3fs within %.2fs budget",
                    first_exc.reason,
                    backoff_delay,
                    retry_timeout,
                )
                try:
                    result = await self._execute_single_request(
                        request_payload,
                        intent=intent,
                        market=market,
                        timeout_seconds=retry_timeout,
                    )
                    total_credits += result.billable_credits
                except _SerperAttemptError as second_attempt:
                    second_exc = second_attempt.error
                    total_credits += second_exc.billable_credits
                    if self._circuit_breaker is not None and second_attempt.trip_breaker:
                        self._circuit_breaker.record_failure(lease)
                        outcome_recorded = True
                    raise CatalogProviderError(
                        provider=second_exc.provider,
                        retriable=second_exc.retriable,
                        reason=second_exc.reason,
                        billable_credits=total_credits,
                    ) from second_exc

            if self._circuit_breaker is not None:
                self._circuit_breaker.record_success(lease)
                outcome_recorded = True
            if result.billable_credits != total_credits:
                return result.model_copy(update={"billable_credits": total_credits})
            return result
        finally:
            if not outcome_recorded and self._circuit_breaker is not None:
                self._circuit_breaker.release_probe(lease)
