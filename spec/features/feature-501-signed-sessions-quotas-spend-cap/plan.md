# Plan: Feature 5.1 — Signed Anonymous Sessions, Daily Quotas & Global Spend Cap

- **Roadmap ID**: Feature 5.1
- **Folder**: `spec/features/feature-501-signed-sessions-quotas-spend-cap/`
- **Phase branch**: `phase/5-security-cost-reliability`
- **Size**: Medium (5 execution groups across backend HMAC session signing, hexagonal Redis/in-memory daily quotas and spend ledger, workflow spend-cap mode flag, Next.js `HttpOnly` per-market cookie proxy, and frontend banner/session updates)
- **Status**: Committed

---

## 1. Objective & Why

Close production security and cost-control gaps **`G1`** and **`G2`** ([`spec/system-design.md`](../../system-design.md) §3.1, §3.2, §7.1; [`spec/roadmap.md`](../../roadmap.md) Phase 5; [`spec/mission.md`](../../mission.md) §4):

1. **Prevent Anonymous Session Hijacking & Cross-Reads (`G1`, `D4`, `D19`, `D20`)**: Currently `POST /api/v1/chat` accepts a raw client-supplied `session_id`, allowing a guessed or leaked identifier to read another shopper's session state. Feature 5.1 replaces raw `session_id` with a backend HMAC-SHA256 signed 128-bit anonymous session token (`X-Session-Token`), stored by the Next.js server proxy inside a single `HttpOnly; Secure; SameSite=Lax` per-market cookie map so browser JavaScript never accesses or stores session tokens.
2. **Enforce Daily Usage Quotas (`G2`, `D5`, `D18`, `D22`)**: Layer configurable UTC-daily limits (**150 messages/session/day** + **500 messages/IP/day** against cookie-reset abuse) on top of the existing Phase 4.2 60 RPM sliding-window limiter and AWS WAF edge limits, returning `HTTP 429` with `Retry-After` and clear Arabic/English messaging, while failing open to a bounded local counter if Redis is unavailable.
3. **Hard-Cap Daily LLM + Serper Spend (`G2`, `D5`, `D17`, `D22`)**: Track combined LLM token cost and live Serper catalog search spend in a Redis daily spend ledger (`$5.00/day` closed-beta default; `$40.00/day` GA configurable). When the cap is reached—or when configured Redis is unreachable (fail-closed with alert log)—automatically switch requests into a per-request **spend-cap degraded mode** forcing the existing rule-based intent parser and cache-only catalog lookup (`0` LLM/Serper calls), returning verified cached offers or an honest localized degraded message with zero fabricated offers (`INV-05`, `INV-08`).

---

## 2. Scope

### In scope
- **Backend HMAC-Signed Anonymous Sessions (`G1`)**:
  - Typed `SessionTokenSigner` utility using `HMAC-SHA256` with `hmac.compare_digest` constant-time verification over a random 128-bit session identifier (`v1.<32-hex-sid>.<b64url-hmac>`).
  - Secret management via `AppSettings.session_signing_secret` (`SecretStr | None`, `INV-01`): required in `app_env="production"` (fail-fast startup check, minimum 32 bytes), ephemeral per-process CSPRNG key in non-production when unset so offline tests (`INV-07`) and local dev work zero-config.
  - Scrub `session_signing_secret` and raw `X-Session-Token` values from logs, error envelopes, and `AppSettings.safe_summary()` (`INV-01`).
  - Remove raw `session_id` from `POST /api/v1/chat` request and response schemas (`ChatRequest`, `ChatResponse`); accept/return signed tokens strictly via `X-Session-Token` header.
  - Missing `X-Session-Token` header on `POST /api/v1/chat` mints a fresh 128-bit session and emits `X-Session-Token` on the response; present but malformed/unsigned/tampered `X-Session-Token` (including empty string) fails immediately with `HTTP 401` `ErrorResponse` (`error_code="invalid_session_token"`).
