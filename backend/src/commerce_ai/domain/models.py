"""Pure marketplace domain enums and validated value/search/agent schemas."""

import hashlib
import re
import unicodedata
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from enum import StrEnum
from typing import Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    PrivateAttr,
    TypeAdapter,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic import ValidationError as PydanticValidationError

from commerce_ai.domain.errors import OfferValidationError

_CENTS = Decimal("0.01")
MAX_BUDGET_DECIMAL = Decimal("10000000.00")
MAX_OFFER_TITLE_LENGTH = 200
_HTTP_URL_ADAPTER: TypeAdapter[HttpUrl] = TypeAdapter(HttpUrl)
_TITLE_WHITESPACE_CONTROL_RE = re.compile(r"[\t\r\n\f\v\u0085\u2028\u2029]+")
_TITLE_EMBEDDED_URL_RE = re.compile(
    r"(?:(?:https?|ftp)://\S+|(?:javascript|vbscript|data):[^\s]+|"
    r"(?<!\w)www\.[^\s]+|(?<!:)(?<!\w)//[a-z0-9.-]+\.[a-z]{2,}\S*)",
    re.IGNORECASE,
)


def sanitize_offer_title(value: str, *, max_length: int = MAX_OFFER_TITLE_LENGTH) -> str:
    """Sanitize external offer titles by stripping Cc/Cf/bidi chars, URLs, and excess length."""
    spaced = _TITLE_WHITESPACE_CONTROL_RE.sub(" ", value)
    filtered = "".join(ch for ch in spaced if unicodedata.category(ch) not in {"Cc", "Cf", "Cs"})
    without_urls = _TITLE_EMBEDDED_URL_RE.sub(" ", filtered)
    collapsed = " ".join(without_urls.split())
    if max_length > 0 and len(collapsed) > max_length:
        collapsed = collapsed[:max_length].rstrip()
    return collapsed


def _normalize_optional_utc_datetime(value: Any, *, field_name: str) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, (bool, int, float)):
        raise OfferValidationError(
            f"{field_name} must be an ISO-8601 timestamp or timezone-aware datetime"
        )
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        raw = value.strip()
        if not raw:
            raise OfferValidationError(f"{field_name} must not be empty")
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError as exc:
            raise OfferValidationError(f"{field_name} must be a valid ISO-8601 timestamp") from exc
    else:
        raise OfferValidationError(
            f"{field_name} must be an ISO-8601 timestamp or timezone-aware datetime"
        )
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise OfferValidationError(f"{field_name} must be timezone-aware")
    return parsed.astimezone(UTC)


def _has_control_or_whitespace(value: str) -> bool:
    return any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def _validate_clean_url_input(value: Any, *, field_name: str) -> str:
    if isinstance(value, HttpUrl):
        raw = str(value)
    elif isinstance(value, str):
        raw = value
    else:
        raise OfferValidationError(f"{field_name} must be a string URL")
    if not raw:
        raise OfferValidationError(f"{field_name} must not be empty")
    if _has_control_or_whitespace(raw):
        raise OfferValidationError(
            f"{field_name} must not contain whitespace or control characters"
        )
    if "\\" in raw:
        raise OfferValidationError(f"{field_name} must not contain backslashes")
    try:
        _HTTP_URL_ADAPTER.validate_python(raw)
    except PydanticValidationError as exc:
        raise OfferValidationError(f"{field_name} must be a valid HTTP(S) URL") from exc
    return raw


_ARABIC_DIACRITICS_RE = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED\u0640]")
_ARABIC_ORTHOGRAPHY_TRANS = str.maketrans(
    {
        "\u0622": "\u0627",  # آ -> ا
        "\u0623": "\u0627",  # أ -> ا
        "\u0625": "\u0627",  # إ -> ا
        "\u0671": "\u0627",  # ٱ -> ا
        "\u0629": "\u0647",  # ة -> ه
        "\u0649": "\u064a",  # ى -> ي
        **dict(zip("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789", strict=True)),
    }
)
_NON_ALNUM_ARABIC_RE = re.compile(r"[^a-z0-9\u0621-\u064A\u0660-\u0669\u06F0-\u06F9]+")


class CountryCode(StrEnum):
    """Supported target regional markets."""

    EG = "EG"
    SA = "SA"
    AE = "AE"


