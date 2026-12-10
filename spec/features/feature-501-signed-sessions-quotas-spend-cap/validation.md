# Validation Criteria: Feature 5.1 — Signed Anonymous Sessions, Daily Quotas & Global Spend Cap

## 1. Success Definition

Feature 5.1 is complete when:
1. All `POST /api/v1/chat` requests authenticate via backend HMAC-SHA256-signed 128-bit `X-Session-Token` headers (minting on absence, `HTTP 401` on invalid/unsigned tokens, `HTTP 422` if raw `session_id` is sent in the JSON body), and the Next.js proxy isolates per-market tokens inside a single `HttpOnly; SameSite=Lax` (`Secure` in prod/HTTPS) cookie so browser JS never accesses tokens.
2. Daily session (`150/day`) and IP (`500/day`) quotas return `HTTP 429` with `Retry-After` and localized Arabic/English messages while failing open to local counters when Redis is unavailable.
3. The global daily spend ledger (`LLM + Serper`, `$5/day` default) switches requests into `spend_cap_mode=True` (`0` LLM calls, `0` Serper calls, rule-parser + cache-only catalog + honest degraded cache-miss message) on breach or configured-Redis outage (`fail-closed` + alert log).
4. All backend unit/integration/eval suites (`pytest`, `ruff`, `mypy`), frontend unit/integration/lint/typecheck/build suites (`vitest`, `eslint`, `tsc`, `next build`), and manual checks pass offline with zero fabricated results.

---

## 2. Requirement Traceability

| Requirement | Checks |
|:---|:---|
| R1 | T1.1, T1.2 |
| R2 | T2.1, T3.1 |
| R3 | T2.1, T3.1 |
| R4 | T2.4, T3.5 |
| R5 | T2.4, T3.5 |
| R6 | T1.3, T2.2 |
| R7 | T1.4, T3.2 |
| R8 | T2.2, T3.2 |
| R9 | T1.5, T2.3 |
| R10 | T1.5, T1.6, T3.3 |
| R11 | T1.7, T2.3 |
| R12 | T1.7, T2.3, T3.4 |
| R13 | T2.5, T3.5, T6.1 |
| NFR1 | T1.1, T1.2, T3.1, T3.5 |
| NFR2 | T1.8 |
| NFR3 | T1.7, T2.3, T3.4 |
| NFR4 | T4.1, T4.2, TX.1 |
| NFR5 | T3.2, T3.3 |
| NFR6 | T1.7, T2.5, T6.1 |

---

## 3. Verification Tiers

### Tier 1: Unit Verification
- [x] T1.1 — `SessionTokenSigner` mints 128-bit `v1.<32-hex>.<sig>` tokens, verifies valid tokens deterministically, and rejects tampered/malformed/unsigned/wrong-key tokens (`backend/tests/unit/test_session_tokens.py`).
- [x] T1.2 — `AppSettings` validates `session_signing_secret`, redacts it in `safe_summary()` / `scrub_sensitive_text()`, allows ephemeral CSPRNG key in `development`, and fails fast in `app_env="production"` if unset or `< 32` bytes (`backend/tests/unit/test_session_tokens.py`).
- [x] T1.3 — `RedisDailyQuotaStore` (`fakeredis`) and `InMemoryDailyQuotaStore` enforce `daily_session_quota` (`150`) and `daily_ip_quota` (`500`), set UTC-midnight TTLs, and roll over cleanly at UTC midnight (`backend/tests/unit/test_quota_and_spend_ledger.py`).
- [x] T1.4 — `RedisDailyQuotaStore` fails open to `InMemoryDailyQuotaStore` on `RedisError`/`TimeoutError`, opens cooldown, and recovers after cooldown (`backend/tests/unit/test_quota_and_spend_ledger.py`).
- [x] T1.5 — `RedisSpendLedger` (`fakeredis`) and `InMemorySpendLedger` accumulate micro-dollar LLM + Serper costs and report `cap_exceeded=True` at `>= daily_spend_cap_usd` (`backend/tests/unit/test_quota_and_spend_ledger.py`).
- [x] T1.6 — `RedisSpendLedger` fails closed (`spend_cap_active=True`, reason `spend_ledger_unavailable`) and emits a credential-scrubbed `ERROR` alert log on Redis failure (`backend/tests/unit/test_quota_and_spend_ledger.py`).
- [x] T1.7 — `ShoppingAssistantWorkflow.run_turn(..., spend_cap_mode=True)` executes `0` LLM calls, `0` live Serper calls, uses rule parser + template summary on L1 cache hit, and returns `TurnStatus.DEGRADED` with localized AR/EN message on cache miss (`backend/tests/unit/test_agent_graph.py`).
- [x] T1.8 — Hexagonal boundary check confirms `domain/`, `agent/`, and `api/` contain zero `redis` imports (`backend/tests/unit/test_quota_and_spend_ledger.py`).

