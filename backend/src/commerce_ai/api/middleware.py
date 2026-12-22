"""ASGI middleware for X-Request-ID tracing, CORS, beta gate, and sliding-window rate limiting."""

import asyncio
import hashlib
import hmac
import ipaddress
import math
import re
import time
import uuid
from collections import OrderedDict, deque
from collections.abc import Callable, Sequence
from http.cookies import SimpleCookie
from typing import Final

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import SecretStr
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from commerce_ai.api.errors import UnhandledExceptionMiddleware
from commerce_ai.api.schemas import ErrorResponse
from commerce_ai.config.settings import AppSettings
from commerce_ai.domain.ports import RateLimiter
from commerce_ai.domain.telemetry import (
    SecretInput,
    derive_telemetry_hmac_key_from_settings,
    hash_client_ip,
    tag_hmac_digest,
    unwrap_hmac_tag,
)

VALID_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}\Z", re.ASCII)
DEFAULT_RATE_LIMITED_PATHS: frozenset[str] = frozenset(
    {
        "/api/v1/chat",
        "/api/v1/chat/stream",
        "/api/v1/search",
        "/api/v1/feedback",
        "/api/v1/session",
    }
)
_HEALTH_PROBE_PATHS: frozenset[str] = frozenset({"/health", "/livez", "/readyz"})

BETA_ACCESS_COOKIE_NAME: Final[str] = "commerce_ai_beta_access"
BETA_ACCESS_MAX_AGE_SECONDS: Final[int] = 7 * 86_400
MIN_PRODUCTION_BETA_INVITE_CODE_LEN: Final[int] = 16
_BETA_FUTURE_SKEW_SECONDS: Final[int] = 300
_BETA_KEY_INFO: Final[bytes] = b"commerce-ai:beta-access-cookie:v1"
_BETA_CODE_FP_PREFIX: Final[str] = "commerce-ai:beta-code-fp:v1:"
_BETA_TOKEN_SIG_PREFIX: Final[str] = "commerce-ai:beta-token-sig:v1:"
_BETA_TOKEN_VERSION: Final[str] = "v1"
_BETA_FP_RE = re.compile(r"^[0-9a-f]{16}\Z")
_BETA_IAT_RE = re.compile(r"^[1-9][0-9]{0,11}\Z")
_BETA_SIG_HEX_RE = re.compile(r"^[0-9a-f]{64}\Z")
_MAX_BETA_TOKEN_LEN: Final[int] = 128

IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network
IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


def _coerce_secret_bytes(secret: SecretStr | str | bytes | None) -> bytes | None:
    if secret is None:
        return None
    if isinstance(secret, SecretStr):
        raw = secret.get_secret_value().strip().encode("utf-8")
    elif isinstance(secret, str):
        raw = secret.strip().encode("utf-8")
    else:
        raw = bytes(secret)
    return raw if raw else None


def _derive_beta_signing_key(signing_secret: SecretStr | str | bytes) -> bytes:
    raw = _coerce_secret_bytes(signing_secret)
    if raw is None:
        raise ValueError("signing_secret must not be empty")
    return hmac.new(raw, _BETA_KEY_INFO, hashlib.sha256).digest()


def has_sufficient_beta_code_entropy(code: str) -> bool:
    """Require >= 16 chars, >= 6 distinct chars, and >= 2 character classes in production."""
    cleaned = code.strip()
    if len(cleaned) < MIN_PRODUCTION_BETA_INVITE_CODE_LEN:
        return False
    if len(set(cleaned)) < 6:
        return False
    classes = sum(
        (
            any("a" <= ch <= "z" for ch in cleaned),
            any("A" <= ch <= "Z" for ch in cleaned),
            any(ch.isdigit() for ch in cleaned),
            any(not ch.isalnum() for ch in cleaned),
        )
    )
    return classes >= 2


