"""Process-local in-memory DistributedLock adapter with NX/PX and token-safe release."""

from __future__ import annotations

import asyncio
import secrets
import time
from collections.abc import Callable


class InMemoryDistributedLock:
    """In-memory DistributedLock implementing NX, PX TTL expiry, and owner-token release."""

    def __init__(self, *, clock: Callable[[], float] | None = None) -> None:
        self._clock: Callable[[], float] = clock if clock is not None else time.monotonic
        self._lock = asyncio.Lock()
        self._entries: dict[str, tuple[str, float]] = {}

    async def acquire(self, key: str, *, ttl_ms: int) -> str | None:
        """Acquire key exclusively for ttl_ms when absent or expired; return token or None."""
        if not key or not key.strip():
            raise ValueError("key must not be empty")
        if ttl_ms <= 0:
            raise ValueError("ttl_ms must be positive")

        async with self._lock:
            now = self._clock()
            existing = self._entries.get(key)
            if existing is not None:
                _, expires_at = existing
                if now < expires_at:
                    return None
            token = secrets.token_urlsafe(24)
            self._entries[key] = (token, now + (ttl_ms / 1000.0))
            return token

    async def release(self, key: str, token: str) -> bool:
        """Delete key only if unexpired and stored token matches; return True if deleted."""
        if not key or not key.strip():
            raise ValueError("key must not be empty")
        if not token:
            return False

        async with self._lock:
            now = self._clock()
            existing = self._entries.get(key)
            if existing is None:
                return False
            stored_token, expires_at = existing
            if now >= expires_at:
                del self._entries[key]
                return False
            if not secrets.compare_digest(stored_token, token):
                return False
            del self._entries[key]
            return True

    async def aclose(self) -> None:
        """Clear all stored lock entries cleanly."""
        async with self._lock:
            self._entries.clear()
