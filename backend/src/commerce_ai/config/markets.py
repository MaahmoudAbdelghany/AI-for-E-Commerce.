"""Regional market definitions and strict store URL / merchant attribution rules."""

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from urllib.parse import parse_qs, unquote, urlsplit

from commerce_ai.domain.errors import OfferValidationError
from commerce_ai.domain.models import CountryCode, CurrencyCode, StoreId

_ARABIC_DIACRITICS_RE = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED\u0640]")
_ARABIC_MERCHANT_FOLD = str.maketrans(
    {
        "\u0622": "\u0627",  # آ -> ا
        "\u0623": "\u0627",  # أ -> ا
        "\u0625": "\u0627",  # إ -> ا
        "\u0671": "\u0627",  # ٱ -> ا
        "\u0629": "\u0647",  # ة -> ه
        "\u0649": "\u064a",  # ى -> ي
    }
)
_BARE_AMAZON_LABELS = frozenset({"amazon", "امازون"})
_BARE_NOON_LABELS = frozenset({"noon", "نون"})
_SUB_SELLER_DELIMITER_RE = re.compile(r"[-/|()\[\]]")

_GOOGLE_REDIRECT_PARAMS = frozenset(
    {"url", "adurl", "dest", "u", "continue", "redir", "redirect", "target", "goto", "next"}
)
_GOOGLE_DISALLOWED_FIRST_SEGMENTS = frozenset({"url", "aclk", "imgres"})
_URL_SCHEME_PREFIXES = ("http://", "https://", "//", "ftp://", "javascript:", "vbscript:", "data:")

_ALLOWED_IMAGE_CDN_EXACT_HOSTS = frozenset(
    {
        "m.media-amazon.com",
        "images-na.ssl-images-amazon.com",
        "images-eu.ssl-images-amazon.com",
        "images-fe.ssl-images-amazon.com",
        "images-cn.ssl-images-amazon.com",
        "lh3.googleusercontent.com",
        "shopping.googleusercontent.com",
    }
)
_ALLOWED_IMAGE_CDN_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^[a-z0-9-]+\.nooncdn\.com$"),
    re.compile(r"^encrypted-tbn[0-9]+\.gstatic\.com$"),
    re.compile(r"^(?:lh[3-6]|shopping)\.googleusercontent\.com$"),
)


def _normalize_merchant_label(label: str) -> str:
    """Normalize merchant attribution labels with Arabic folding while preserving host dots."""
    folded = unicodedata.normalize("NFKC", label).strip().lower()
    folded = _ARABIC_DIACRITICS_RE.sub("", folded)
    folded = folded.translate(_ARABIC_MERCHANT_FOLD)
    collapsed = re.sub(r"[\s\-_()/]+", " ", folded)
    return " ".join(collapsed.split())


def is_allowed_image_cdn_host(host: str) -> bool:
    """Return True iff host is on the verified HTTPS marketplace/Google image CDN allowlist."""
    normalized = host.strip().lower().rstrip(".")
    if not normalized:
        return False
    if normalized in _ALLOWED_IMAGE_CDN_EXACT_HOSTS:
        return True
    return any(pattern.fullmatch(normalized) is not None for pattern in _ALLOWED_IMAGE_CDN_PATTERNS)


def validate_image_cdn_url(url: str) -> str:
    """Validate that image_url is a clean HTTPS URL hosted on an allowlisted image CDN."""
    if not url:
        raise OfferValidationError("image_url must not be empty")
    if has_control_or_whitespace(url):
        raise OfferValidationError("image_url must not contain whitespace or control characters")
    if "\\" in url:
        raise OfferValidationError("image_url must not contain backslashes")
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise OfferValidationError("image_url must be a valid https:// URL") from exc
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise OfferValidationError("image_url must be a valid https:// URL")
    if parsed.username is not None or parsed.password is not None:
        raise OfferValidationError("image_url must not contain embedded credentials")
    if port not in (None, 443):
        raise OfferValidationError("image_url must use standard HTTPS port")
    host = parsed.hostname.lower().rstrip(".")
    if not is_allowed_image_cdn_host(host):
        raise OfferValidationError(f"image_url host {host!r} is not on the allowed image CDN list")
    return url