def _parse_invite_codes(
    raw_codes: SecretStr | str | Sequence[str] | None,
    *,
    min_code_length: int = 1,
    require_production_entropy: bool = False,
) -> tuple[str, ...]:
    if raw_codes is None:
        return ()
    if isinstance(raw_codes, SecretStr):
        text = raw_codes.get_secret_value()
        candidates = [part.strip() for part in text.split(",") if part.strip()]
    elif isinstance(raw_codes, str):
        candidates = [part.strip() for part in raw_codes.split(",") if part.strip()]
    else:
        candidates = [item.strip() for item in raw_codes if isinstance(item, str) and item.strip()]
    min_len = max(1, int(min_code_length))
    filtered = [code for code in candidates if len(code) >= min_len]
    if require_production_entropy:
        filtered = [code for code in filtered if has_sufficient_beta_code_entropy(code)]
    return tuple(filtered)


def _invite_code_fingerprint(code: str, beta_key: bytes) -> str:
    payload = f"{_BETA_CODE_FP_PREFIX}{code}".encode()
    return hmac.new(beta_key, payload, hashlib.sha256).hexdigest()[:16]


def _compute_beta_token_signature(payload: str, beta_key: bytes) -> str:
    return hmac.new(
        beta_key,
        f"{_BETA_TOKEN_SIG_PREFIX}{payload}".encode(),
        hashlib.sha256,
    ).hexdigest()


def sign_beta_access_token(
    invite_code: str,
    *,
    signing_secret: SecretStr | str | bytes,
    issued_at: int | None = None,
    clock: Callable[[], float] = time.time,
) -> str:
    """Sign a server-expiring closed-beta token matching the BFF cookie format (F-98)."""
    cleaned_code = invite_code.strip()
    if not cleaned_code:
        raise ValueError("invite_code must not be empty")
    beta_key = _derive_beta_signing_key(signing_secret)
    fp = _invite_code_fingerprint(cleaned_code, beta_key)
    iat = int(clock()) if issued_at is None else issued_at
    if isinstance(iat, bool) or not isinstance(iat, int) or iat <= 0:
        raise ValueError("issued_at must be a positive Unix timestamp integer")
    payload = f"{_BETA_TOKEN_VERSION}.{fp}.{iat}"
    sig = _compute_beta_token_signature(payload, beta_key)
    return f"{payload}.{sig}"


def _verify_beta_token_with_key(
    token: str,
    *,
    invite_codes: tuple[str, ...],
    beta_key: bytes,
    max_age_seconds: int,
    now: float,
) -> bool:
    if not token or len(token) > _MAX_BETA_TOKEN_LEN:
        return False
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in token):
        return False
    parts = token.split(".")
    if len(parts) != 4:
        return False
    version, fp, iat_str, signature = parts
    if version != _BETA_TOKEN_VERSION:
        return False
    if (
        _BETA_FP_RE.fullmatch(fp) is None
        or _BETA_IAT_RE.fullmatch(iat_str) is None
        or _BETA_SIG_HEX_RE.fullmatch(signature) is None
    ):
        return False

    payload = f"{version}.{fp}.{iat_str}"
    expected_sig = _compute_beta_token_signature(payload, beta_key)
    if not hmac.compare_digest(signature, expected_sig):
        return False

    iat = int(iat_str)
    if iat > now + _BETA_FUTURE_SKEW_SECONDS:
        return False
    if now - iat >= max_age_seconds:
        return False

    fp_matched = False
    for code in invite_codes:
        expected_fp = _invite_code_fingerprint(code, beta_key)
        if hmac.compare_digest(fp, expected_fp):
            fp_matched = True
    return fp_matched


