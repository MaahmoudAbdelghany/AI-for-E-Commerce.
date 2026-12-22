"""Pure L2 response-cache key derivation, cacheability policy, and freshness validation."""

import hashlib
import json
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from commerce_ai.config.scoring import ScoringConfig
from commerce_ai.domain.errors import OfferValidationError
from commerce_ai.domain.models import (
    CatalogSourceMode,
    RankedOffer,
    RankingResult,
    SearchIntent,
    TurnAction,
    TurnStatus,
)

CacheLayer = Literal["l2", "l1", "miss"]


class CachedChatPayload(BaseModel):
    """Validated deterministic L2 response-cache entry (search + template summary only)."""

    model_config = ConfigDict(extra="forbid")

    reply: str
    action: Literal[TurnAction.SEARCH] = TurnAction.SEARCH
    active_intent: SearchIntent
    top_offers: list[RankedOffer] = Field(min_length=1)
    ranking_result: RankingResult
    catalog_source_mode: CatalogSourceMode
    catalog_candidates_count: int = Field(default=0, ge=0)
    degraded_fewer_than_k: bool = False
    cached_at: datetime

    @field_validator("cached_at", mode="before")
    @classmethod
    def _validate_cached_at_utc(cls, value: Any) -> datetime:
        if isinstance(value, (bool, int, float)):
            raise OfferValidationError("cached_at must be a timezone-aware ISO timestamp")
        if isinstance(value, datetime):
            parsed = value
        elif isinstance(value, str):
            raw = value.strip()
            if not raw:
                raise OfferValidationError("cached_at must not be empty")
            try:
                parsed = datetime.fromisoformat(raw)
            except ValueError as exc:
                raise OfferValidationError("cached_at must be a valid ISO timestamp") from exc
        else:
            raise OfferValidationError("cached_at must be a timezone-aware ISO timestamp")
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise OfferValidationError("cached_at must be timezone-aware")
        return parsed.astimezone(UTC)


def build_scoring_config_fingerprint(scoring_config: ScoringConfig) -> str:
    """Return deterministic 16-hex digest over all effective ScoringConfig parameters."""
    canonical = json.dumps(
        scoring_config.model_dump(mode="json"),
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def build_l2_response_cache_key(
    *,
    intent: SearchIntent,
    language: Literal["ar", "en"],
    catalog_version: str,
    prompt_version: str,
    scoring_version: str,
    scoring_config: ScoringConfig,
    source_mode: CatalogSourceMode | Literal["seed", "live"] = CatalogSourceMode.SEED,
    explain_mode: Literal["auto", "llm", "template"] = "template",
) -> str:
    """Build deterministic L2 response cache key over resolved intent, modes, and versions."""
    source_mode_val = (
        (source_mode.value if isinstance(source_mode, CatalogSourceMode) else str(source_mode))
        .strip()
        .lower()
    )
    payload = {
        "intent_cache_key": intent.catalog_cache_key(),
        "country": intent.country.value,
        "store": intent.store.value,
        "intent_language": intent.language,
        "response_language": language,
        "max_budget": f"{intent.max_budget:.2f}" if intent.max_budget is not None else None,
        "min_rating": intent.min_rating,
        "exclude_keywords": sorted(
            {kw.strip().casefold() for kw in intent.exclude_keywords if kw.strip()}
        ),
        "include_accessories": intent.include_accessories,
        "source_mode": source_mode_val,
        "explain_mode": explain_mode,
        "catalog_version": catalog_version,
        "prompt_version": prompt_version,
        "scoring_version": scoring_version,
        "scoring_fingerprint": build_scoring_config_fingerprint(scoring_config),
    }
    canonical = json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]
    return (
        f"l2:{source_mode_val}:{explain_mode}:{catalog_version}:"
        f"{prompt_version}:{scoring_version}:{digest}"
    )


