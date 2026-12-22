"""Process-local in-memory DistributedLock adapter with NX/PX, pruning, and bounded size."""

from __future__ import annotations

import asyncio
import heapq
import secrets
import time
from collections.abc import Callable


class InMemoryDistributedLock:
    """In-memory DistributedLock implementing NX, PX TTL expiry, pruning, and bounded entries."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] | None = None,
        max_entries: int = 4096,
    ) -> None:
        if max_entries <= 0:
            raise ValueError("max_entries must be positive")
        self._clock: Callable[[], float] = clock if clock is not None else time.monotonic
        self._max_entries = int(max_entries)
        self._lock = asyncio.Lock()
        self._entries: dict[str, tuple[str, float]] = {}
        self._expiry_heap: list[tuple[float, str]] = []

    @property
    def max_entries(self) -> int:
        """Return configured maximum lock entry cap."""
        return self._max_entries

    def _prune_expired_locked(self, now: float) -> int:
        removed = 0
        while self._expiry_heap and self._expiry_heap[0][0] <= now:
            _, exp_key = heapq.heappop(self._expiry_heap)
            current = self._entries.get(exp_key)
            if current is not None and current[1] <= now:
                del self._entries[exp_key]
                removed += 1
        if len(self._expiry_heap) > max(64, len(self._entries) * 4):
            self._expiry_heap = [(exp, k) for k, (_, exp) in self._entries.items()]
            heapq.heapify(self._expiry_heap)
        return removed

    def _evict_to_capacity_locked(self) -> None:
        while len(self._entries) >= self._max_entries:
            if self._expiry_heap:
                exp, candidate_key = heapq.heappop(self._expiry_heap)
                current = self._entries.get(candidate_key)
                if current is not None and current[1] == exp:
                    del self._entries[candidate_key]
            else:
                oldest_key = next(iter(self._entries))
                del self._entries[oldest_key]

    async def acquire(self, key: str, *, ttl_ms: int) -> str | None:
        """Acquire key exclusively for ttl_ms when absent or expired; return token or None."""
        if not key or not key.strip():
            raise ValueError("key must not be empty")
        if ttl_ms <= 0:
            raise ValueError("ttl_ms must be positive")

        async with self._lock:
            now = self._clock()
            self._prune_expired_locked(now)
            existing = self._entries.get(key)
            if existing is not None:
                _, expires_at = existing
                if now < expires_at:
                    return None
                del self._entries[key]

            if len(self._entries) >= self._max_entries:
                self._evict_to_capacity_locked()

            token = secrets.token_urlsafe(24)
            expires_at = now + (ttl_ms / 1000.0)
            self._entries[key] = (token, expires_at)
            heapq.heappush(self._expiry_heap, (expires_at, key))
            return token

    async def release(self, key: str, token: str) -> bool:
        """Delete key only if unexpired and stored token matches; return True if deleted."""
        if not key or not key.strip():
            raise ValueError("key must not be empty")
        if not token:
            return False

        async with self._lock:
            now = self._clock()
            self._prune_expired_locked(now)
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
            self._expiry_heap.clear()