def verify_beta_access_token(
    token: str | None,
    *,
    invite_codes: SecretStr | str | Sequence[str] | None,
    signing_secret: SecretStr | str | bytes | None,
    previous_signing_secret: SecretStr | str | bytes | None = None,
    max_age_seconds: int = BETA_ACCESS_MAX_AGE_SECONDS,
    min_code_length: int = 1,
    require_production_entropy: bool = False,
    now: float | None = None,
) -> bool:
    """Verify a signed ``commerce_ai_beta_access`` token with server-side expiry & keyed fp."""
    if not isinstance(token, str) or not token or max_age_seconds <= 0:
        return False
    parsed_codes = _parse_invite_codes(
        invite_codes,
        min_code_length=min_code_length,
        require_production_entropy=require_production_entropy,
    )
    if not parsed_codes:
        return False
    current_time = time.time() if now is None else now

    matched = False
    active_raw = _coerce_secret_bytes(signing_secret)
    if active_raw is not None:
        active_key = hmac.new(active_raw, _BETA_KEY_INFO, hashlib.sha256).digest()
        if _verify_beta_token_with_key(
            token,
            invite_codes=parsed_codes,
            beta_key=active_key,
            max_age_seconds=max_age_seconds,
            now=current_time,
        ):
            matched = True

    previous_raw = _coerce_secret_bytes(previous_signing_secret)
    if previous_raw is not None:
        previous_key = hmac.new(previous_raw, _BETA_KEY_INFO, hashlib.sha256).digest()
        if _verify_beta_token_with_key(
            token,
            invite_codes=parsed_codes,
            beta_key=previous_key,
            max_age_seconds=max_age_seconds,
            now=current_time,
        ):
            matched = True

    return matched


def verify_beta_invite_code(
    provided_code: str | None,
    *,
    invite_codes: SecretStr | str | Sequence[str] | None,
    min_code_length: int = 1,
    require_production_entropy: bool = False,
) -> bool:
    """Compare caller-supplied invite code against configured codes in constant time."""
    if not isinstance(provided_code, str):
        return False
    cleaned = provided_code.strip()
    if not cleaned or len(cleaned) < max(1, int(min_code_length)):
        return False
    if require_production_entropy and not has_sufficient_beta_code_entropy(cleaned):
        return False
    parsed_codes = _parse_invite_codes(
        invite_codes,
        min_code_length=min_code_length,
        require_production_entropy=require_production_entropy,
    )
    if not parsed_codes:
        return False
    provided_bytes = cleaned.encode("utf-8")
    matched = False
    for code in parsed_codes:
        if hmac.compare_digest(provided_bytes, code.encode("utf-8")):
            matched = True
    return matched


def _extract_cookie_value(headers: Headers, cookie_name: str) -> str | None:
    cookie_header = "; ".join(headers.getlist("cookie"))
    if not cookie_header:
        return None
    jar: SimpleCookie = SimpleCookie()
    try:
        jar.load(cookie_header)
    except Exception:
        return None
    morsel = jar.get(cookie_name)
    if morsel is None:
        return None
    value = morsel.value.strip()
    return value if value else None


def parse_trusted_proxy_networks(cidrs: Sequence[str]) -> tuple[IPNetwork, ...]:
    """Parse CIDR strings into immutable IPv4/IPv6 network objects."""
    return tuple(ipaddress.ip_network(cidr, strict=False) for cidr in cidrs)


def _parse_ip(raw: str) -> IPAddress | None:
    cleaned = raw.strip()
    if not cleaned:
        return None
    try:
        return ipaddress.ip_address(cleaned)
    except ValueError:
        return None


def _is_trusted_ip(addr: IPAddress, trusted_networks: tuple[IPNetwork, ...]) -> bool:
    return any(addr in net for net in trusted_networks)


def extract_client_ip(
    scope: Scope,
    *,
    trusted_proxies: Sequence[IPNetwork] | Sequence[str] = (),
) -> str:
    """Extract client IP, trusting X-Forwarded-For right-to-left only from trusted proxies."""
    client = scope.get("client")
    peer_host: str | None = None
    if isinstance(client, (tuple, list)) and client:
        raw_host = client[0]
        if isinstance(raw_host, str) and raw_host.strip():
            peer_host = raw_host.strip()

    if peer_host is None:
        return "unknown"

    peer_ip = _parse_ip(peer_host)
    if peer_ip is None:
        return peer_host

    if not trusted_proxies:
        return str(peer_ip)

    trusted_networks = tuple(
        net
        if isinstance(net, (ipaddress.IPv4Network, ipaddress.IPv6Network))
        else ipaddress.ip_network(net, strict=False)
        for net in trusted_proxies
    )
    if not _is_trusted_ip(peer_ip, trusted_networks):
        return str(peer_ip)

    headers = Headers(scope=scope)
    forwarded_for = ", ".join(headers.getlist("x-forwarded-for"))
    if forwarded_for:
        hops = [part.strip() for part in forwarded_for.split(",") if part.strip()]
        for hop in reversed(hops):
            hop_ip = _parse_ip(hop)
            if hop_ip is None:
                break
            if not _is_trusted_ip(hop_ip, trusted_networks):
                return str(hop_ip)

    return str(peer_ip)


