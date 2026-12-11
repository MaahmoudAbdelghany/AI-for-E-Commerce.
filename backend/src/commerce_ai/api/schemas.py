"""Strict Pydantic v2 REST request, response, and error contracts."""

import re
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from commerce_ai.domain.models import (
    MAX_BUDGET_DECIMAL,
    CatalogSourceMode,
    CountryCode,
    CurrencyCode,
    FeedbackRating,
    RankedOffer,
    RankingResult,
    SearchIntent,
    StoreFilter,
    StoreId,
    TurnAction,
    TurnStatus,
    TurnTelemetry,
)

_FEEDBACK_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}\Z", re.ASCII)


def _has_control_or_bidi_chars(value: str) -> bool:
    """Return True if value contains ASCII/C1 control, bidi-override/isolate, or Tag chars."""
    for ch in value:
        code = ord(ch)
        if code < 0x20 or 0x7F <= code <= 0x9F:
            return True
        if 0x202A <= code <= 0x202E or 0x2066 <= code <= 0x2069 or 0xE0000 <= code <= 0xE007F:
            return True
    return False


class ChatRequest(BaseModel):
    """Versioned chat turn payload delegating raw message checks to agent guardrails."""

    model_config = ConfigDict(extra="forbid")

    # Raw str lets empty, oversized, injection, and PII inputs reach workflow guardrails -> refused.
    message: str
    country: CountryCode = CountryCode.EG
    store: StoreFilter | None = None
    max_budget: Decimal | None = Field(
        default=None,
        gt=Decimal("0"),
        le=MAX_BUDGET_DECIMAL,
        allow_inf_nan=False,
    )
    language: Literal["ar", "en"] | None = None


class ChatResponse(BaseModel):
    """Structured conversational response wrapping bounded workflow output."""

    model_config = ConfigDict(extra="forbid")

    status: TurnStatus
    reply: str
    action: TurnAction
    active_intent: SearchIntent | None = None
    top_offers: list[RankedOffer] = Field(default_factory=list)
    ranking_result: RankingResult | None = None
    telemetry: TurnTelemetry
    request_id: str


class SearchRequest(BaseModel):
    """Structured direct search payload bypassing LLM extraction (0 LLM calls)."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=500)
    country: CountryCode = CountryCode.EG
    store: StoreFilter = StoreFilter.BOTH
    max_budget: Decimal | None = Field(
        default=None,
        gt=Decimal("0"),
        le=MAX_BUDGET_DECIMAL,
        allow_inf_nan=False,
    )
    min_rating: float | None = Field(default=None, ge=0.0, le=5.0, allow_inf_nan=False)
    include_accessories: bool = False
    language: Literal["ar", "en"] = "ar"

    @field_validator("query")
    @classmethod
    def _validate_query(cls, value: str) -> str:
        if _has_control_or_bidi_chars(value):
            raise ValueError("query must not contain control or bidi characters")
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("query must not be blank")
        return cleaned


class SearchResponse(BaseModel):
    """Deterministic Top-3 search response preserving catalog provenance and cache hit."""

    model_config = ConfigDict(extra="forbid")

    intent: SearchIntent
    ranking_result: RankingResult
    source_mode: CatalogSourceMode
    cache_hit: bool
    latency_ms: float = Field(ge=0.0, allow_inf_nan=False)
    request_id: str


class MarketStoreSchema(BaseModel):
    """Supported regional marketplace store metadata for UI selectors."""

    model_config = ConfigDict(extra="forbid")

    store_id: StoreId
    label_en: str
    label_ar: str
    primary_domain: str


class MarketInfoSchema(BaseModel):
    """Regional market definition pairing currency, geolocation, and stores."""

    model_config = ConfigDict(extra="forbid")

    country: CountryCode
    currency: CurrencyCode
    name_en: str
    name_ar: str
    currency_label_en: str
    currency_label_ar: str
    serper_gl: str
    stores: list[MarketStoreSchema]


class MarketsResponse(BaseModel):
    """Catalog of supported regional markets and defaults."""

    model_config = ConfigDict(extra="forbid")

    markets: list[MarketInfoSchema]
    default_country: CountryCode = CountryCode.EG
    default_store: StoreFilter = StoreFilter.BOTH
    request_id: str


class HealthResponse(BaseModel):
    """Secret-free operational readiness and degradation status."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok", "degraded"]
    app_env: str
    catalog_mode: str
    llm_mode: str
    cache_backend: str
    session_backend: str
    version: str


class ErrorResponse(BaseModel):
    """Unified sanitized error envelope across validation, rate limit, and outages."""

    model_config = ConfigDict(extra="forbid")

    error_code: str
    message: str
    retriable: bool = False
    request_id: str
    details: list[dict[str, Any]] | None = None


class StreamIntentEvent(BaseModel):
    """Typed payload for the SSE 'intent' event emitted before catalog calls."""

    model_config = ConfigDict(extra="forbid")

    action: TurnAction
    status: TurnStatus | None = None
    intent: SearchIntent | None = None
    language: Literal["ar", "en"]
    tier_used: str | None = None


class StreamOffersEvent(BaseModel):
    """Typed payload for the SSE 'offers' event emitted once ranked offers resolve."""

    model_config = ConfigDict(extra="forbid")

    top_offers: list[RankedOffer] = Field(default_factory=list)
    ranking_result: RankingResult | None = None
    catalog_called: bool = False
    catalog_cache_hit: bool = False
    catalog_source_mode: CatalogSourceMode | None = None
    cache_layer: Literal["l2", "l1", "miss"] | None = None


class StreamSummaryEvent(BaseModel):
    """Typed payload for the SSE 'summary' event emitted once prose/template completes."""

    model_config = ConfigDict(extra="forbid")

    reply: str
    action: TurnAction
    status: TurnStatus
    used_template_summary: bool = False
    degraded_reason: str | None = None


class FeedbackRequest(BaseModel):
    """Strict thumbs feedback payload bound to request_id (zero free text)."""

    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9._:-]{1,128}$",
    )
    rating: FeedbackRating
    country: CountryCode = CountryCode.EG
    language: Literal["ar", "en"] | None = None

    @field_validator("request_id")
    @classmethod
    def _validate_request_id(cls, value: str) -> str:
        if _FEEDBACK_REQUEST_ID_RE.fullmatch(value) is None:
            raise ValueError("request_id must match ^[A-Za-z0-9._:-]{1,128}$")
        return value


class FeedbackResponse(BaseModel):
    """Confirmation envelope returned after recording session-bound thumbs feedback."""

    model_config = ConfigDict(extra="forbid")

    request_id: str
    rating: FeedbackRating
    status: Literal["recorded"] = "recorded"