def is_l2_cacheable(
    *,
    response_cache_enabled: bool,
    action: TurnAction,
    status: TurnStatus,
    used_template_summary: bool,
    degraded_reasons: Sequence[str],
    top_offers: Sequence[RankedOffer],
    spend_cap_mode: bool,
    active_intent: SearchIntent | None,
    ranking_result: RankingResult | None,
    catalog_source_mode: CatalogSourceMode | None,
) -> bool:
    """Allow L2 writes only for complete, non-degraded deterministic search responses."""
    return (
        response_cache_enabled
        and action == TurnAction.SEARCH
        and status == TurnStatus.OK
        and used_template_summary
        and not degraded_reasons
        and not spend_cap_mode
        and len(top_offers) >= 1
        and active_intent is not None
        and ranking_result is not None
        and catalog_source_mode is not None
    )


def build_cached_chat_payload(
    *,
    reply: str,
    active_intent: SearchIntent,
    top_offers: Sequence[RankedOffer],
    ranking_result: RankingResult,
    catalog_source_mode: CatalogSourceMode,
    catalog_candidates_count: int,
    degraded_fewer_than_k: bool,
    now_utc: datetime,
) -> CachedChatPayload:
    """Create validated L2 payload ensuring every offer preserves or receives UTC fetched_at."""
    utc_now = now_utc.astimezone(UTC)
    normalized_offers = [
        item
        if item.offer.fetched_at is not None
        else item.model_copy(
            update={"offer": item.offer.model_copy(update={"fetched_at": utc_now})}
        )
        for item in top_offers
    ]
    normalized_ranking_offers = [
        item
        if item.offer.fetched_at is not None
        else item.model_copy(
            update={"offer": item.offer.model_copy(update={"fetched_at": utc_now})}
        )
        for item in ranking_result.ranked_offers
    ]
    normalized_ranking_result = ranking_result.model_copy(
        update={"ranked_offers": normalized_ranking_offers}
    )
    return CachedChatPayload(
        reply=reply,
        action=TurnAction.SEARCH,
        active_intent=active_intent,
        top_offers=normalized_offers,
        ranking_result=normalized_ranking_result,
        catalog_source_mode=catalog_source_mode,
        catalog_candidates_count=catalog_candidates_count,
        degraded_fewer_than_k=degraded_fewer_than_k,
        cached_at=utc_now,
    )


def compute_remaining_l2_ttl_seconds(
    payload: CachedChatPayload,
    *,
    effective_ttl_seconds: int,
    now_utc: datetime,
) -> int:
    """Cap L2 write TTL to remaining L1 freshness based on oldest offer fetched_at."""
    if effective_ttl_seconds <= 0 or not payload.top_offers:
        return 0
    offer_timestamps = [item.offer.fetched_at for item in payload.top_offers]
    if any(ts is None for ts in offer_timestamps):
        return 0
    oldest_offer_ts = min(ts for ts in offer_timestamps if ts is not None)
    age_seconds = max(0.0, (now_utc.astimezone(UTC) - oldest_offer_ts).total_seconds())
    remaining = effective_ttl_seconds - age_seconds
    if remaining <= 0.0:
        return 0
    return min(effective_ttl_seconds, max(1, int(remaining)))


def is_l2_payload_fresh(
    payload: CachedChatPayload,
    *,
    effective_ttl_seconds: int,
    now_utc: datetime,
) -> bool:
    """Reject L2 entries lacking offer timestamps or older than effective_ttl_seconds."""
    if effective_ttl_seconds <= 0 or not payload.top_offers:
        return False
    offer_timestamps = [item.offer.fetched_at for item in payload.top_offers]
    if any(ts is None for ts in offer_timestamps):
        return False
    oldest_offer_ts = min(ts for ts in offer_timestamps if ts is not None)
    age_seconds = (now_utc.astimezone(UTC) - oldest_offer_ts).total_seconds()
    return age_seconds <= effective_ttl_seconds


def resolve_cache_layer(
    *,
    l2_hit: bool,
    catalog_called: bool,
    catalog_cache_hit: bool,
    explicit_cache_layer: CacheLayer | None = None,
) -> CacheLayer | None:
    """Resolve canonical telemetry cache_layer ('l2', 'l1', 'miss', or None)."""
    if l2_hit:
        return "l2"
    if explicit_cache_layer is not None:
        return explicit_cache_layer
    if not catalog_called:
        return None
    if catalog_cache_hit:
        return "l1"
    return "miss"