### Tier 2: Integration Verification
- [x] T2.1 — FastAPI `ASGITransport`: `POST /api/v1/chat` without `X-Session-Token` mints a new signed token header and persists multi-turn state across follow-ups using that `X-Session-Token`; `ChatResponse` omits `session_id` (`backend/tests/integration/test_session_quota_spend_endpoints.py`).
- [x] T2.2 — FastAPI `ASGITransport`: exceeding `daily_session_quota` or `daily_ip_quota` across `/api/v1/chat` and `/api/v1/search` returns `HTTP 429`, `Retry-After`, and localized `ErrorResponse` (`backend/tests/integration/test_session_quota_spend_endpoints.py`).
- [x] T2.3 — FastAPI `ASGITransport`: spend ledger reaching `daily_spend_cap_usd` switches subsequent `/api/v1/chat` and `/api/v1/search` requests to `spend_cap_mode=True` with `X-Degraded-Mode: spend_cap` (`0` LLM/Serper calls; cached hits succeed with cards; misses degrade honestly) (`backend/tests/integration/test_session_quota_spend_endpoints.py`).
- [x] T2.4 — Next.js Route Handlers (`proxy.ts`): isolates `EG`/`SA`/`AE` tokens inside `HttpOnly; SameSite=Lax` `commerce_ai_sessions` cookie, strips client `X-Session-Token`, strips `X-Session-Token` from browser response, and clears market entry on `POST /api/v1/session-reset` (`frontend/tests/integration/proxy-routes.test.ts`).
- [x] T2.5 — Frontend Workspace (`ShoppingWorkspace.tsx`, `StatusBanner.tsx`, `ShopSessionContext.tsx`): sends no `session_id`, stores `hasActiveSession` (zero tokens in `localStorage`), renders daily quota `429`, `401` session-expired retry, and subtle `spend_cap` banner preserving cached Top-3 cards (`frontend/tests/integration/shopping-workspace.test.tsx`, `frontend/tests/unit/offer-card-and-banners.test.tsx`).

### Tier 3: Error & Edge-Case Verification
- [x] T3.1 — Tampered signature, truncated token, empty `X-Session-Token: ""`, unsigned raw UUID, and JSON body containing `session_id` return `HTTP 401` (`invalid_session_token`) or `HTTP 422` (`validation_error`) with zero secrets leaked (`backend/tests/integration/test_session_quota_spend_endpoints.py`).
- [x] T3.2 — Mid-flight Redis outage during quota check does not return `HTTP 500`; requests succeed via local fallback counter and trigger `429` once local counter exceeds quota (`backend/tests/integration/test_session_quota_spend_endpoints.py`).
- [x] T3.3 — Mid-flight Redis outage during spend check fails closed into `spend_cap_mode=True` with `X-Degraded-Mode: spend_cap` and `ERROR` alert log (`backend/tests/integration/test_session_quota_spend_endpoints.py`).
- [x] T3.4 — `POST /api/v1/search` cache miss under `spend_cap_mode=True` returns `HTTP 503` `spend_cap_cache_miss` without calling `SerperShoppingProvider` (`backend/tests/integration/test_session_quota_spend_endpoints.py`).
- [x] T3.5 — Proxy clears corrupted/tampered `commerce_ai_sessions` cookie cleanly on `401` and ignores corrupted `localStorage` `sessionId` fields (`frontend/tests/integration/proxy-routes.test.ts`, `frontend/tests/unit/storage-and-format.test.ts`).

### Tier 4: Regression Checks
- [x] T4.1 — Full backend suite passes 100% offline: `uv run --directory backend pytest -v`.
- [x] T4.2 — Full frontend suite passes 100% offline: `npm.cmd --prefix frontend test`.

### Tier 5: Build, Lint & Type Checks
- [x] T5.1 — Backend lint & format clean: `uv run --directory backend ruff check .` and `uv run --directory backend ruff format --check .`.
- [x] T5.2 — Backend strict type check clean: `uv run --directory backend mypy src`.
- [x] T5.3 — Frontend lint & TypeScript check clean: `npm.cmd --prefix frontend run lint` and `npm.cmd --prefix frontend run typecheck`.
- [x] T5.4 — Frontend production build succeeds: `npm.cmd --prefix frontend run build`.