class CurrencyCode(StrEnum):
    """Official currencies paired 1-to-1 with supported markets."""

    EGP = "EGP"
    SAR = "SAR"
    AED = "AED"


class StoreId(StrEnum):
    """Supported regional marketplace identifiers."""

    NOON = "noon"
    AMAZON = "amazon"


class StoreFilter(StrEnum):
    """Search store scope filter."""

    NOON = "noon"
    AMAZON = "amazon"
    BOTH = "both"


class CatalogSourceMode(StrEnum):
    """Provenance of returned catalog offers."""

    SEED = "seed"
    LIVE = "live"


class TurnAction(StrEnum):
    """Classified conversational action for a user turn."""

    SEARCH = "search"
    COMPARE = "compare"
    CLARIFY = "clarify"
    OFF_TOPIC = "off_topic"
    REFUSE = "refuse"


class TurnStatus(StrEnum):
    """Final execution status returned for a conversational turn."""

    OK = "ok"
    CLARIFY = "clarify"
    OFF_TOPIC = "off_topic"
    REFUSED = "refused"
    DEGRADED = "degraded"


class IntentScope(StrEnum):
    """Internal conversational scope classification produced inside Call #1."""

    SHOPPING = "shopping"
    OUT_OF_SCOPE = "out_of_scope"
    STORE_SUPPORT = "store_support"


class FeedbackRating(StrEnum):
    """Binary user feedback rating for an assistant turn."""

    UP = "up"
    DOWN = "down"


def _validate_positive_currency_decimal(
    value: Decimal,
    *,
    field_name: str,
    max_value: Decimal | None = None,
) -> Decimal:
    """Validate finiteness, positive sign, optional upper bound, and 2-decimal quantization."""
    try:
        if not value.is_finite():
            raise OfferValidationError(f"{field_name} must be a finite Decimal")
        if value <= Decimal("0"):
            raise OfferValidationError(f"{field_name} must be greater than 0")
        if max_value is not None and value > max_value:
            raise OfferValidationError(f"{field_name} must be <= {max_value}")
        quantized = value.quantize(_CENTS, rounding=ROUND_HALF_UP)
    except OfferValidationError:
        raise
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise OfferValidationError(f"{field_name} must be a valid currency amount") from exc

    if quantized <= Decimal("0.00"):
        raise OfferValidationError(f"{field_name} must remain greater than 0.00 after quantization")
    if max_value is not None and quantized > max_value:
        raise OfferValidationError(f"{field_name} must be <= {max_value}")
    return quantized


def _require_non_empty_text(value: str, *, field_name: str) -> str:
    """Trim text and reject empty or whitespace-only values."""
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} must not be empty")
    return cleaned