@dataclass(frozen=True, slots=True)
class MarketConfig:
    """Regional market rules for currency, Serper geolocation, and verified store links."""

    country: CountryCode
    currency: CurrencyCode
    serper_gl: str
    amazon_domains: tuple[str, ...]
    noon_host: str
    noon_path_prefixes: tuple[str, ...]
    google_shopping_domains: tuple[str, ...]
    amazon_merchant_attributions: tuple[str, ...]
    noon_merchant_attributions: tuple[str, ...]

    def matches_merchant_attribution(
        self,
        store: StoreId,
        merchant_attribution: str | None,
        *,
        local_currency_verified: bool = False,
    ) -> bool:
        """Return True iff merchant_attribution identifies the regional store safely.

        Bare country-unqualified labels (``amazon``/``امازون``, ``noon``/``نون``/``noon.com``)
        are accepted ONLY when ``local_currency_verified=True`` and contain zero sub-seller
        delimiters (blocking ``Amazon - <seller>`` and similar third-party spoofing).
        """
        if merchant_attribution is None:
            return False
        raw = merchant_attribution.strip()
        if not raw:
            return False
        normalized = _normalize_merchant_label(raw)
        if not normalized:
            return False

        # Reject sub-seller attributions like "Amazon - Seller" or trailing delimiters ("Amazon -").
        has_sub_seller_delimiter = _SUB_SELLER_DELIMITER_RE.search(raw) is not None

        allowed = (
            self.amazon_merchant_attributions
            if store == StoreId.AMAZON
            else self.noon_merchant_attributions
        )
        if not has_sub_seller_delimiter and any(
            _normalize_merchant_label(entry) == normalized for entry in allowed
        ):
            return True

        if local_currency_verified and not has_sub_seller_delimiter:
            bare_labels = _BARE_AMAZON_LABELS if store == StoreId.AMAZON else _BARE_NOON_LABELS
            if normalized in bare_labels:
                return True

        return False


MARKET_REGISTRY: Mapping[CountryCode, MarketConfig] = MappingProxyType(
    {
        CountryCode.EG: MarketConfig(
            country=CountryCode.EG,
            currency=CurrencyCode.EGP,
            serper_gl="eg",
            amazon_domains=("amazon.eg", "www.amazon.eg"),
            noon_host="noon.com",
            noon_path_prefixes=("/egypt",),
            google_shopping_domains=(
                "google.com",
                "www.google.com",
                "google.com.eg",
                "www.google.com.eg",
            ),
            amazon_merchant_attributions=(
                "amazon.eg",
                "www.amazon.eg",
                "amazon eg",
                "amazon egypt",
                "amazon.com.eg",
                "أمازون مصر",
                "امازون مصر",
            ),
            noon_merchant_attributions=(
                "noon.com",
                "www.noon.com",
                "noon eg",
                "noon egypt",
                "noon.com egypt",
                "نون مصر",
            ),
        ),
        CountryCode.SA: MarketConfig(
            country=CountryCode.SA,
            currency=CurrencyCode.SAR,
            serper_gl="sa",
            amazon_domains=("amazon.sa", "www.amazon.sa"),
            noon_host="noon.com",
            noon_path_prefixes=("/saudi",),
            google_shopping_domains=(
                "google.com",
                "www.google.com",
                "google.com.sa",
                "www.google.com.sa",
            ),
            amazon_merchant_attributions=(
                "amazon.sa",
                "www.amazon.sa",
                "amazon sa",
                "amazon saudi",
                "amazon saudi arabia",
                "amazon ksa",
                "أمازون السعودية",
                "امازون السعودية",
            ),
            noon_merchant_attributions=(
                "noon.com",
                "www.noon.com",
                "noon sa",
                "noon saudi",
                "noon saudi arabia",
                "noon ksa",
                "noon.com saudi",
                "نون السعودية",
            ),
        ),
        CountryCode.AE: MarketConfig(
            country=CountryCode.AE,
            currency=CurrencyCode.AED,
            serper_gl="ae",
            amazon_domains=("amazon.ae", "www.amazon.ae"),
            noon_host="noon.com",
            noon_path_prefixes=("/uae",),
            google_shopping_domains=(
                "google.com",
                "www.google.com",
                "google.ae",
                "www.google.ae",
            ),
            amazon_merchant_attributions=(
                "amazon.ae",
                "www.amazon.ae",
                "amazon ae",
                "amazon uae",
                "amazon emirates",
                "amazon united arab emirates",
                "أمازون الإمارات",
                "امازون الامارات",
            ),
            noon_merchant_attributions=(
                "noon.com",
                "www.noon.com",
                "noon ae",
                "noon uae",
                "noon emirates",
                "noon dubai",
                "noon.com uae",
                "نون الإمارات",
            ),
        ),
    }
)