### Tier 6: Manual / Visual Verification
- [ ] T6.1 — Launch backend (`uv run --directory backend uvicorn commerce_ai.main:app --reload --port 8000`) and frontend (`npm.cmd --prefix frontend run dev`) → open `http://localhost:3000`:
  1. Send an Arabic shopping query → verify Top-3 cards render, `localStorage` contains zero session tokens, and DevTools/response confirms `commerce_ai_sessions` cookie is `HttpOnly`.
  2. Click "New Chat" → verify active market chat resets and next turn starts a fresh session without clearing other markets.
  3. Set `DAILY_SPEND_CAP_USD=0` (or trigger cap) → verify cached query returns Top-3 cards with subtle spend-cap banner and uncached query shows honest Arabic degraded reply.

### Tier 7: API / CLI / Application Checks
- [x] T7.1 — ASGI smoke via `curl`/PowerShell `Invoke-WebRequest`: `POST /api/v1/chat` without `X-Session-Token` returns `200` with `X-Session-Token` header; `POST /api/v1/chat` with `X-Session-Token: tampered` returns `401` JSON `ErrorResponse`; `POST /api/v1/chat` with `{"message":"hi","session_id":"raw"}` returns `422`.

### Extra Gates (from `spec/sdd-profile.md`)
- [x] TX.1 — Mandatory golden AI evaluation suite passes offline (`>= 90%`): `uv run --directory backend pytest tests/evals -v`.

---

## 4. Automated Execution Commands

```text
uv run --directory backend pytest tests/unit/test_session_tokens.py tests/unit/test_quota_and_spend_ledger.py tests/integration/test_session_quota_spend_endpoints.py -v
uv run --directory backend pytest -v
uv run --directory backend pytest tests/evals -v
uv run --directory backend ruff check .
uv run --directory backend ruff format --check .
uv run --directory backend mypy src
npm.cmd --prefix frontend test
npm.cmd --prefix frontend run lint
npm.cmd --prefix frontend run typecheck
npm.cmd --prefix frontend run build
```

---

## 5. Execution Results (filled in execute mode)

| Check | Result (✅ / ❌ / ⏭ N/A) | Evidence (command output summary, counts) |
|:---|:---|:---|
| Feature 5.1 Unit & Integration (`pytest`) | ✅ | `uv run --no-sync --directory backend pytest tests/unit/test_session_tokens.py tests/unit/test_quota_and_spend_ledger.py tests/integration/test_session_quota_spend_endpoints.py -v` -> `12 passed in 2.98s`; `pytest tests/unit/test_agent_graph.py -v` -> `18 passed in 1.53s` |
| T4.1 Full Backend Regression (`pytest -v`) | ✅ | `uv run --no-sync --directory backend pytest -v` -> `230 passed, 2 deselected in 27.64s` (2 live-marked tests deselected by default config) |
| TX.1 Golden AI Evaluation Suite | ✅ | `uv run --no-sync --directory backend pytest tests/evals -v` -> `1 passed, 1 deselected in 1.54s` |
| T5.1–T5.2 Backend Lint, Format & Typecheck | ✅ | `ruff check .` -> `All checks passed!`; `ruff format --check .` -> `90 files already formatted`; `mypy src` -> `Success: no issues found in 58 source files` |
| T2.4–T2.5, T3.5, T4.2 Frontend Suite (`vitest`) | ✅ | `npm.cmd --prefix frontend test` -> `7 passed (7)`, `43 passed (43)` in `15.27s` |
| T5.3–T5.4 Frontend Lint, Typecheck & Build | ✅ | `npm.cmd --prefix frontend run lint` (`0` errors); `npm.cmd --prefix frontend run typecheck` (`0` errors); `npm.cmd --prefix frontend run build` (`Compiled successfully`, 4 routes built) |
| T7.1 ASGI HTTP Smoke Check | ✅ | Ephemeral `uvicorn` on `127.0.0.1:18751` (`APP_ENV=development CATALOG_PROVIDER_MODE=seed LLM_PROVIDER_MODE=fake`): missing header -> `200` + `X-Session-Token: v1.*` & no body `session_id`; `X-Session-Token: tampered` -> `401 invalid_session_token`; JSON with `session_id` -> `422 validation_error` (`extra_forbidden`) |
| T6.1 Manual Browser Check | ⏳ Pending Human | Unticked in §3 for human live browser inspection (`localhost:3000` with DevTools cookie + `localStorage` verification) |