class ProductOffer(BaseModel):
    """Verified marketplace offer grounded in a specific regional market and store."""

    model_config = ConfigDict(extra="forbid")

    offer_id: str
    title: str
    price: Decimal
    currency: CurrencyCode
    store: StoreId
    country: CountryCode
    url: str
    rating: float | None = Field(default=None, ge=0.0, le=5.0, allow_inf_nan=False)
    review_count: int = Field(default=0, ge=0)
    image_url: str | None = None
    in_stock: bool = True
    fetched_at: datetime | None = None
    _google_attribution_verified: bool = PrivateAttr(default=False)

    @field_validator("offer_id")
    @classmethod
    def _validate_offer_id(cls, value: str) -> str:
        return _require_non_empty_text(value, field_name="offer_id")

    @field_validator("title")
    @classmethod
    def _validate_title(cls, value: str) -> str:
        sanitized = sanitize_offer_title(value)
        if not sanitized:
            raise ValueError("title must not be empty")
        return sanitized

    @field_validator("price")
    @classmethod
    def _validate_price(cls, value: Decimal) -> Decimal:
        return _validate_positive_currency_decimal(value, field_name="price")

    @field_validator("url", mode="before")
    @classmethod
    def _validate_url_syntax(cls, value: Any) -> str:
        return _validate_clean_url_input(value, field_name="url")

    @field_validator("image_url", mode="before")
    @classmethod
    def _validate_image_url(cls, value: Any) -> str | None:
        if value is None:
            return None
        from commerce_ai.config.markets import validate_image_cdn_url

        raw = _validate_clean_url_input(value, field_name="image_url")
        return validate_image_cdn_url(raw)

    @field_validator("fetched_at", mode="before")
    @classmethod
    def _validate_fetched_at(cls, value: Any) -> datetime | None:
        return _normalize_optional_utc_datetime(value, field_name="fetched_at")

    @model_validator(mode="after")
    def _validate_market_and_url(self, info: ValidationInfo) -> Self:
        # Local import prevents a top-level import cycle with commerce_ai.config.markets.
        from commerce_ai.config.markets import MARKET_REGISTRY, _validate_regional_offer_url

        market = MARKET_REGISTRY[self.country]
        if self.currency != market.currency:
            raise OfferValidationError(
                f"Currency {self.currency.value} does not match country "
                f"{self.country.value} (expected {market.currency.value})"
            )

        context = info.context
        has_attribution_key = isinstance(context, Mapping) and "merchant_attribution" in context
        raw_attribution = (
            context.get("merchant_attribution") if isinstance(context, Mapping) else None
        )
        if raw_attribution is not None and not isinstance(raw_attribution, str):
            raise OfferValidationError("merchant_attribution context value must be a string")

        local_currency_verified = (
            isinstance(context, Mapping) and context.get("local_currency_verified") is True
        )

        allow_cached_google = (
            isinstance(context, Mapping)
            and context.get("allow_verified_google_shopping_from_cache") is True
            and not has_attribution_key
        )
        # Never bypass attribution on arbitrary JSON payloads; only allow verified in-memory
        # offers (e.g. wrapped in RankedOffer) or explicit trusted cache deserialization.
        require_attribution = has_attribution_key or (
            not self._google_attribution_verified and not allow_cached_google
        )
        self.url = _validate_regional_offer_url(
            self.url,
            country=self.country,
            store=self.store,
            merchant_attribution=raw_attribution,
            require_attribution_for_google=require_attribution,
            local_currency_verified=local_currency_verified,
        )
        self._google_attribution_verified = True
        return self


class SearchIntent(BaseModel):
    """Normalized shopper search query and constraints."""

    model_config = ConfigDict(extra="forbid")

    query: str
    country: CountryCode
    store: StoreFilter = StoreFilter.BOTH
    max_budget: Decimal | None = Field(
        default=None,
        le=MAX_BUDGET_DECIMAL,
        allow_inf_nan=False,
    )
    min_rating: float | None = Field(default=None, ge=0.0, le=5.0, allow_inf_nan=False)
    exclude_keywords: tuple[str, ...] = ()
    include_accessories: bool = False
    language: Literal["ar", "en"] = "ar"

    @field_validator("query")
    @classmethod
    def _validate_query(cls, value: str) -> str:
        return _require_non_empty_text(value, field_name="query")

    @field_validator("max_budget")
    @classmethod
    def _validate_max_budget(cls, value: Decimal | None) -> Decimal | None:
        if value is None:
            return None
        return _validate_positive_currency_decimal(
            value,
            field_name="max_budget",
            max_value=MAX_BUDGET_DECIMAL,
        )

    def _query_slug(self) -> str:
        normalized = unicodedata.normalize("NFKC", self.query).lower()
        without_diacritics = _ARABIC_DIACRITICS_RE.sub("", normalized)
        folded = without_diacritics.translate(_ARABIC_ORTHOGRAPHY_TRANS)
        slug = _NON_ALNUM_ARABIC_RE.sub("-", folded).strip("-")
        if not slug:
            digest = hashlib.sha256(self.query.strip().encode("utf-8")).hexdigest()[:8]
            return f"q-{digest}"
        return slug

    def catalog_cache_key(self) -> str:
        """Return canonical lowercase '{country}:{store}:{language}:{slug}' catalog cache key."""
        return (
            f"{self.country.value.lower()}:{self.store.value.lower()}:"
            f"{self.language.lower()}:{self._query_slug()}"
        )

    def normalized_cache_key(self) -> str:
        """Return canonical '{country}:{store}:{language}:{slug}:{budget}:{min_rating}' key."""
        budget_part = f"{self.max_budget:.2f}" if self.max_budget is not None else "none"
        rating_part = f"{self.min_rating:.2f}" if self.min_rating is not None else "none"
        return f"{self.catalog_cache_key()}:{budget_part}:{rating_part}"