def has_control_or_whitespace(value: str) -> bool:
    """Return True if value contains whitespace or ASCII control characters."""
    return any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def _normalize_and_validate_path_segments(raw_path: str) -> tuple[str, ...]:
    """Reject path-confusion payloads and return lowercased normalized segments."""
    if ";" in raw_path or "\\" in raw_path:
        raise OfferValidationError("Offer URL path contains disallowed characters")
    lower_raw = raw_path.lower()
    if "%2f" in lower_raw or "%5c" in lower_raw or "%3b" in lower_raw:
        raise OfferValidationError("Offer URL path must not contain encoded delimiters")

    segments: list[str] = []
    for raw_seg in raw_path.split("/"):
        if raw_seg == "":
            continue
        once = unquote(raw_seg)
        twice = unquote(once)
        for candidate in (raw_seg, once, twice):
            if candidate in {".", ".."}:
                raise OfferValidationError("Offer URL path must not contain traversal segments")
            if any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch in "/\\;" for ch in candidate):
                raise OfferValidationError("Offer URL path contains disallowed characters")
        segments.append(once.lower())
    return tuple(segments)


def _matches_noon_path(segments: tuple[str, ...], prefixes: tuple[str, ...]) -> bool:
    if not segments:
        return False
    first_segment = segments[0]
    for prefix in prefixes:
        clean_prefix = prefix.lstrip("/").lower()
        if first_segment == clean_prefix or (
            first_segment.startswith(f"{clean_prefix}-")
            and len(first_segment) > len(clean_prefix) + 1
        ):
            return True
    return False