class RequestIDMiddleware:
    """ASGI middleware validating or generating X-Request-ID and propagating it to responses."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        raw_header = Headers(scope=scope).get("x-request-id")
        if raw_header is not None and VALID_REQUEST_ID_RE.fullmatch(raw_header) is not None:
            request_id = raw_header
        else:
            request_id = str(uuid.uuid4())

        state = scope.get("state")
        if isinstance(state, dict):
            state["request_id"] = request_id
        else:
            scope["state"] = {"request_id": request_id}

        started = time.perf_counter()
        status_code: int | None = None

        async def _send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message.get("status", 200))
                headers = MutableHeaders(scope=message)
                headers["X-Request-ID"] = request_id
            await send(message)

        method = str(scope.get("method", "GET")).upper()
        path = str(scope.get("path", "/"))
        with structlog.contextvars.bound_contextvars(request_id=request_id):
            try:
                await self.app(scope, receive, _send_wrapper)
            finally:
                latency_ms = round(max(0.0, (time.perf_counter() - started) * 1000.0), 3)
                normalized_path = path.rstrip("/") or "/"
                http_logger = structlog.get_logger("commerce_ai.http")
                is_probe = normalized_path in _HEALTH_PROBE_PATHS
                log_fn = http_logger.debug if is_probe else http_logger.info
                log_fn(
                    "http_request_completed",
                    method=method,
                    path=path,
                    status_code=status_code if status_code is not None else 500,
                    latency_ms=latency_ms,
                )


class SlidingWindowRateLimiter:
    """Coroutine-safe bounded-LRU sliding-window per-client rate limiter (keyed-HMAC IP keys)."""

    def __init__(
        self,
        *,
        limit_rpm: int,
        window_seconds: float = 60.0,
        max_clients: int = 10_000,
        clock: Callable[[], float] | None = None,
        hmac_key: SecretInput | bytes = None,
    ) -> None:
        if limit_rpm < 0:
            raise ValueError("limit_rpm must be >= 0")
        if window_seconds <= 0.0:
            raise ValueError("window_seconds must be positive")
        if max_clients <= 0:
            raise ValueError("max_clients must be positive")

        self._limit_rpm = limit_rpm
        self._window_seconds = window_seconds
        self._max_clients = max_clients
        self._clock: Callable[[], float] = clock if clock is not None else time.monotonic
        self._hmac_key = hmac_key
        self._lock = asyncio.Lock()
        self._buckets: OrderedDict[str, deque[float]] = OrderedDict()

    @property
    def limit_rpm(self) -> int:
        """Return configured requests-per-minute limit (0 disables limiting)."""
        return self._limit_rpm

    @property
    def window_seconds(self) -> float:
        """Return sliding window duration in seconds."""
        return self._window_seconds

    def _bucket_key(self, client_key: str) -> str:
        prehashed = unwrap_hmac_tag(client_key)
        if prehashed is not None:
            return prehashed
        return hash_client_ip(client_key, self._hmac_key, namespace="rl")

    def _prune_stale_locked(self, cutoff: float) -> None:
        stale_keys = [
            key
            for key, timestamps in self._buckets.items()
            if not timestamps or timestamps[-1] <= cutoff
        ]
        for key in stale_keys:
            del self._buckets[key]

    async def check(self, client_key: str) -> tuple[bool, int]:
        """Record request if under limit; return (allowed, retry_after_seconds)."""
        if self._limit_rpm <= 0:
            return True, 0

        bucket_key = self._bucket_key(client_key)
        async with self._lock:
            now = self._clock()
            cutoff = now - self._window_seconds
            bucket = self._buckets.get(bucket_key)

            if bucket is None:
                if len(self._buckets) >= self._max_clients:
                    self._prune_stale_locked(cutoff)
                    while len(self._buckets) >= self._max_clients:
                        self._buckets.popitem(last=False)
                bucket = deque()
                self._buckets[bucket_key] = bucket
            else:
                self._buckets.move_to_end(bucket_key)
                while bucket and bucket[0] <= cutoff:
                    bucket.popleft()

            if len(bucket) >= self._limit_rpm:
                oldest = bucket[0]
                remaining = max(0.0, (oldest + self._window_seconds) - now)
                max_retry = max(1, int(math.ceil(self._window_seconds)))
                retry_after = max(1, min(max_retry, math.ceil(remaining)))
                return False, retry_after

            bucket.append(now)
            return True, 0

    async def aclose(self) -> None:
        """No-op resource cleanup implementing the RateLimiter port."""
        return None


class SlidingWindowRateLimitMiddleware:
    """ASGI middleware enforcing per-client sliding-window limits with keyed-HMAC IPv6 /64 keys."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        rate_limit_rpm: int = 60,
        window_seconds: float = 60.0,
        max_clients: int = 10_000,
        clock: Callable[[], float] | None = None,
        protected_paths: frozenset[str] = DEFAULT_RATE_LIMITED_PATHS,
        trusted_proxy_cidrs: Sequence[str] = ("127.0.0.1/32", "::1/128"),
        rate_limiter: RateLimiter | None = None,
        hmac_key: SecretInput | bytes = None,
    ) -> None:
        self.app = app
        self._protected_paths = protected_paths
        self._trusted_proxies = parse_trusted_proxy_networks(trusted_proxy_cidrs)
        self._hmac_key = hmac_key
        self._limiter: RateLimiter = (
            rate_limiter
            if rate_limiter is not None
            else SlidingWindowRateLimiter(
                limit_rpm=rate_limit_rpm,
                window_seconds=window_seconds,
                max_clients=max_clients,
                clock=clock,
                hmac_key=hmac_key,
            )
        )

    def _resolve_limiter(self, scope: Scope) -> RateLimiter:
        """Prefer dynamically wired app.state.rate_limiter while keeping direct usage intact."""
        asgi_app = scope.get("app")
        app_state = getattr(asgi_app, "state", None)
        state_limiter = getattr(app_state, "rate_limiter", None)
        if isinstance(state_limiter, RateLimiter):
            return state_limiter
        return self._limiter

    def _resolve_hmac_key(self, scope: Scope) -> SecretInput | bytes:
        if self._hmac_key is not None:
            return self._hmac_key
        asgi_app = scope.get("app")
        app_state = getattr(asgi_app, "state", None)
        settings = getattr(app_state, "settings", None)
        if settings is not None:
            return derive_telemetry_hmac_key_from_settings(settings)
        return None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        limiter = self._resolve_limiter(scope)
        if limiter.limit_rpm <= 0:
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method", "GET")).upper()
        if method == "OPTIONS":
            await self.app(scope, receive, send)
            return

        raw_path = str(scope.get("path", "/"))
        normalized_path = raw_path.rstrip("/") or "/"
        if normalized_path not in self._protected_paths:
            await self.app(scope, receive, send)
            return

        raw_client_ip = extract_client_ip(scope, trusted_proxies=self._trusted_proxies)
        hashed_ip = hash_client_ip(raw_client_ip, self._resolve_hmac_key(scope), namespace="rl")
        allowed, retry_after = await limiter.check(tag_hmac_digest(hashed_ip))
        if allowed:
            await self.app(scope, receive, send)
            return

        state = scope.get("state")
        state_id = state.get("request_id") if isinstance(state, dict) else None
        request_id = state_id if isinstance(state_id, str) and state_id else str(uuid.uuid4())
        envelope = ErrorResponse(
            error_code="rate_limit_exceeded",
            message="Rate limit exceeded. Please retry later.",
            retriable=True,
            request_id=request_id,
            details=None,
        )
        response = JSONResponse(
            status_code=429,
            content=envelope.model_dump(mode="json"),
            headers={"Retry-After": str(retry_after), "X-Request-ID": request_id},
        )
        await response(scope, receive, send)