class RankedOffer(BaseModel):
    """Single scored offer in the Top-K recommendation output."""

    model_config = ConfigDict(extra="forbid")

    rank: int = Field(ge=1, le=3)
    offer: ProductOffer
    value_score: float = Field(ge=0.0, le=100.0, allow_inf_nan=False)
    price_norm: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)
    bayesian_rating: float = Field(ge=0.0, le=5.0, allow_inf_nan=False)
    match_reasons: tuple[str, ...] = ()


class RankingResult(BaseModel):
    """Complete deterministic ranking result including filter counts and degradation status."""

    model_config = ConfigDict(extra="forbid")

    ranked_offers: list[RankedOffer]
    total_candidates: int = Field(ge=0)
    filtered_accessories_count: int = Field(ge=0)
    filtered_outliers_count: int = Field(ge=0)
    degraded_fewer_than_k: bool


class CatalogSearchResult(BaseModel):
    """Catalog search response carrying provenance, cache, and credit-billing metadata.

    ``billable_credits`` is normalized to ``0`` whenever ``cache_hit`` is ``True``
    or ``source_mode == CatalogSourceMode.SEED``.
    """

    model_config = ConfigDict(extra="forbid")

    offers: list[ProductOffer]
    source_mode: CatalogSourceMode
    cache_hit: bool = False
    billable_credits: int = Field(default=1, ge=0)

    @model_validator(mode="after")
    def _normalize_billable_credits(self) -> Self:
        if self.cache_hit or self.source_mode == CatalogSourceMode.SEED:
            self.billable_credits = 0
        return self


class LLMMessage(BaseModel):
    """Single role-tagged message passed to an LLM completion port."""

    model_config = ConfigDict(extra="forbid")

    role: Literal["system", "user", "assistant"]
    content: str


class LLMRequest(BaseModel):
    """Bounded completion request dispatched to an LLMClient adapter."""

    model_config = ConfigDict(extra="forbid")

    messages: tuple[LLMMessage, ...] = Field(min_length=1)
    max_tokens: int = Field(default=350, ge=1, le=1024)
    temperature: float = Field(default=0.0, ge=0.0, le=1.0, allow_inf_nan=False)
    json_mode: bool = False
    json_schema: dict[str, Any] | None = None
    task_name: str = "general"


class LLMCallUsage(BaseModel):
    """Internal per-call LLM token, latency, and routing metadata for LLMOps tracing.

    ``reasoning_tokens`` is informational only; it is ALREADY included in ``output_tokens``.
    NEVER add ``reasoning_tokens`` on top of ``output_tokens`` when computing billing costs.
    """

    model_config = ConfigDict(extra="forbid")

    task_name: str
    provider: str
    model: str
    input_tokens: int = Field(default=0, ge=0)
    cached_input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    reasoning_tokens: int = Field(
        default=0,
        ge=0,
        description=(
            "Informational only; already included in output_tokens. "
            "Never add reasoning_tokens on top of output_tokens when billing."
        ),
    )
    latency_ms: float = Field(default=0.0, ge=0.0, allow_inf_nan=False)
    used_fallback_model: bool = False
    guardrail_fallback: bool = False


class LLMResponse(BaseModel):
    """Completion output and usage telemetry returned by an LLMClient adapter.

    ``reasoning_tokens`` is informational only; it is ALREADY included in ``output_tokens``.
    NEVER add ``reasoning_tokens`` on top of ``output_tokens`` when computing billing costs.
    """

    model_config = ConfigDict(extra="forbid")

    content: str
    provider: str
    model: str
    input_tokens: int = Field(default=0, ge=0)
    cached_input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    reasoning_tokens: int = Field(
        default=0,
        ge=0,
        description=(
            "Informational only; already included in output_tokens. "
            "Never add reasoning_tokens on top of output_tokens when billing."
        ),
    )
    latency_ms: float = Field(default=0.0, ge=0.0, allow_inf_nan=False)
    used_fallback_model: bool = False
    failed_attempts_usage: tuple[LLMCallUsage, ...] = ()


class SessionTurn(BaseModel):
    """Compact conversational turn stored in session memory."""

    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: str
    action: TurnAction | None = None
    created_at_iso: str