def _validate_google_shopping_path_and_query(
    segments: tuple[str, ...],
    raw_query: str,
    url: str,
) -> None:
    """Strictly allow Google Shopping product/overlay URLs and block all open redirects."""
    if not segments or segments[0] in _GOOGLE_DISALLOWED_FIRST_SEGMENTS:
        raise OfferValidationError(
            f"Google URL {url!r} uses a disallowed path instead of Google Shopping"
        )

    # Parse both '&' and ';' parameter separators so semicolon smuggling cannot hide redirects.
    params: dict[str, list[str]] = {}
    for chunk in raw_query.split(";"):
        if not chunk:
            continue
        for raw_key, raw_vals in parse_qs(chunk, keep_blank_values=True).items():
            params.setdefault(raw_key.strip().lower(), []).extend(raw_vals)

    for key in params:
        if key in _GOOGLE_REDIRECT_PARAMS:
            raise OfferValidationError(
                f"Google Shopping URL {url!r} contains disallowed redirect parameter {key!r}"
            )

    for q_val in params.get("q", ()):
        decoded_once = unquote(q_val).strip().lower()
        decoded_twice = unquote(decoded_once).strip().lower()
        for candidate in (q_val.strip().lower(), decoded_once, decoded_twice):
            if candidate.startswith(_URL_SCHEME_PREFIXES) or "://" in candidate:
                raise OfferValidationError(
                    f"Google Shopping URL {url!r} contains a URL redirect payload in 'q'"
                )

    is_product_path = len(segments) >= 3 and segments[0] == "shopping" and segments[1] == "product"
    if is_product_path:
        return

    if segments == ("search",):
        ibp_vals = [v.strip().lower() for v in params.get("ibp", ())]
        tbm_vals = [v.strip().lower() for v in params.get("tbm", ())]
        udm_vals = [v.strip().lower() for v in params.get("udm", ())]
        has_shopping_overlay = (
            any(v == "oshop" or v.startswith("oshop,") for v in ibp_vals)
            or "shop" in tbm_vals
            or "28" in udm_vals
        )
        if has_shopping_overlay:
            return

    raise OfferValidationError(
        f"Google URL {url!r} must target /shopping/product/<id> or a Google Shopping overlay"
    )


def _validate_regional_offer_url(
    url: str,
    *,
    country: CountryCode,
    store: StoreId,
    merchant_attribution: str | None = None,
    require_attribution_for_google: bool = True,
    local_currency_verified: bool = False,
) -> str:
    """Internal URL validator supporting optional Google attribution skip on JSON reload."""
    if not url:
        raise OfferValidationError("Offer URL must not be empty")
    if has_control_or_whitespace(url):
        raise OfferValidationError("Offer URL must not contain whitespace or control characters")
    if "\\" in url:
        raise OfferValidationError("Offer URL must not contain backslashes")

    try:
        parsed = urlsplit(url)
        _ = parsed.port
    except ValueError as exc:
        raise OfferValidationError("Offer URL is malformed") from exc

    if parsed.scheme.lower() != "https":
        raise OfferValidationError(f"Offer URL must use https:// (got {parsed.scheme!r})")
    if parsed.username is not None or parsed.password is not None:
        raise OfferValidationError("Offer URL must not contain embedded credentials")

    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        raise OfferValidationError("Offer URL must include a valid hostname")

    market = MARKET_REGISTRY.get(country)
    if market is None:
        raise OfferValidationError(f"Unsupported country code: {country!r}")

    segments = _normalize_and_validate_path_segments(parsed.path)

    if store == StoreId.AMAZON and host in market.amazon_domains:
        return url

    noon_hosts = (market.noon_host, f"www.{market.noon_host}")
    if (
        store == StoreId.NOON
        and host in noon_hosts
        and _matches_noon_path(segments, market.noon_path_prefixes)
    ):
        return url

    if host in market.google_shopping_domains:
        _validate_google_shopping_path_and_query(segments, parsed.query, url)
        if require_attribution_for_google and not market.matches_merchant_attribution(
            store,
            merchant_attribution,
            local_currency_verified=local_currency_verified,
        ):
            raise OfferValidationError(
                f"Google Shopping URL for {country.value}/{store.value} requires matching "
                f"regional merchant attribution (got {merchant_attribution!r})"
            )
        return url

    raise OfferValidationError(
        f"Offer URL host {host!r} is not an authorized {store.value} or Google Shopping "
        f"endpoint for market {country.value}"
    )


def validate_regional_offer_url(
    url: str,
    *,
    country: CountryCode,
    store: StoreId,
    merchant_attribution: str | None = None,
    local_currency_verified: bool = False,
) -> str:
    """Validate an HTTPS regional Noon/Amazon or attributed Google Shopping offer URL."""
    return _validate_regional_offer_url(
        url,
        country=country,
        store=store,
        merchant_attribution=merchant_attribution,
        require_attribution_for_google=True,
        local_currency_verified=local_currency_verified,
    )
