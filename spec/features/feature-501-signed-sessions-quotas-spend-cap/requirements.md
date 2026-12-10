# Requirements: Feature 5.1 — Signed Anonymous Sessions, Daily Quotas & Global Spend Cap

> Decisions and behaviors traced to [`spec/system-design.md`](../../system-design.md) (`D4`, `D5`, `D17`–`D22`), [`spec/tech.md`](../../tech.md) (`INV-01`–`INV-09`), and [`plan.md`](plan.md). Every requirement maps to at least one concrete check in [`validation.md`](validation.md).

## 1. Functional Requirements

| ID | Requirement | Validated by (`validation.md`) |
|:---|:---|:---|
| **R1** | The backend must mint and HMAC-SHA256-sign a 128-bit CSPRNG anonymous session identifier (`v1.<32-hex-sid>.<b64url-hmac>`) using `AppSettings.session_signing_secret`, and verify incoming tokens in constant time (`hmac.compare_digest`). | T1.1, T1.2 |
| **R2** | `POST /api/v1/chat` request (`ChatRequest`) and response (`ChatResponse`) JSON schemas must not contain `session_id`; submitting a raw `session_id` in the JSON body must be rejected (`HTTP 422`), and session tokens must travel exclusively via the `X-Session-Token` HTTP header. | T2.1, T3.1 |
| **R3** | On `POST /api/v1/chat`, an omitted `X-Session-Token` header must issue a new signed session token in the `X-Session-Token` response header, whereas a present invalid, empty, malformed, or unsigned `X-Session-Token` must be rejected with `HTTP 401` `ErrorResponse` (`error_code="invalid_session_token"`) before loading sessions, incrementing quotas, or invoking the workflow. | T2.1, T3.1 |
| **R4** | The Next.js server proxy (`frontend/src/lib/proxy.ts`) must store per-market (`EG`, `SA`, `AE`) signed tokens in a single `HttpOnly; SameSite=Lax; Path=/` (`Secure` in production/HTTPS) cookie (`commerce_ai_sessions`), strip any client-supplied `X-Session-Token` request header, inject the active market's cookie token upstream, update the cookie map from upstream `X-Session-Token`, and strip `X-Session-Token` from browser responses so client JS never sees tokens. | T2.4, T3.5 |
| **R5** | When the backend returns `HTTP 401` (`invalid_session_token`), the Next.js proxy must remove that market's stale entry from `commerce_ai_sessions` via `Set-Cookie`; `POST /api/v1/session-reset` must clear the specified market's cookie entry on "New Chat" without affecting other markets. | T2.4, T3.5 |
| **R6** | The backend must enforce configurable UTC-daily quotas of `150` messages/session/day (`daily_session_quota`) on `POST /api/v1/chat` and `500` requests/IP/day (`daily_ip_quota`) across `POST /api/v1/chat` and `POST /api/v1/search` using Redis `INCR` with UTC-midnight TTL expiry. | T1.3, T2.2 |
| **R7** | On Redis connection errors, timeouts, or unavailability, `RedisDailyQuotaStore` must fail open to a bounded local in-memory fallback counter and log a credential-scrubbed warning. | T1.4, T3.2 |
| **R8** | Exceeding either `daily_session_quota` or `daily_ip_quota` must return `HTTP 429` `ErrorResponse` (`daily_session_quota_exceeded` / `daily_ip_quota_exceeded`), a `Retry-After` header equal to seconds remaining until UTC midnight, and a clear localized Arabic/English message. | T2.2, T3.2 |
| **R9** | The system must track combined daily LLM token cost and live Serper search cost (`calculate_turn_cost` / `calculate_search_cost`) in a UTC-daily spend ledger (`daily_spend_cap_usd`, default `$5.00` closed beta, configurable `$40.00` GA). | T1.5, T2.3 |
| **R10** | When `daily_spend_cap_usd` is reached—or when `redis_url` is configured and Redis is unavailable during spend checking—the spend ledger must **fail closed** into `spend_cap_mode=True` (and emit a structured alert log on Redis outage). When `redis_url` is `None` (local dev / offline `pytest`), an in-memory spend ledger must preserve deterministic offline behavior. | T1.5, T1.6, T3.3 |
| **R11** | `ShoppingAssistantWorkflow.run_turn()` must expose `spend_cap_mode: bool = False` and `spend_cap_reason: str | None = None` so Feature 5.1 (and Feature 5.2's Tier-0 router) can activate per-request spend-cap degraded behavior. | T1.7, T2.3 |
| **R12** | When `spend_cap_mode=True`, the workflow must force the existing rule-based intent parser (`0` LLM calls), disable Call #2 explain LLM (`0` LLM calls), and perform cache-only catalog lookup (`CachedCatalogProvider.get_cached_offers`, `0` Serper calls): cache hits return verified ranked offers with template summary (`status=ok`, `degraded_reason` set, `X-Degraded-Mode: spend_cap`), while cache misses return `status=degraded`, `top_offers=[]`, and an honest Arabic/English degraded reply (`POST /api/v1/search` cache miss returns `HTTP 503` `spend_cap_cache_miss`). | T1.7, T2.3, T3.4 |
| **R13** | The frontend UI (`StatusBanner.tsx`, `ShoppingWorkspace.tsx`, `i18n.ts`, `ShopSessionContext.tsx`) must store zero session tokens/IDs (`hasActiveSession: boolean`), render a clear localized daily-quota `429` banner, render a `401` session-reset retry banner, and render a subtle `spend_cap` degraded banner while preserving cached Top-3 cards when returned. | T2.5, T3.5, T6.1 |

---

## 2. Non-Functional Requirements

| ID | Requirement | Validated by (`validation.md`) |
|:---|:---|:---|
| **NFR1** | **Secret & Token Hygiene (`INV-01`, `INV-09`)**: `session_signing_secret` must load solely from `AppSettings` / env / Secrets Manager (never hardcoded); in `app_env="production"` startup must fail fast if unset or `< 32` bytes; `session_signing_secret` and `X-Session-Token` values must never appear in logs, `ErrorResponse`, `safe_summary()`, or browser `localStorage`. | T1.1, T1.2, T3.1, T3.5 |
| **NFR2** | **Hexagonal Boundaries (`INV-02`)**: `DailyQuotaStore` and `SpendLedger` must be defined as `@runtime_checkable` protocols in `domain/ports.py`; all `redis.asyncio` imports must stay confined to `adapters/quota/`. | T1.8 |
| **NFR3** | **Bounded Cost & Grounding (`INV-04`, `INV-05`)**: Under `spend_cap_mode=True`, every turn executes strictly `0` LLM calls and `0` live Serper calls and never fabricates fallback offers on cache miss. | T1.7, T2.3, T3.4 |
| **NFR4** | **Offline Test Determinism (`INV-07`)**: All unit, integration, eval, and frontend test suites must pass 100% offline with zero external Redis, PostgreSQL, LLM, or Serper keys. | T4.1, T4.2, TX.1 |
| **NFR5** | **Graceful Degradation (`INV-08`)**: Redis outages must never raise unhandled `HTTP 500` errors on `/api/v1/chat` or `/api/v1/search` (quotas fail open; spend cap fails closed into cache-only mode). | T3.2, T3.3 |
| **NFR6** | **Bilingual & RTL Parity**: All new `401`, `429`, spend-cap degraded templates, and UI banners must support Arabic (`RTL`) and English (`LTR`) cleanly. | T1.7, T2.5, T6.1 |

---

## 3. Constraints (must NOT do / change)

- **C1**: Must preserve all `spec/tech.md` invariants (`INV-01` through `INV-09`).
- **C2**: Must NOT implement Feature 5.2 items (`scope` field, Never-Say list, Tier-0 rule router, `explain_mode="template"` default, 3.0 s deadline budget, container circuit breakers, or Serper retry).
- **C3**: Must NOT add new PostgreSQL tables or Alembic migrations (`backend/migrations/**`), nor modify `.github/workflows/**` or `infra/aws/**`.
- **C4**: Must NOT hardcode any signing keys, API keys, or Redis passwords in code, tests, or `.env.example` (`INV-01`).

---

## 4. Dependencies & Assumptions

- **Depends on**: Completed Phases 1–4 (`AppSettings`, `SlidingWindowRateLimitMiddleware`, `CachedCatalogProvider`, `extract_turn_intent`, `pricing.py`, `proxy.ts`), plus `spec/system-design.md` (`D16`–`D27`).
- **Environment variable names (values never stored)**: `SESSION_SIGNING_SECRET`, `DAILY_SESSION_QUOTA`, `DAILY_IP_QUOTA`, `QUOTA_KEY_PREFIX`, `QUOTA_REDIS_COOLDOWN_SECONDS`, `DAILY_SPEND_CAP_USD`, `SPEND_CAP_ENABLED`, `SPEND_LEDGER_KEY_PREFIX`, `SERPER_COST_PER_CALL_USD`.
- **Assumptions**: Listed explicitly in `plan.md` §4 (`Assumptions to Confirm at STOP 1`).