class SessionState(BaseModel):
    """Persisted multi-turn shopping session state."""

    model_config = ConfigDict(extra="forbid")

    session_id: str
    market: CountryCode = CountryCode.EG
    last_intent: SearchIntent | None = None
    last_ranked_offers: list[RankedOffer] = Field(default_factory=list)
    turns: list[SessionTurn] = Field(default_factory=list)
    updated_at_epoch: float = Field(default=0.0, ge=0.0, allow_inf_nan=False)

    @field_validator("session_id")
    @classmethod
    def _validate_session_id(cls, value: str) -> str:
        return _require_non_empty_text(value, field_name="session_id")


class TurnTelemetry(BaseModel):
    """Execution cost, cache, fallback, and latency telemetry for a single turn."""

    model_config = ConfigDict(extra="forbid")

    llm_calls: int = Field(default=0, ge=0, le=2)
    catalog_called: bool = False
    catalog_cache_hit: bool = False
    catalog_source_mode: CatalogSourceMode | None = None
    cache_layer: Literal["l2", "l1", "miss"] | None = None
    used_rule_intent_fallback: bool = False
    used_template_summary: bool = False
    degraded_reason: str | None = None
    latency_ms: float = Field(default=0.0, ge=0.0, allow_inf_nan=False)


class CostBreakdown(BaseModel):
    """Deterministic Decimal USD cost breakdown across LLM calls and live catalog search."""

    model_config = ConfigDict(extra="forbid")

    llm_input_cost_usd: Decimal = Field(default=Decimal("0"), ge=Decimal("0"))
    llm_output_cost_usd: Decimal = Field(default=Decimal("0"), ge=Decimal("0"))
    llm_total_cost_usd: Decimal = Field(default=Decimal("0"), ge=Decimal("0"))
    catalog_search_cost_usd: Decimal = Field(default=Decimal("0"), ge=Decimal("0"))
    total_cost_usd: Decimal = Field(default=Decimal("0"), ge=Decimal("0"))
    pricing_fallback: bool = False
    per_call_costs_usd: tuple[Decimal, ...] = ()


class ChatTurnResult(BaseModel):
    """Complete workflow response for a single conversational shopping turn."""

    model_config = ConfigDict(extra="forbid")

    session_id: str
    status: TurnStatus
    reply: str
    action: TurnAction
    active_intent: SearchIntent | None = None
    top_offers: list[RankedOffer] = Field(default_factory=list)
    ranking_result: RankingResult | None = None
    telemetry: TurnTelemetry
    cost: CostBreakdown | None = None
    scope: IntentScope | None = None
    tier_used: str | None = None
    llm_fallback_used: bool = False
    tokens_in: int = Field(default=0, ge=0)
    tokens_cached_in: int = Field(default=0, ge=0)
    tokens_out: int = Field(default=0, ge=0)
    tokens_reasoning: int = Field(default=0, ge=0)
    llm_provider: str = "none"
    llm_model: str | None = None
    stage_latencies_ms: dict[str, float] = Field(default_factory=dict)

    @field_validator("session_id")
    @classmethod
    def _validate_session_id(cls, value: str) -> str:
        return _require_non_empty_text(value, field_name="session_id")


class TurnTraceRecord(BaseModel):
    """Internal telemetry trace payload emitted after one conversational turn."""

    model_config = ConfigDict(extra="forbid")

    request_id: str
    session_id: str
    user_input: str
    action: TurnAction
    status: TurnStatus
    scope: IntentScope | None = None
    tier_used: str | None = None
    language: Literal["ar", "en"]
    country: CountryCode
    intent: SearchIntent | None = None
    llm_calls: tuple[LLMCallUsage, ...] = ()
    cached_input_tokens: int = Field(default=0, ge=0)
    reasoning_tokens: int = Field(default=0, ge=0)
    catalog_called: bool = False
    catalog_cache_hit: bool = False
    catalog_source_mode: CatalogSourceMode | None = None
    catalog_billable_credits: int | None = Field(default=None, ge=0)
    catalog_candidates_count: int = Field(default=0, ge=0)
    top_offers_count: int = Field(default=0, ge=0)
    top_offers_summary: tuple[dict[str, Any], ...] = ()
    filtered_accessories_count: int = Field(default=0, ge=0)
    filtered_outliers_count: int = Field(default=0, ge=0)
    used_rule_intent_fallback: bool = False
    used_template_summary: bool = False
    degraded_reason: str | None = None
    guardrail_reason_code: str | None = None
    cache_layer: Literal["l2", "l1", "miss"] | None = None
    prompt_version: str | None = None
    scoring_version: str | None = None
    scoring_fingerprint: str | None = None
    catalog_version: str | None = None
    breaker_states: dict[str, str] = Field(default_factory=dict)
    stage_latencies_ms: dict[str, float] = Field(default_factory=dict)
    stage_spans: dict[str, tuple[str, str]] = Field(default_factory=dict)
    app_env: str | None = None
    app_release: str | None = None
    latency_ms: float = Field(default=0.0, ge=0.0, allow_inf_nan=False)
    cost: CostBreakdown | None = None