class BetaAccessMiddleware:
    """ASGI middleware enforcing closed-beta invite gate on all /api/v1/* endpoints (F-98)."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        settings: AppSettings,
        max_age_seconds: int = BETA_ACCESS_MAX_AGE_SECONDS,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.app = app
        self._settings = settings
        self._max_age_seconds = max_age_seconds
        self._clock = clock

    def _resolve_settings(self, scope: Scope) -> AppSettings:
        asgi_app = scope.get("app")
        app_state = getattr(asgi_app, "state", None)
        state_settings = getattr(app_state, "settings", None)
        if isinstance(state_settings, AppSettings):
            return state_settings
        return self._settings

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        active_settings = self._resolve_settings(scope)
        if not active_settings.beta_access_enabled:
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method", "GET")).upper()
        if method == "OPTIONS":
            await self.app(scope, receive, send)
            return

        raw_path = str(scope.get("path", "/"))
        normalized_path = raw_path.rstrip("/") or "/"
        if normalized_path != "/api/v1" and not normalized_path.startswith("/api/v1/"):
            await self.app(scope, receive, send)
            return

        is_prod = active_settings.app_env == "production"
        min_code_length = MIN_PRODUCTION_BETA_INVITE_CODE_LEN if is_prod else 1
        headers = Headers(scope=scope)
        provided_code = headers.get("x-beta-invite-code")
        authorized = verify_beta_invite_code(
            provided_code,
            invite_codes=active_settings.beta_invite_codes,
            min_code_length=min_code_length,
            require_production_entropy=is_prod,
        )

        if not authorized:
            token_candidates = (
                _extract_cookie_value(headers, BETA_ACCESS_COOKIE_NAME),
                headers.get("x-beta-access-token"),
                headers.get(BETA_ACCESS_COOKIE_NAME),
            )
            now = self._clock()
            for candidate in token_candidates:
                if candidate and verify_beta_access_token(
                    candidate,
                    invite_codes=active_settings.beta_invite_codes,
                    signing_secret=active_settings.session_signing_secret,
                    previous_signing_secret=active_settings.session_signing_previous_secret,
                    max_age_seconds=self._max_age_seconds,
                    min_code_length=min_code_length,
                    require_production_entropy=is_prod,
                    now=now,
                ):
                    authorized = True
                    break

        if authorized:
            await self.app(scope, receive, send)
            return

        state = scope.get("state")
        state_id = state.get("request_id") if isinstance(state, dict) else None
        request_id = state_id if isinstance(state_id, str) and state_id else str(uuid.uuid4())
        payload = {
            "code": "beta_invite_required",
            "error_code": "beta_invite_required",
            "message": "Closed beta invite access is required.",
            "retriable": False,
            "request_id": request_id,
            "details": None,
        }
        response = JSONResponse(
            status_code=403,
            content=payload,
            headers={
                "X-Request-ID": request_id,
                "Cache-Control": "no-store",
            },
        )
        await response(scope, receive, send)


def configure_middleware(
    app: FastAPI,
    settings: AppSettings,
    *,
    clock: Callable[[], float] | None = None,
    rate_limiter: RateLimiter | None = None,
) -> None:
    """Register RequestID -> CORS -> RateLimiter -> BetaAccess -> UnhandledException (LIFO)."""
    hmac_key = derive_telemetry_hmac_key_from_settings(settings)
    app.add_middleware(UnhandledExceptionMiddleware)
    app.add_middleware(
        BetaAccessMiddleware,
        settings=settings,
    )
    app.add_middleware(
        SlidingWindowRateLimitMiddleware,
        rate_limit_rpm=settings.rate_limit_rpm,
        clock=clock,
        trusted_proxy_cidrs=settings.trusted_proxy_cidrs,
        rate_limiter=rate_limiter,
        hmac_key=hmac_key,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_allowed_origins),
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=[
            "Content-Type",
            "X-Request-ID",
            "Accept",
            "X-Session-Token",
            "X-Beta-Invite-Code",
            "X-Beta-Access-Token",
        ],
        allow_credentials=False,
        expose_headers=["X-Request-ID", "Retry-After", "X-Session-Token", "X-Degraded-Mode"],
    )
    app.add_middleware(RequestIDMiddleware)