- **Next.js Proxy `HttpOnly` Per-Market Cookie Map & Session Reset**:
  - Update `frontend/src/lib/proxy.ts` to manage a single `HttpOnly; SameSite=Lax; Path=/` (`Secure` in production/HTTPS) cookie (`commerce_ai_sessions`) containing a per-market token map (`EG`, `SA`, `AE`).
  - On `POST /api/v1/chat`, strip any untrusted client `X-Session-Token` header, attach the market's cookie token as `X-Session-Token` upstream, persist returned `X-Session-Token` into the cookie map via `Set-Cookie`, and strip `X-Session-Token` from the browser response so client JS never sees tokens.
  - On backend `401 invalid_session_token`, clear that market's stale entry from the `commerce_ai_sessions` cookie and forward the `401` JSON envelope.
  - Add local BFF route `POST /api/v1/session-reset` handled entirely inside `frontend/src/lib/proxy.ts` (clearing the active market's entry in the `HttpOnly` `commerce_ai_sessions` cookie and returning `200` JSON `{ "ok": true, "country": ... }` without calling FastAPI, since FastAPI has no `/api/v1/session-reset` route).
  - Forward `X-Degraded-Mode` response header from backend to frontend so `/api/v1/search` and `/api/v1/chat` surface spend-cap banner state consistently.
- **Hexagonal Daily Quotas (`150/session/day`, `500/IP/day`) (`G2`)**:
  - Add `DailyQuotaStore` protocol in `domain/ports.py` (`INV-02`).
  - Implement `RedisDailyQuotaStore` (`INCR` + UTC-midnight `EXPIRE`, bounded circuit-breaker cooldown, fail-open to `InMemoryDailyQuotaStore` on Redis errors/timeouts) and `InMemoryDailyQuotaStore` in `adapters/quota/`.
  - Enforce session + IP daily quotas on `POST /api/v1/chat`, and IP daily quota on `POST /api/v1/search`, returning `HTTP 429` with `Retry-After` (seconds until next UTC midnight) and clear Arabic/English `ErrorResponse`.
- **Hexagonal Global Daily Spend Cap (`LLM + Serper`) (`G2`)**:
  - Add `SpendLedger` protocol in `domain/ports.py` (`INV-02`).
  - Implement `RedisSpendLedger` (atomic integer micro-dollar `INCRBY` + UTC-midnight `EXPIRE`, **fail-closed** into spend-cap mode + structured `ERROR` alert log on Redis outages when `redis_url` is configured) and `InMemorySpendLedger` (for offline dev/tests when `redis_url` is `None`, preserving `INV-07`).
  - Wire spend check before turn/search execution and deterministic cost recording after turn/search completion using `adapters/observability/pricing.py` (`calculate_turn_cost` / `calculate_search_cost`).
- **Per-Request Spend-Cap Degraded Mode Flag (Cross-Feature Interface for 5.2)**:
  - Add `spend_cap_mode: bool = False` and `spend_cap_reason: str | None = None` to `ShoppingAssistantWorkflow.run_turn(...)` and `_WorkflowState`.
  - When `spend_cap_mode=True`: force existing `extract_turn_intent(..., force_rule_fallback=True)` (`0` LLM calls), disable Call #2 explain LLM (`_should_call_explain_llm` returns `False`, forcing deterministic template summary), and perform cache-only catalog lookup (`CachedCatalogProvider.get_cached_offers(intent)` — zero `SerperShoppingProvider` calls).
  - On cache miss in spend-cap mode: return `TurnStatus.DEGRADED` with `top_offers=[]` and an honest localized template message (`render_spend_cap_cache_miss_message`); on `POST /api/v1/search` cache miss in spend-cap mode, return `HTTP 503` `ErrorResponse` (`error_code="spend_cap_cache_miss"`).
- **Frontend UI & Contracts**:
  - Remove `session_id` from `ChatRequest`/`ChatResponse` and `sessionId` from `MarketWorkspaceSession` (`storage.ts`, `contracts.ts`, `ShopSessionContext.tsx`), replacing with `hasActiveSession: boolean`.
  - Add localized Arabic/English UI banners (`StatusBanner.tsx`, `i18n.ts`, `ShoppingWorkspace.tsx`) for: daily quota `429` (`"وصلت للحد اليومي من الرسائل، جرّب تاني بكرة"`), subtle spend-cap degraded banner (preserving cached Top-3 cards when present), and `401` stale-session recovery with retry.

### Out of scope (explicit exclusions — owned by Feature 5.2 or Phase 6)
- **Feature 5.2 items (explicitly excluded)**:
  - `scope` classification field (`shopping` | `out_of_scope` | `store_support`) in `SearchIntent` / LLM prompt and "Never Say" output guardrail list + new eval cases (`G3`).
  - Tier-0 deterministic rule router for greetings/thanks and simple follow-ups (`G4`) — Feature 5.1 exposes `spend_cap_mode` and forces existing rule fallback; Feature 5.2 plugs its Tier-0 router into that flag.
  - Changing `AppSettings.explain_mode` default from `"auto"` to `"template"` (`G4`).
  - 3.0 s per-request deadline budget propagation, `llm_timeout_seconds` / `serper_timeout_seconds` adjustments, per-container in-memory `Gemini` / `Groq` / `Serper` circuit breakers, and single in-budget `Serper` retry (`G5`).
- **Phase 6 items**: L2 post-guardrail response cache, L3 prompt caching, `SALE_MODE` TTL, SSE `/api/v1/chat/stream`, thumbs feedback, CloudWatch dashboards/alerts, distributed Redis single-flight lock, and Alembic DB migrations (`backend/migrations/**`).

---

## 3. Decisions

| # | Decision | Source | Rationale |
|:---|:---|:---|:---|
| D1 | Server-signed 128-bit anonymous sessions via HMAC-SHA256 (`X-Session-Token` header); remove raw `session_id` from `POST /api/v1/chat` and reject invalid/unsigned tokens with `HTTP 401`; missing token mints a new signed session | `system-design.md` §3.1 (`D4`, `D19`, `D20`) | Eliminates guessed/forged `session_id` cross-reads while preserving zero-login B2C UX. |
| D2 | Next.js proxy stores per-market tokens (`EG`, `SA`, `AE`) in a single `HttpOnly; Secure; SameSite=Lax` cookie (`commerce_ai_sessions`) and strips tokens from browser-visible headers/bodies | `system-design.md` §3.1 (`D19`) | Protects session tokens from XSS/client-JS access while keeping per-market conversations isolated. |
| D3 | Daily quotas of `150` msgs/session/day + `500` msgs/IP/day (UTC-midnight TTL in Redis `INCR`), failing open to bounded local counters on Redis outage (`HTTP 429` + `Retry-After` + localized message) | `system-design.md` §3.2 (`D5`, `D18`, `D22`) | Prevents both single-session spam and cookie-reset abuse without taking down the app during transient Redis blips. |
| D4 | Global daily spend cap covering LLM + Serper (`$5.00/day` closed-beta default, `$40.00/day` GA) tracked in Redis micro-dollars; breaches or configured-Redis outages fail closed into `spend_cap_mode=True` with alert log | `system-design.md` §3.2 (`D17`, `D22`) | Guarantees hard daily spend protection even if Redis fails in production. |
| D5 | `spend_cap_mode=True` forces existing rule-based intent parser (`0` LLM calls), deterministic template summary (`0` LLM calls), and cache-only catalog lookup (`0` Serper calls), with honest degraded reply on cache miss | Cross-feature contract + `INV-04`, `INV-05`, `INV-08` | Zero paid API spend under cap while still serving cached popular queries and never fabricating offers. |
| D6 | Define `DailyQuotaStore` and `SpendLedger` ports in `domain/ports.py` and keep all `redis.asyncio` code inside `adapters/quota/` | `spec/tech.md` `INV-02` | Preserves strict Hexagonal Architecture boundaries across domain, agent, and API layers. |

---

## 4. Assumptions to Confirm at STOP 1

1. **Exact Session & Degraded Header Names**: Use `X-Session-Token` for both API client `POST /api/v1/chat` requests/responses and Next.js proxy-to-backend forwarding, and `X-Degraded-Mode: spend_cap` to signal spend-cap degradation on `/api/v1/chat` and `/api/v1/search` responses. *(Recommended default — standard custom `X-*` header convention matching existing `X-Request-ID`.)*
2. **Remove `session_id` from `ChatResponse` as well as `ChatRequest`**: Removing `session_id` from both `ChatRequest` and `ChatResponse` (and replacing `sessionId` in frontend `localStorage` with `hasActiveSession: boolean`) ensures client JS never receives or stores any raw or signed session identifier. *(Recommended default — required so `D19` "client JS never sees tokens" holds end-to-end without leaking the internal session key.)*
3. **Cookie `Secure` Attribute in Local HTTP Dev & Local Reset Route**: The `commerce_ai_sessions` cookie sets `HttpOnly; SameSite=Lax; Path=/` and sets `Secure` whenever `NODE_ENV === "production"` or the incoming request URL uses `https:`, omitting `Secure` only on plain `http://localhost` development so local browser testing works without TLS. A Next.js-local BFF route `POST /api/v1/session-reset` (handled inside `frontend/src/lib/proxy.ts` without calling FastAPI) clears the active market's cookie entry on "New Chat". *(Recommended default.)*
4. **`POST /api/v1/search` Quota & Spend-Cap Behavior**: Direct zero-LLM `/api/v1/search` remains sessionless (no `X-Session-Token` required), shares the **per-IP daily quota (`500/day`)** and **global daily spend cap** (using cache-only catalog when `spend_cap_mode=True`, returning `HTTP 503` `spend_cap_cache_miss` on cache miss). *(Recommended default — prevents `/api/v1/search` from bypassing IP quotas or Serper spend limits.)*
5. **Offline Local Dev / CI (`REDIS_URL` Unset) vs Configured Redis (`D22` + `INV-07`)**: When `redis_url` is unset (`None`), `create_quota_store` and `create_spend_ledger` use `InMemoryDailyQuotaStore` and `InMemorySpendLedger` so local development and offline `pytest` (`INV-07`) run without Redis and can test cap breaches deterministically. When `redis_url` IS configured and Redis is unreachable/errors, quotas fail-open to local counters while `RedisSpendLedger` **fails closed** into `spend_cap_mode=True` + alert log (`D22`). *(Recommended default.)*
6. **Spend-Cap Cache-Hit Turn Status**: On an L1 cache hit during `spend_cap_mode=True`, `POST /api/v1/chat` returns `status=TurnStatus.OK` with `telemetry.degraded_reason="spend_cap_exceeded"` (or `"spend_ledger_unavailable"`) so the frontend preserves and renders the cached Top-3 cards while showing a subtle spend-cap banner (`system-design.md` §3.2); on cache miss, `status=TurnStatus.DEGRADED` with `top_offers=[]`. *(Recommended default.)*

---

## 5. Sensitive Areas Flagged

Per [`spec/sdd-profile.md`](../../sdd-profile.md) and [`spec/roadmap.md`](../../roadmap.md), Feature 5.1 touches **Sensitive Areas (Security Boundaries & Signing Secrets)**:
- **HMAC Signing Secret (`session_signing_secret`)**: Loaded strictly via `AppSettings` (`SecretStr | None`) from environment / AWS Secrets Manager (`INV-01`), never hardcoded, scrubbed by `collect_settings_secrets()`, `scrub_sensitive_text()`, and `structlog` processors (`adapters/observability/logging.py`), and enforced as required (>= 32 bytes) when `app_env == "production"`.
- **Authentication / Session Boundary**: `POST /api/v1/chat` rejects any malformed, expired/tampered, or unsigned `X-Session-Token` via constant-time `hmac.compare_digest` with `HTTP 401` before loading sessions, incrementing session quotas, or invoking `LangGraph`.
- **Browser Cookie Isolation**: `frontend/src/lib/proxy.ts` enforces `HttpOnly; SameSite=Lax` (plus `Secure` on HTTPS/production) on `commerce_ai_sessions`, strips any client-supplied `X-Session-Token` header on incoming browser requests, and strips `X-Session-Token` from outgoing browser responses.
- **No `.github/workflows/**`, `infra/aws/**`, or `backend/migrations/**` modifications**: Production deployment of `SESSION_SIGNING_SECRET` uses the existing Secrets Manager pattern documented in `infra/aws/RUNBOOK.md`.

---

## 6. Relevant Existing Architecture

- `backend/src/commerce_ai/config/settings.py`: `AppSettings`, `_clean_optional_secret`, `collect_settings_secrets`, `scrub_sensitive_text`, `safe_summary`.
- `backend/src/commerce_ai/domain/ports.py`: Hexagonal ports (`CatalogProvider`, `CacheStore`, `LLMClient`, `SessionRepository`, `TelemetryTracer`, `RateLimiter`) (`INV-02`).
- `backend/src/commerce_ai/adapters/ratelimit/redis_limiter.py`: Existing `RedisError` circuit-breaker cooldown + `ping()` + credential-scrubbing patterns (`sanitize_redis_text`, `extract_secret_password`).
- `backend/src/commerce_ai/adapters/observability/pricing.py`: Deterministic Decimal USD cost calculation (`calculate_turn_cost`, `calculate_search_cost`, `DEFAULT_SERPER_COST_PER_CALL_USD`).
- `backend/src/commerce_ai/adapters/catalog/cached_provider.py`: Single-flight L1 catalog cache (`_read_cached_result`, `intent.catalog_cache_key()`).
- `backend/src/commerce_ai/agent/intent.py`: Existing `_parse_with_rules(...)` fallback inside `extract_turn_intent(...)`.
- `backend/src/commerce_ai/agent/graph.py`: `ShoppingAssistantWorkflow` (`run_turn`, `_node_parse`, `_node_fetch_catalog`, `_should_call_explain_llm`).
- `backend/src/commerce_ai/api/middleware.py`, `routes.py`, `schemas.py`, `dependencies.py`, `errors.py`, and `main.py`: FastAPI gateway, `extract_client_ip`, `ErrorResponse`, `_lifespan`.
- `frontend/src/lib/proxy.ts`, `frontend/src/app/api/v1/[...path]/route.ts`, `frontend/src/lib/contracts.ts`, `frontend/src/lib/storage.ts`, `frontend/src/lib/api.ts`, `frontend/src/context/ShopSessionContext.tsx`, `frontend/src/components/workspace/ShoppingWorkspace.tsx`, `StatusBanner.tsx`, `frontend/src/lib/i18n.ts`.

---

## 7. Proposed Approach

```mermaid
flowchart TD
    Browser["Browser (RTL UI - zero token access)"] -->|"Cookie: commerce_ai_sessions (HttpOnly)"| Proxy["Next.js Proxy (/api/v1/chat, /search, /session-reset)"]
    APIClient["API Client"] -->|"Header: X-Session-Token"| FastAPI["FastAPI Gateway (/api/v1/chat)"]
    Proxy -->|"Injects X-Session-Token from cookie map"| FastAPI

    FastAPI --> Verify{"Verify HMAC X-Session-Token"}
    Verify -->|"Present & Invalid"| E401["HTTP 401 invalid_session_token"]
    Verify -->|"Missing"| Mint["Mint 128-bit sid + HMAC token"]
    Verify -->|"Valid"| Quotas
    Mint --> Quotas

    Quotas["DailyQuotaStore (150/session/day + 500/IP/day)\nRedis INCR + UTC midnight TTL | Fail-open local"] -->|"Exceeded"| E429["HTTP 429 + Retry-After + AR/EN msg"]
    Quotas -->|"Allowed"| Spend{"SpendLedger ($5 beta / $40 GA)\nFail-closed on Redis outage + alert"}

    Spend -->|"Under Cap"| Normal["Normal Workflow (spend_cap_mode=False)"]
    Spend -->|"Over Cap or Redis Outage"| CapMode["Spend-Cap Mode (spend_cap_mode=True)\nRule Parser + Template + Cache-Only Catalog"]
    Normal --> RecordCost["Record USD Cost (LLM + Serper) to SpendLedger"]
    Normal --> RespHeader["Set X-Session-Token response header"]
    CapMode --> RespHeader
    RespHeader -->|"Update HttpOnly Cookie Map (strip header)"| Proxy
```

### New `AppSettings` Fields (Zero Clash with Feature 5.2)

| Field Name | Type & Default | Purpose |
|:---|:---|:---|
| `session_signing_secret` | `SecretStr | None = None` | HMAC-SHA256 key (`INV-01`; required `>= 32` bytes in `production`) |
| `daily_session_quota` | `int = Field(default=150, ge=0)` | Max chat messages per signed session per UTC day (`D18`) |
| `daily_ip_quota` | `int = Field(default=500, ge=0)` | Max chat/search requests per client IP per UTC day (`D18`) |
| `quota_key_prefix` | `str = "commerce_ai:quota"` | Redis namespace prefix for daily quota counters |
| `quota_redis_cooldown_seconds` | `float = Field(default=30.0, gt=0.0, allow_inf_nan=False)` | Circuit-breaker cooldown before re-probing Redis for quotas |
| `daily_spend_cap_usd` | `Decimal = Field(default=Decimal("5.00"), ge=Decimal("0"), allow_inf_nan=False)` | Daily LLM + Serper spend cap (`$5` beta default, `$40` GA, `D17`) |
| `spend_cap_enabled` | `bool = True` | Enable/disable daily spend cap enforcement |
| `spend_ledger_key_prefix` | `str = "commerce_ai:spend"` | Redis namespace prefix for daily spend ledger |
| `serper_cost_per_call_usd` | `Decimal = Field(default=Decimal("0.0005"), ge=Decimal("0"), allow_inf_nan=False)` | Configurable USD cost per live Serper call shared with `pricing.py` |

*(Feature 5.2 owns `explain_mode` default change, `request_deadline_seconds`, `llm_timeout_seconds`, `serper_timeout_seconds`, `tier0_*`, `circuit_breaker_*`, and `serper_max_retries`—none of which touch the fields above.)*

### Cross-Feature Contract with Feature 5.2
- `ShoppingAssistantWorkflow.run_turn(..., spend_cap_mode: bool = False, spend_cap_reason: str | None = None)` exposes `spend_cap_mode` and `spend_cap_reason` in `_WorkflowState`.
- In Feature 5.1, `spend_cap_mode=True` forces `extract_turn_intent(..., force_rule_fallback=True)` (`0` LLM calls), skips Call #2 explain LLM (`0` LLM calls), and calls `CachedCatalogProvider.get_cached_offers(intent)` (`0` Serper calls).
- Feature 5.2's Tier-0 router plugs directly into `state["spend_cap_mode"]` in `_node_parse` without changing any quota, spend-ledger, or session interfaces.

---

## 8. Expected Files / Areas Affected

| Path | Change | Purpose |
|:---|:---|:---|
| `backend/src/commerce_ai/config/settings.py` | Modify | Add 9 quota/spend/signing settings, validators, `collect_settings_secrets()`, `safe_summary()`, production secret check |
| `backend/.env.example` | Modify | Document new env vars (`SESSION_SIGNING_SECRET`, `DAILY_SESSION_QUOTA`, `DAILY_IP_QUOTA`, `DAILY_SPEND_CAP_USD`, etc.) with empty/safe placeholders |
| `backend/src/commerce_ai/adapters/observability/logging.py` | Modify | Add `session_signing_secret` / `x-session-token` scrubbing keys |
| `backend/src/commerce_ai/domain/ports.py` | Modify | Add `DailyQuotaStore`, `SpendLedger`, and `CacheOnlyCatalogProvider` protocols (`INV-02`) |
| `backend/src/commerce_ai/domain/models.py` | Modify | Add `QuotaCheckResult`, `SpendCheckResult`, and `ChatTurnResult.cost` (`INV-02`) |
| `backend/src/commerce_ai/domain/__init__.py` | Modify | Re-export `QuotaCheckResult` and `SpendCheckResult` |
| `backend/src/commerce_ai/domain/pricing.py` | Create | Extract pure-domain Decimal LLM + Serper pricing from `adapters/observability/pricing.py` so `agent/graph.py` preserves `INV-02` |
| `backend/src/commerce_ai/adapters/observability/pricing.py` | Modify | Re-export pricing helpers from `commerce_ai.domain.pricing` for backward compatibility |
| `backend/src/commerce_ai/api/session_tokens.py` | Create | `SessionTokenSigner` (128-bit CSPRNG ID + HMAC-SHA256 `v1.<sid>.<sig>` + `hmac.compare_digest`) |
| `backend/src/commerce_ai/adapters/quota/__init__.py` | Create | Export quota store, spend ledger, and factories |
| `backend/src/commerce_ai/adapters/quota/memory.py` | Create | `InMemoryDailyQuotaStore` (UTC-day bounded LRU) & `InMemorySpendLedger` |
| `backend/src/commerce_ai/adapters/quota/redis_store.py` | Create | `RedisDailyQuotaStore` (fail-open + cooldown) & `RedisSpendLedger` (micro-dollar `INCRBY`, fail-closed + alert log) |
| `backend/src/commerce_ai/adapters/quota/factory.py` | Create | Async `create_quota_store()` and `create_spend_ledger()` |
| `backend/src/commerce_ai/adapters/catalog/cached_provider.py` | Modify | Add `get_cached_offers(intent)` read-only cache lookup for spend-cap cache-only mode |
| `backend/src/commerce_ai/agent/intent.py` | Modify | Add `force_rule_fallback` & `forced_degraded_reason` params to `extract_turn_intent()` |
| `backend/src/commerce_ai/agent/templates.py` | Modify | Add `render_spend_cap_cache_miss_message()` bilingual template |
| `backend/src/commerce_ai/agent/graph.py` | Modify | Add `spend_cap_mode` & `spend_cap_reason` to `run_turn()` / `_WorkflowState` (force rule parser, template summary, cache-only catalog) |
| `backend/src/commerce_ai/api/schemas.py` | Modify | Remove `session_id` from `ChatRequest` and `ChatResponse` |
| `backend/src/commerce_ai/api/dependencies.py` | Modify | Add `get_session_signer`, `get_daily_quota_store`, `get_spend_ledger` |
| `backend/src/commerce_ai/api/middleware.py` | Modify | Expose/allow `X-Session-Token` and `X-Degraded-Mode` in CORS config |
| `backend/src/commerce_ai/api/routes.py` | Modify | Enforce `X-Session-Token` (401/mint), daily quotas (429 + `Retry-After`), spend cap check + cost recording, and `X-Degraded-Mode` |
| `backend/src/commerce_ai/main.py` | Modify | Wire `SessionTokenSigner`, `DailyQuotaStore`, `SpendLedger` in `create_app()` and `_lifespan` |
| `frontend/src/lib/proxy.ts` | Modify | Manage `HttpOnly` `commerce_ai_sessions` per-market cookie map, strip/inject `X-Session-Token`, handle `401` cookie clear, handle `POST /api/v1/session-reset` locally (returning `200` JSON without calling FastAPI), and forward `X-Degraded-Mode` |
| `frontend/src/lib/contracts.ts` | Modify | Remove `session_id` from `ChatRequest`/`ChatResponse`; replace `sessionId` with `hasActiveSession` on `MarketWorkspaceSession` |
| `frontend/src/lib/storage.ts` | Modify | Persist `hasActiveSession: boolean` cleanly without storing any token/ID |
| `frontend/src/lib/api.ts` | Modify | Add `resetMarketSession()` and capture `X-Degraded-Mode` header |
| `frontend/src/context/ShopSessionContext.tsx` | Modify | Remove `sessionId` tracking; call `resetMarketSession()` in `resetActiveMarketSession()` |
| `frontend/src/lib/i18n.ts` | Modify | Add Arabic/English strings for daily quota 429, subtle spend-cap banner, and 401 session-expired notice |
| `frontend/src/components/workspace/StatusBanner.tsx` | Modify | Support `"spend_cap"` and `"session_expired"` / daily-quota banner states |
| `frontend/src/components/workspace/ShoppingWorkspace.tsx` | Modify | Remove `session_id` from chat payload; handle `401`, daily `429`, and `spend_cap` degraded banners while preserving cached offers |
| `backend/tests/unit/test_session_tokens.py` | Create | Unit tests for 128-bit token minting, HMAC verification, tampering/malformed rejection, and `AppSettings` secret rules |
| `backend/tests/unit/test_quota_and_spend_ledger.py` | Create | Unit tests for UTC-midnight TTL, session/IP quotas, fail-open fallback, spend-cap micro-dollar math, and fail-closed Redis outage + alert |
| `backend/tests/integration/test_session_quota_spend_endpoints.py` | Create | End-to-end FastAPI tests: missing token mints, invalid token -> 401, raw `session_id` rejected -> 422, 150/500 quotas -> 429, spend-cap -> 0 LLM/Serper calls + cache-hit/miss |
| `backend/tests/unit/test_api_middleware_and_schemas.py` | Modify | Update `ChatRequest` / `ChatResponse` schema tests for `session_id` removal and `422` rejection |
| `backend/tests/unit/test_catalog_seed.py` | Modify | Allow `decimal` import in `domain/ports.py` AST boundary check for `SpendLedger` |
| `backend/tests/integration/test_distributed_rate_limit_middleware.py` | Modify | Provide explicit `spend_cap_enabled=False` / in-memory quota & spend overrides for isolated RPM rate-limit tests |
| `backend/tests/integration/test_fastapi_endpoints.py` | Modify | Update existing `POST /api/v1/chat` test calls to use `X-Session-Token` header and omit `session_id` |
| `backend/tests/integration/test_phase2_e2e.py` | Modify | Update `POST /api/v1/chat` E2E assertions to use `X-Session-Token` header instead of JSON `session_id` |
| `backend/tests/integration/test_observability_pipeline.py` | Modify | Update `POST /api/v1/chat` observability test calls to use `X-Session-Token` header |
| `frontend/tests/integration/proxy-routes.test.ts` | Modify | Test `HttpOnly` per-market cookie map isolation, token stripping from browser, `401` cookie clear, and local `POST /api/v1/session-reset` |
| `frontend/tests/integration/app-shell.test.tsx` | Modify | Update `MarketWorkspaceSession` test fixtures from `sessionId` to `hasActiveSession` |
| `frontend/tests/integration/phase3-e2e.test.tsx` | Modify | Update mocked `ChatRequest` / `ChatResponse` and `MarketWorkspaceSession` assertions for token-free client JS |
| `frontend/tests/unit/api.test.ts`, `storage-and-format.test.ts`, `offer-card-and-banners.test.tsx`, `frontend/tests/integration/shopping-workspace.test.tsx` | Modify | Update contracts (`ChatRequest`/`ChatResponse` without `session_id`, `hasActiveSession`) and test spend-cap/quota/401 banners |

---

## 9. Execution Groups

- **Group 1 — Configuration, Hexagonal Ports & HMAC Session Signing**: Update `settings.py`, `.env.example`, `logging.py`, and `domain/ports.py`; implement `api/session_tokens.py`; verify with `test_session_tokens.py` + `ruff` + `mypy`.
- **Group 2 — Daily Quota Store & Global Spend Ledger Adapters**: Implement `adapters/quota/` (`memory.py`, `redis_store.py`, `factory.py`) with UTC-midnight TTL, fail-open quotas, and fail-closed spend cap + alert log; verify with `test_quota_and_spend_ledger.py`.
- **Group 3 — Workflow Spend-Cap Mode & Cache-Only Catalog**: Add `CachedCatalogProvider.get_cached_offers()`, `force_rule_fallback` in `intent.py`, `render_spend_cap_cache_miss_message()` in `templates.py`, and `spend_cap_mode` in `graph.py`; verify with unit/workflow tests.
- **Group 4 — FastAPI Gateway Enforcement & Lifespan Wiring**: Update `schemas.py`, `dependencies.py`, `middleware.py`, `routes.py`, and `main.py`; wire signer, quota store, and spend ledger; update existing backend tests and pass `test_session_quota_spend_endpoints.py` + full `pytest` + `evals`.
- **Group 5 — Next.js `HttpOnly` Cookie Proxy & Frontend Banners**: Update `proxy.ts`, `contracts.ts`, `storage.ts`, `api.ts`, `ShopSessionContext.tsx`, `i18n.ts`, `StatusBanner.tsx`, and `ShoppingWorkspace.tsx`; update and pass all Vitest unit/integration tests + `lint` + `typecheck` + `build`.

---

## 10. Risks & Trade-offs

| Risk / Trade-off | Impact | Mitigation |
|:---|:---|:---|
| Breaking existing backend/frontend tests that send or assert `ChatRequest.session_id` / `ChatResponse.session_id` | Existing test failures until migrated | Group 4 & 5 explicitly update Phase 2/3/4 test fixtures to use `X-Session-Token` header and `hasActiveSession`. |
| Missing `SESSION_SIGNING_SECRET` across multi-container production replicas | Containers reject each other's tokens with `401` | Fail fast at startup when `app_env == "production"` and `session_signing_secret` is unset or `< 32` bytes; ephemeral CSPRNG applies only to non-production. |
| `Secure` cookie attribute blocking local `http://localhost:3000` dev | Browser drops cookie on plain HTTP | Emit `Secure` when `NODE_ENV === "production"` or request is `https:`; document in §4 Assumption 3. |
| Spend-ledger drift from concurrent requests near cap | Slight overshoot by in-flight requests | Check cap pre-request and atomically `INCRBY` post-request; bounded `<= 2` fast LLM calls + 1 Serper call keeps any overshoot negligible (`< $0.003`). |

---

## 11. Open Questions

None. All phase-level decisions are resolved in [`spec/system-design.md`](../../system-design.md) (`D16`–`D27`), and minor implementation defaults are listed in `## 4. Assumptions to Confirm at STOP 1`.