class SearchTraceRecord(BaseModel):
    """Internal telemetry trace payload emitted after one direct zero-LLM search request."""

    model_config = ConfigDict(extra="forbid")

    request_id: str
    intent: SearchIntent
    source_mode: CatalogSourceMode
    cache_hit: bool = False
    total_candidates: int = Field(default=0, ge=0)
    returned_offers_count: int = Field(default=0, ge=0)
    top_offers_summary: tuple[dict[str, Any], ...] = ()
    filtered_accessories_count: int = Field(default=0, ge=0)
    filtered_outliers_count: int = Field(default=0, ge=0)
    degraded_fewer_than_k: bool = False
    scoring_version: str | None = None
    catalog_version: str | None = None
    breaker_states: dict[str, str] = Field(default_factory=dict)
    stage_latencies_ms: dict[str, float] = Field(default_factory=dict)
    app_env: str | None = None
    app_release: str | None = None
    latency_ms: float = Field(default=0.0, ge=0.0, allow_inf_nan=False)
    cost: CostBreakdown | None = None


class QuotaCheckResult(BaseModel):
    """Outcome of one UTC-daily session or IP quota check-and-increment."""

    model_config = ConfigDict(extra="forbid")

    allowed: bool
    current_count: int = Field(ge=0)
    limit: int = Field(ge=0)
    retry_after_seconds: int = Field(default=0, ge=0)
    degraded: bool = False


class SpendCheckResult(BaseModel):
    """Outcome of a UTC-daily LLM + Serper spend cap check."""

    model_config = ConfigDict(extra="forbid")

    spend_cap_active: bool
    cap_exceeded: bool = False
    reason: str | None = None
    current_spend_usd: Decimal = Field(default=Decimal("0"), ge=Decimal("0"))
    cap_usd: Decimal = Field(default=Decimal("0"), ge=Decimal("0"))
    degraded: bool = False


class IntentExtractionResult(BaseModel):
    """Structured result of bilingual intent classification and SearchIntent extraction."""

    model_config = ConfigDict(extra="forbid")

    action: TurnAction
    scope: IntentScope = IntentScope.SHOPPING
    tier_used: Literal["tier0", "tier1", "rule_fallback"] = "tier1"
    intent: SearchIntent | None = None
    language: Literal["ar", "en"] = "ar"
    clarification_question: str | None = None
    used_rule_fallback: bool = False
    llm_calls_used: int = Field(default=0, ge=0, le=1)
    llm_usage: LLMCallUsage | None = None
    failed_attempts_usage: tuple[LLMCallUsage, ...] = ()
    degraded_reason: str | None = None


class TurnStreamEvent(BaseModel):
    """Structured workflow progression milestone emitted during turn execution."""

    model_config = ConfigDict(extra="forbid")

    event: Literal["intent", "offers", "summary"]
    data: dict[str, Any]


class FeedbackRecord(BaseModel):
    """Sanitized user feedback telemetry payload (zero free text or raw session ID)."""

    model_config = ConfigDict(extra="forbid")

    request_id: str
    session_hash: str
    rating: FeedbackRating

    @field_validator("request_id")
    @classmethod
    def _validate_request_id(cls, value: str) -> str:
        return _require_non_empty_text(value, field_name="request_id")

    @field_validator("session_hash")
    @classmethod
    def _validate_session_hash(cls, value: str) -> str:
        return _require_non_empty_text(value, field_name="session_hash")
