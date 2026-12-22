"""Session-hashed request_id feedback binding and ownership enforcement over CacheStore."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Literal
from weakref import WeakKeyDictionary

from commerce_ai.config.settings import AppSettings, scrub_sensitive_text
from commerce_ai.domain.errors import CacheStoreError
from commerce_ai.domain.models import FeedbackRating
from commerce_ai.domain.ports import CacheStore
from commerce_ai.domain.telemetry import (
    SecretInput,
    pseudonymize_session_id_for_settings,
    pseudonymize_session_id_with_secrets,
)

logger = logging.getLogger(__name__)

FeedbackRecordStatus = Literal["recorded", "unchanged", "not_found"]
_STORE_LOCKS: WeakKeyDictionary[object, asyncio.Lock] = WeakKeyDictionary()


def _get_store_lock(store: object) -> asyncio.Lock:
    lock = _STORE_LOCKS.get(store)
    if lock is None:
        lock = asyncio.Lock()
        _STORE_LOCKS[store] = lock
    return lock


def hash_session_id(
    session_id: str,
    *,
    settings: AppSettings | None = None,
    telemetry_hmac_key: SecretInput = None,
    session_signing_secret: SecretInput = None,
) -> str:
    """Return the 32-hex domain-separated keyed HMAC pseudonym for a verified session ID."""
    if telemetry_hmac_key is not None or session_signing_secret is not None:
        return pseudonymize_session_id_with_secrets(
            session_id,
            telemetry_hmac_key=telemetry_hmac_key,
            session_signing_secret=session_signing_secret,
        )
    if settings is not None:
        return pseudonymize_session_id_with_secrets(
            session_id,
            telemetry_hmac_key=settings.telemetry_hmac_key,
            session_signing_secret=settings.session_signing_secret,
        )
    return pseudonymize_session_id_for_settings(session_id, None)


def build_feedback_binding_key(
    request_id: str,
    *,
    key_prefix: str = "commerce_ai:feedback",
) -> str:
    """Build a namespaced CacheStore key binding request_id to its owning session hash."""
    cleaned_prefix = key_prefix.strip().rstrip(":") or "commerce_ai:feedback"
    cleaned_request_id = request_id.strip()
    if not cleaned_request_id:
        raise ValueError("request_id must not be empty")
    return f"{cleaned_prefix}:{cleaned_request_id}"


def _parse_binding_record(raw: str) -> dict[str, Any] | None:
    try:
        parsed = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(parsed, dict):
        return None
    session_hash = parsed.get("session_hash")
    if not isinstance(session_hash, str) or not session_hash.strip():
        return None
    return parsed


async def bind_request_to_session(
    *,
    store: CacheStore,
    request_id: str,
    session_id: str,
    ttl_seconds: int,
    key_prefix: str = "commerce_ai:feedback",
    settings: AppSettings | None = None,
) -> bool:
    """Atomically bind request_id to session_hash with first-writer-wins ownership protection.

    Uses atomic ``set_if_absent`` (Redis ``SET ... NX EX``) when supported by ``store``,
    falling back to a per-store asyncio lock for in-memory stores so concurrent races can
    never overwrite the first owner (F-21).
    """
    session_hash = hash_session_id(session_id, settings=settings)
    key = build_feedback_binding_key(request_id, key_prefix=key_prefix)
    payload = json.dumps(
        {"session_hash": session_hash, "rating": None},
        separators=(",", ":"),
    )

    set_if_absent = getattr(store, "set_if_absent", None)
    if callable(set_if_absent):
        created = bool(await set_if_absent(key, payload, ttl_seconds))
        if created:
            return True
        existing_raw = await store.get(key)
        if existing_raw is None:
            # Key expired between NX check and read; retry atomic claim once.
            if bool(await set_if_absent(key, payload, ttl_seconds)):
                return True
            existing_raw = await store.get(key)
        if existing_raw is not None:
            existing = _parse_binding_record(existing_raw)
            if existing is not None:
                return bool(existing["session_hash"] == session_hash)
        # Corrupt or non-JSON stale value: overwrite safely.
        await store.set(key, payload, ttl_seconds)
        return True

    async with _get_store_lock(store):
        existing_raw = await store.get(key)
        if existing_raw is not None:
            existing = _parse_binding_record(existing_raw)
            if existing is not None:
                return bool(existing["session_hash"] == session_hash)
        await store.set(key, payload, ttl_seconds)
        return True


async def safe_bind_request_to_session(
    *,
    store: CacheStore | None,
    request_id: str,
    session_id: str,
    settings: AppSettings,
) -> bool:
    """Best-effort feedback binding write for chat/search endpoints; never fails a turn."""
    if store is None:
        return False
    try:
        bound = await bind_request_to_session(
            store=store,
            request_id=request_id,
            session_id=session_id,
            ttl_seconds=settings.feedback_binding_ttl_seconds,
            key_prefix=settings.feedback_key_prefix,
            settings=settings,
        )
        if not bound:
            logger.warning(
                "Feedback binding preserved for existing owner (first-writer-wins, request_id=%s)",
                request_id,
            )
        return bound
    except (CacheStoreError, Exception) as exc:
        safe_exc = scrub_sensitive_text(f"{type(exc).__name__}: {exc}", settings=settings)
        logger.warning(
            "Feedback binding write failed cleanly (request_id=%s): %s",
            request_id,
            safe_exc,
        )
        return False


async def record_session_feedback_with_status(
    *,
    store: CacheStore,
    request_id: str,
    session_id: str,
    rating: FeedbackRating,
    ttl_seconds: int,
    key_prefix: str = "commerce_ai:feedback",
    settings: AppSettings | None = None,
) -> FeedbackRecordStatus:
    """Update feedback rating for an owned request_id, deduplicating identical repeat votes (F-20).

    Returns:
    - ``"recorded"`` when the rating was newly set or changed (caller emits telemetry/logs).
    - ``"unchanged"`` when the same ``(session_hash, request_id, rating)`` was already recorded.
    - ``"not_found"`` when the binding is missing, expired, corrupt, or owned by another session.

    Raises CacheStoreError when the backing store fails so callers can return 503.
    """
    session_hash = hash_session_id(session_id, settings=settings)
    key = build_feedback_binding_key(request_id, key_prefix=key_prefix)

    async with _get_store_lock(store):
        raw = await store.get(key)
        if raw is None:
            return "not_found"
        existing = _parse_binding_record(raw)
        if existing is None or existing["session_hash"] != session_hash:
            return "not_found"
        if existing.get("rating") == rating.value:
            return "unchanged"

        updated_payload = json.dumps(
            {"session_hash": session_hash, "rating": rating.value},
            separators=(",", ":"),
        )
        await store.set(key, updated_payload, ttl_seconds)
        return "recorded"


async def record_session_feedback(
    *,
    store: CacheStore,
    request_id: str,
    session_id: str,
    rating: FeedbackRating,
    ttl_seconds: int,
    key_prefix: str = "commerce_ai:feedback",
    settings: AppSettings | None = None,
) -> bool:
    """Update latest feedback rating when request_id exists and is owned by session_id.

    Raises CacheStoreError when the backing store fails so callers can return 503.
    """
    outcome = await record_session_feedback_with_status(
        store=store,
        request_id=request_id,
        session_id=session_id,
        rating=rating,
        ttl_seconds=ttl_seconds,
        key_prefix=key_prefix,
        settings=settings,
    )
    return outcome != "not_found"
