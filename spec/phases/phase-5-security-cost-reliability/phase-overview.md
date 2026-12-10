# Phase Overview: Phase 5 — Security, Cost Controls & Reliability Hardening

- **Phase branch**: `phase/5-security-cost-reliability`
- **Roadmap section**: `spec/roadmap.md` → Phase 5
- **Execution mode**: Phase mode (7 steps, stop after each; Sensitive Areas flagged for STOP 1, STOP 2, and `launch-review`)
- **Status**: Validated
- **Architecture explanation**: [phase-5-architecture.md](file:///C:/Users/sadim/.gemini/antigravity/brain/a3f9c856-6e63-4047-998c-825194bb1c3f/phase-5-architecture.md)
- **Sensitive areas touched**:
  - **Security boundaries & session signing (`spec/sdd-profile.md`)**: `backend/src/commerce_ai/config/settings.py` (`session_signing_secret` via `SecretStr` / env / Secrets Manager), `backend/src/commerce_ai/api/session_tokens.py` (`SessionTokenSigner` HMAC-SHA256 mint/verify), `backend/src/commerce_ai/api/routes.py` & `middleware.py` (`401` enforcement, quota/spend-cap enforcement), and `frontend/src/lib/proxy.ts` (`HttpOnly; SameSite=Lax` + `Secure` in prod/HTTPS `commerce_ai_sessions` per-market cookie map & local `/api/v1/session-reset`).
  - **Prompt-injection & output guardrails (`spec/sdd-profile.md`)**: `backend/src/commerce_ai/agent/guardrails.py` and `backend/src/commerce_ai/agent/prompts.py` (`scope` classification & 6-rule "Never Say" policy enforcement).
  - **Explicitly untouched Sensitive Areas**: `infra/aws/**`, `.github/workflows/**`, and `backend/migrations/**`.

---

## 1. Phase Goal & Why

Phase 5 hardens the **AI for E-Commerce** platform for safe, predictable public beta and general-availability (`GA`) operation by closing gaps `G1`–`G5` from [`spec/system-design.md`](../../system-design.md) before resuming the `v0.1.0-rc1` launch review (`D27`):

1. **Anonymous Session Security & Hard Cost Protection (Feature 5.1 — `G1`, `G2`)**:
   - Eliminate client-supplied `session_id` spoofing/cross-reads by issuing backend HMAC-signed 128-bit anonymous session tokens, storing per-market tokens inside a single `HttpOnly; Secure; SameSite=Lax` cookie managed by the `Next.js` proxy (and accepting a dedicated header token for API clients), and rejecting raw/invalid tokens with `HTTP 401`.
   - Enforce configurable daily per-session (`150/day`) and per-IP (`500/day`) quotas plus a global daily spend cap (`$40/day` GA, `$5/day` closed-beta default) covering **both LLM and Serper search spend**, automatically switching to cache-only degraded mode on breach or Redis outage.
2. **Scope Safety, Tier-0 Cost Reduction & Outage Resilience (Feature 5.2 — `G3`, `G4`, `G5`)**:
   - Add zero-extra-call `scope` classification (`shopping | out_of_scope | store_support`) inside the existing intent extraction call (`INV-04`) and enforce a documented **"Never Say"** policy across prompts, deterministic output guardrails, and new golden eval cases.
   - Cut LLM token usage and latency by introducing a deterministic **Tier-0 rule router** for greetings/thanks and simple session follow-ups (and plugging into Feature 5.1's spend-cap degraded flag), and changing `explain_mode` default from `auto` to `template` (`0` summary tokens by default).
   - Enforce a strict **3.0 s per-request deadline budget** across workflow stages (resolving the `8.0 s` LLM / `2.0 s` Serper conflict with the `3.0 s` P95 target), backed by **per-container in-memory circuit breakers** (`Gemini`, `Groq`, `Serper`), zero LLM retries (failover chain instead), and at most one in-budget `Serper` retry.

---

## 2. Features in This Phase

| Order | Roadmap ID | Folder | Size | Status | Depends on |
| :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | **Feature 5.1** | [`spec/features/feature-501-signed-sessions-quotas-spend-cap/`](../../features/feature-501-signed-sessions-quotas-spend-cap/) | Medium | ✅ Committed | Phases 1–4 (`main`) |
| 2 | **Feature 5.2** | [`spec/features/feature-502-scope-tier0-deadline-breakers/`](../../features/feature-502-scope-tier0-deadline-breakers/) | Medium | ✅ Committed | **Feature 5.1** |

### Execution Ordering & Scope Partition Rationale
- **Strict sequence (`5.1 → 5.2`)**: Feature 5.1 is implemented and locally committed first because it establishes the signed session identity boundary, Redis/in-memory quota & spend ledger infrastructure, and the **per-request degraded/spend-cap mode flag** that Feature 5.2's Tier-0 router plugs into.
- **Zero overlap**: Feature 5.1 leaves existing LLM routing (`explain_mode`, timeouts, circuit breakers) and `scope`/Never-Say guardrails untouched; it uses the **existing** rule-based parser fallback (`agent/intent.py`) + cache-only catalog when spend-cap mode triggers. Feature 5.2 then upgrades that path with Tier-0 follow-up routing, `scope`, Never-Say, `explain_mode="template"` default, the 3.0 s deadline budget, circuit breakers, and Serper retry.

---

## 3. Shared Decisions (apply to all features)

| # | Decision | Source | Rationale |
| :--- | :--- | :--- | :--- |
| **P1 (D16)** | **Configurable availability target**: `99.9%` GA target (`min 2–10` Multi-AZ templates from Phase 4/6) and `99.5%` closed-beta default (`1` instance) | `system-design.md` (`D16`) | Keeps beta costs minimal while Phase 5's in-memory circuit breakers and Redis fail-open/fail-closed rules work identically in single- or multi-instance topologies. |
| **P2 (D17, D22)** | **Global daily spend cap (`LLM + Serper`)**: `$40/day` GA, `$5/day` closed-beta default; **fail-closed** on Redis outage into spend-cap degraded mode (`Tier-0 + cache-only` + alert log, zero fabricated offers) | `system-design.md` (`D17`, `D22`) | Prevents runaway cloud/API bills even if Redis goes down; degrades honestly via cached verified offers or a localized degraded message. |
| **P3 (D18, D22)** | **Daily quotas (`150/session/day` + `500/IP/day`)**: configurable via `AppSettings`, tracked in Redis (`INCR` + UTC-midnight TTL); **fail-open** with local in-memory fallback counter if Redis is down; `HTTP 429` with `Retry-After` and localized Arabic/English message | `system-design.md` (`D18`, `D22`) | Blocks cookie-reset abuse with per-IP limits without locking out legitimate shoppers during transient Redis failures. |
| **P4 (D19, D20)** | **Server-signed anonymous sessions**: backend HMAC-signs 128-bit session tokens (`INV-01` secret key); `Next.js` proxy stores per-market session map in one `HttpOnly; Secure; SameSite=Lax` cookie; API clients pass a header token; raw `session_id` removed from `POST /api/v1/chat` and invalid/unsigned tokens fail with `HTTP 401` (missing token issues a fresh signed session) | `system-design.md` (`D19`, `D20`, `D4`) | Closes session-guessing / cross-read privacy risk (`G1`) while preserving zero-login anonymous UX (`mission.md` §5). |
| **P5 (D6)** | **Zero-extra-call `scope` + "Never Say" guardrails**: `scope` (`shopping \| out_of_scope \| store_support`) inside the existing structured intent schema (`INV-04`), fixed localized templates for non-shopping scopes, and 6-point "Never Say" policy enforced in prompts, `agent/guardrails.py`, and golden evals | `system-design.md` (`D6`, §3.3) | Prevents off-topic abuse, store-support hallucination, and brand/legal/PII violations without adding an extra LLM call. |
| **P6 (D10)** | **Tier-0 rule router + `template` summary default**: deterministic Tier-0 handles greetings/thanks and simple follow-ups when prior session intent exists (never guessing—escalates to Tier-1 if ambiguous); `explain_mode` default changes from `auto` to `template` (`0` summary tokens by default) | `system-design.md` (`D10`, §3.7) | Cuts ~30% of intent LLM calls and eliminates Call #2 tokens in the default path while keeping optional LLM summaries configurable. |
| **P7 (D11, D21)** | **3.0 s deadline budget + per-container circuit breakers + Serper retry policy**: each stage receives `min(stage_cap, deadline - now)`; current `llm_timeout_seconds=8.0` and `serper_timeout_seconds=2.0` are superseded by deadline-aware caps; per-container in-memory breakers for `Gemini`, `Groq`, `Serper` (`5` consecutive failures or `>= 50%` errors in `30 s` → open `30 s` → `1` half-open probe); `0` LLM retries, max `1` in-budget Serper retry | `system-design.md` (`D11`, `D21`, §3.8) | Eliminates 8 s hang tails during provider outages and satisfies the `<= 3.0 s` P95 cache-miss SLO (`mission.md` §4). |
| **P8 (D26, D27)** | **Phased delivery & RC gate**: Phase 5 covers `G1`–`G5`; caching/streaming/ops (`G6`–`G11`) remain in Phase 6; `v0.1.0-rc1` launch review stays paused until Phases 5–6 complete | `system-design.md` (`D26`, `D27`) | Keeps Phase 5 tightly scoped, testable, and cleanly separated from Phase 6 performance/ops work. |

---

## 4. Cross-Feature Architecture & Data Flow

```mermaid
flowchart TD
    User["Shopper Browser (Arabic RTL / English)"] -->|"Same-origin /api/v1/*"| Proxy["Next.js Proxy (5.1: HttpOnly per-market cookie map)"]
    APIClient["Direct API Client"] -->|"Signed token header"| GW
    Proxy -->|"Signed token header + trusted IP"| GW["FastAPI Gateway (5.1: HMAC Verify -> 401 on invalid/raw)"]

    GW -->|"Missing token -> issue new signed session"| Quotas["5.1 Quotas (150/session/day, 500/IP/day; Redis fail-open)"]
    Quotas -->|"Exceeded -> HTTP 429 + Retry-After"| User
    Quotas --> SpendCap["5.1 Global Spend Cap ($40 GA / $5 Beta LLM+Serper; Redis fail-closed)"]

    SpendCap -->|"Sets request flag: spend_cap_degraded = True/False"| GuardIn["5.2 Input Guardrails (injection, PII, bidi, length)"]
    GuardIn --> Budget["5.2 3.0s Deadline Budget Clock"]

    Budget -->|"spend_cap_degraded = True"| Tier0["5.2 Tier-0 Rule Router (greetings, follow-ups, rule fallback)"]
    Budget -->|"spend_cap_degraded = False"| Tier0
    Tier0 -->|"Needs Tier-1 & not degraded"| Tier1["5.2 Tier-1 Model Gateway (Gemini -> Groq; in-memory circuit breakers, 0 LLM retries)"]
    Tier1 -->|"scope = out_of_scope / store_support"| FixedTpl["5.2 Fixed Localized Template"]

    Tier0 -->|"Resolved shopping intent"| CatGate["Catalog Stage"]
    Tier1 -->|"scope = shopping"| CatGate

    CatGate -->|"spend_cap_degraded = True"| CacheOnly["5.1 Cache-Only Catalog (no Serper call)"]
    CatGate -->|"spend_cap_degraded = False"| LiveCat["5.2 Cache + Serper (circuit breaker + max 1 in-budget retry)"]

    CacheOnly -->|"Cache miss -> honest degraded reply"| OutGuard
    CacheOnly -->|"Cache hit"| Rank["Deterministic Value Ranker (INV-03)"]
    LiveCat --> Rank

    Rank --> Summary["5.2 Template Summary Default (explain_mode=template)"]
    Summary --> OutGuard["5.2 Output Guardrails (grounding, URLs, prices, Never-Say)"]
    OutGuard -->|"Record LLM + Serper USD cost"| SpendLedger["5.1 Redis Spend Ledger"]
    OutGuard -->|"Response + updated signed session"| Proxy
```

### Cross-Feature Contract (5.1 ↔ 5.2)
- **Feature 5.1 owns**:
  1. `SessionTokenSigner` (`api/session_tokens.py`): HMAC-SHA256 signing & constant-time `hmac.compare_digest` verification of 128-bit anonymous session tokens (`v1.<32-hex-sid>.<b64url-hmac>`) using `AppSettings.session_signing_secret` (`SecretStr`, required `>= 32` bytes in `production`). Removes `session_id` from both `ChatRequest` (`HTTP 422` if submitted) and `ChatResponse`; accepts/returns `X-Session-Token` header (`HTTP 401 invalid_session_token` on invalid/unsigned token, mints fresh token on omitted header).
  2. `Next.js` proxy (`frontend/src/lib/proxy.ts`): manages a single `HttpOnly; SameSite=Lax; Path=/` (`Secure` in prod/HTTPS) cookie (`commerce_ai_sessions`) storing per-market tokens (`EG`, `SA`, `AE`), strips client-sent `X-Session-Token` and strips `X-Session-Token` from browser responses, clears stale market entry on `401`, handles `POST /api/v1/session-reset` locally inside `proxy.ts` (`200` JSON without calling FastAPI), and forwards `X-Degraded-Mode: spend_cap`. Frontend `ShopSessionContext` / `storage.ts` / `contracts.ts` replace `sessionId` with `hasActiveSession: boolean`, and `StatusBanner.tsx` / `ShoppingWorkspace.tsx` render localized `429`, `401`, and `spend_cap` banners.
  3. Hexagonal `DailyQuotaStore` & `SpendLedger` ports (`domain/ports.py`) implemented in `adapters/quota/` (`memory.py`, `redis_store.py`, `factory.py`): UTC-daily `150/session/day` (`daily_session_quota`) + `500/IP/day` (`daily_ip_quota`) with Redis `INCR` + UTC-midnight TTL (`HTTP 429` + `Retry-After` + localized Arabic/English message; fail-open to `InMemoryDailyQuotaStore` on Redis outage), and combined LLM + Serper daily spend ledger (`daily_spend_cap_usd`, `$5.00/day` beta default, `$40.00/day` GA; fail-closed on configured Redis outage with `ERROR` alert log).
  4. **Exact hand-off interface to 5.2**: `ShoppingAssistantWorkflow.run_turn(..., spend_cap_mode: bool = False, spend_cap_reason: str | None = None)` exposes `spend_cap_mode` and `spend_cap_reason` (`"spend_cap_exceeded"` or `"spend_ledger_unavailable"`) in `_WorkflowState`, forcing `extract_turn_intent(..., force_rule_fallback=True, forced_degraded_reason=...)`, template summary, and `CachedCatalogProvider.get_cached_offers(intent)` cache-only lookup (`0` LLM/Serper calls; `TurnStatus.OK` with cached cards on hit, `TurnStatus.DEGRADED` + `render_spend_cap_cache_miss_message()` on miss, `HTTP 503 spend_cap_cache_miss` on `/api/v1/search` miss).
  5. **`AppSettings` fields owned by 5.1**: `session_signing_secret`, `daily_session_quota`, `daily_ip_quota`, `quota_key_prefix`, `quota_redis_cooldown_seconds`, `daily_spend_cap_usd`, `spend_cap_enabled`, `spend_ledger_key_prefix`, `serper_cost_per_call_usd`.
- **Feature 5.2 owns**:
  1. Zero-extra-call `IntentScope` (`shopping | out_of_scope | store_support`) inside the existing structured Call #1 extraction (`domain/models.py`, `agent/intent.py`, `TurnTraceRecord`), routing `out_of_scope` / `store_support` to fixed localized templates (`render_off_topic_message`, `render_store_support_message`) under public `TurnAction.OFF_TOPIC` / `TurnStatus.OFF_TOPIC` (`INV-04`, preserving Phase 3 REST contracts).
  2. Documented 6-rule **"Never Say"** guardrail policy enforced in system prompts (`agent/prompts.py`, `agent/intent.py`), deterministic post-LLM output validation (`validate_llm_output_prose` in `agent/guardrails.py`, falling back to `templates.py` with `llm_output_guardrail_fallback`), and expanded golden evals (`backend/tests/evals/golden_dataset.json`, `eval_runner.py`).
  3. **Tier-0 deterministic rule router** (`try_resolve_tier0` in `agent/tier0.py`) for greetings/thanks (`render_greeting_message` / `render_thanks_message`), obvious `out_of_scope`/`store_support`, and unambiguous follow-ups (*"بدّل للسعودية"*, *"أرخص"*, *"نون بس"*, *"قارن الأول والتاني"*) when `prior_intent` exists (escalating to Tier-1 whenever uncertain), **plugging into Feature 5.1's `spend_cap_mode` / `spend_cap_reason` and `force_rule_fallback` hooks** in `agent/graph.py` and `agent/intent.py` so Tier-0 executes before `_parse_with_rules` at `0` LLM calls.
  4. Changing `AppSettings.explain_mode` default from `"auto"` to `"template"`, fixing `llm_timeout_seconds` (`8.0 -> 1.2`) and `serper_timeout_seconds` (`2.0 -> 1.0`), and adding `request_deadline_seconds=3.0`, `llm_fallback_timeout_seconds=0.8`, `serper_max_retries=1`, `circuit_breaker_consecutive_failures=5`, `circuit_breaker_error_rate_threshold=0.5`, `circuit_breaker_window_seconds=30.0`, `circuit_breaker_open_seconds=30.0`, `circuit_breaker_min_samples=5`.
  5. Pure-Python `DeadlineBudget` (`ContextVar` propagation) and per-container in-memory `CircuitBreaker` / `CircuitBreakerRegistry` (`gemini`, `groq`, `serper`) in `domain/resilience.py` wired in `main.py`, `adapters/llm/*` (`0` LLM retries, primary -> fallback failover), and `adapters/catalog/*` (max `1` in-budget Serper retry, suppressed in `HALF_OPEN` probe state).

### Key Assumptions Consolidated for STOP 1 Confirmation
- **Headers & schemas (5.1)**: `X-Session-Token` header for signed tokens; `X-Degraded-Mode: spend_cap` header for spend-cap degradation; `session_id` removed from both `ChatRequest` (`422`) and `ChatResponse` (`hasActiveSession` in frontend `localStorage`); local `POST /api/v1/session-reset` in `proxy.ts`; `Secure` cookie flag applied on production/HTTPS (omitted on plain `http://localhost` dev); `/api/v1/search` shares per-IP daily quota and global spend cap (`503 spend_cap_cache_miss` on cache miss).
- **Resilience & routing defaults (5.2)**: `store_support` maps externally to `TurnAction.OFF_TOPIC` / `TurnStatus.OFF_TOPIC` (internal `IntentScope.STORE_SUPPORT`); `circuit_breaker_min_samples = 5` prevents 1-sample error-rate tripping; bare `"أرخص"` tightens to `0.80 * anchor` only when a price anchor exists (otherwise escalates to Tier-1); country switch clears stale `max_budget` unless restated; `HALF_OPEN` single Serper probe suppresses retries.

> [!WARNING]
> **Sensitive Areas Warning (`spec/sdd-profile.md`)**:
> 1. **Signing Keys & Secret Hygiene (`INV-01`)**: The HMAC session signing key MUST be stored as `SecretStr`, scrubbed in `collect_settings_secrets()`, `scrub_sensitive_text()`, `safe_summary()`, and `structlog` JSON logs, and NEVER logged or returned to browser JS.
> 2. **Session & Proxy Security Boundaries**: Removing raw `session_id` from `POST /api/v1/chat` and enforcing `HTTP 401` on tampered/unsigned tokens is a strict security boundary; the `Next.js` proxy must keep tokens strictly inside `HttpOnly; Secure; SameSite=Lax` cookies (`Secure` conditioned appropriately only for local HTTP dev if documented) and forward validated client IPs strictly via trusted-proxy rules.
> 3. **Prompt-Injection & "Never Say" Guardrails**: Changes to `agent/guardrails.py` and `agent/prompts.py` modify prompt-injection and output safety boundaries; every rule change MUST carry positive and adversarial negative tests in `tests/unit/` and `tests/evals/` with zero regressions on existing PII/injection/grounding checks.

### Phase-Wide Invariants (`spec/tech.md`)
- **`INV-01`**: Zero hardcoded secrets; HMAC signing key and API keys load via `pydantic-settings` / Secrets Manager and are scrubbed from all logs and errors.
- **`INV-02`**: Hexagonal boundary preserved (`domain/` and `agent/` depend on abstract ports for session, catalog, LLM, cache, and quota/spend-cap/breaker abstractions where external stores like Redis are involved; Redis/httpx stay in `adapters/`).
- **`INV-03`**: Deterministic Python ranking, Bayesian math, and cost accounting; `scope` / Tier-0 never perform LLM price math.
- **`INV-04`**: Strictly `<= 2` LLM calls per turn (`scope` rides inside Call #1; default `explain_mode="template"` and Tier-0 reduce typical turns to `0`–`1` LLM calls).
- **`INV-05`**: Strict zero hallucination across all degraded, spend-cap, circuit-breaker-open, and `Never Say` fallback paths.
- **`INV-07`**: Full backend test suite (`pytest`) and golden evals (`pytest tests/evals`) remain 100% offline deterministic with zero external API keys.
- **`INV-08`**: Graceful degradation when Redis, Gemini, Groq, or Serper fail or exceed budget/quota—never `HTTP 500` or fabricated offers.
- **`INV-09`**: Zero payment/PII storage; signed session payloads contain opaque random session IDs and expiry/signature metadata only—never PII.

---

## 5. Phase-Level Integration Validation (run in Step 5)

All automated commands below come directly from [`spec/sdd-profile.md`](../../sdd-profile.md):

- [x] **PI.1** — **End-to-End Integration Scenarios across Feature 5.1 & Feature 5.2** (executed offline via `tests/integration/` + `tests/evals/` + frontend Vitest suite):
  1. *Signed session + Tier-0 follow-up + template default*: Fresh client receives signed session (cookie map via Next.js proxy / header token for API), executes a search turn, then issues follow-ups (`"أرخص"`, `"بدّل للسعودية"`, `"نون بس"`, `"قارن الأول والتاني"`) → verified Tier-0 handles follow-ups with `0` LLM calls and `template` summary while preserving signed session isolation.
  2. *Invalid/raw `session_id` rejection*: Sending a raw `session_id` field in the JSON body (`HTTP 422`) or a tampered/unsigned/empty `X-Session-Token` header (`HTTP 401 invalid_session_token`) to `POST /api/v1/chat` → rejected with structured `ErrorResponse` and zero session state read/write.
  3. *Daily quota & Redis fail-open vs spend-cap fail-closed*: Exceeding `150/session/day` or `500/IP/day` returns `HTTP 429` + `Retry-After` + localized Arabic/English message; simulating Redis down keeps quotas fail-open (local counter) while forcing spend-cap into **degraded mode** (alert logged, Tier-0 + cache-only catalog, zero LLM/Serper calls, honest degraded reply on cache miss).
  4. *Spend-cap active hand-off (5.1 → 5.2)*: Reaching the daily USD spend cap (`LLM + Serper`) flips the per-request degraded flag, triggering Feature 5.2's Tier-0 path + cache-only lookup without calling `Gemini`, `Groq`, or `Serper`.
  5. *Scope & Never-Say enforcement*: `out_of_scope` (*"اكتبلي مقال عن الفضاء"*), `store_support` (Noon/Amazon refund/order query), and adversarial "Never Say" LLM output probes → fixed localized templates / guardrail fallback with `0` extra LLM calls and `0` hallucinations.
  6. *3.0 s deadline budget & per-container circuit breakers*: Simulated slow/failing `Gemini`, `Groq`, and `Serper` providers trip in-memory breakers after threshold (`5` consecutive or `>= 50%` in `30 s`), skip open providers instantly (`30 s` cooldown, `1` half-open probe), enforce `0` LLM retries and `<= 1` in-budget `Serper` retry, and stay bounded within the `3.0 s` turn deadline.
- [x] **PI.2** — **Full Offline Test Suites**:
  - Backend: `uv run --directory backend pytest -v`
  - Frontend: `npm --prefix frontend test` *(use `npm.cmd` in Windows PowerShell)*
- [x] **PI.3** — **Lint, Format, Lockfile, Type Check & Build**:
  - Lock check: `uv lock --directory backend --check`
  - Backend lint: `uv run --directory backend ruff check .`
  - Backend format: `uv run --directory backend ruff format --check .`
  - Backend types: `uv run --directory backend mypy src`
  - Frontend lint & types: `npm --prefix frontend run lint && npm --prefix frontend run typecheck`
  - Frontend build: `npm --prefix frontend run build`
- [x] **PI.4** — **Mandatory Extra Gate (Golden Evals)**:
  - Evals: `uv run --directory backend pytest tests/evals -v` *(must include new `out_of_scope`, `store_support`, "Never Say", and Tier-0 cases; `>= 90%` pass rate, `0%` hallucination, `<= 2` LLM calls)*

| Check | Command | Result | Date |
| :--- | :--- | :--- | :--- |
| Cross-feature integration (`PI.1`) | `uv run --directory backend pytest tests/integration/test_phase5_e2e.py -v` (+ existing 5.1/5.2 backend & frontend integration tests) | `7 passed` (`test_phase5_e2e.py`, `13.29s`; plus existing `test_session_quota_spend_endpoints.py`, `test_reliability_pipeline.py`, `proxy-routes.test.ts` `6 passed`, `shopping-workspace.test.tsx` `12 passed`) | `2026-12-10` |
| Full backend suite (`PI.2`) | `uv run --directory backend pytest -v` | `254 passed, 2 deselected` (`44.88s`; 2 `@pytest.mark.live` deselected) | `2026-12-10` |
| Golden eval gate (`PI.4`) | `uv run --directory backend pytest tests/evals -v` | `1 passed, 1 deselected` (`2.61s`; `39/39`, `100.00%` pass, `0.00%` hallucination, `100.00%` anti-acc/safety, `max_llm=2`, `max_cost=$0.0008090`) | `2026-12-10` |
| Backend lock / lint / format / types (`PI.3`) | `uv lock --directory backend --check`, `uv run --directory backend ruff check .`, `uv run --directory backend ruff format --check .`, `uv run --directory backend mypy src` | `uv lock --check` (`71` packages), `ruff check .` (`0` errors), `ruff format --check .` (`97` files), `mypy src` (`61` source files, `0` errors) | `2026-12-10` |
| Frontend tests (`PI.2`) | `npm --prefix frontend test` | `7 passed` files, `43 passed` tests (`16.00s`) | `2026-12-10` |
| Frontend lint / typecheck / build (`PI.3`) | `npm --prefix frontend run lint && npm --prefix frontend run typecheck && npm --prefix frontend run build` | `eslint` (`0` errors/warnings), `tsc --noEmit` (`0` errors), `next build` (`4/4` static pages, `0` errors, `33s`) | `2026-12-10` |

---

## 6. Risks & Stop Conditions

| Risk | Mitigation |
| :--- | :--- |
| **Session cookie vs. API client breakage across `Next.js` proxy and `FastAPI`** | Keep `Next.js` browser routes transparent via a single `HttpOnly; Secure; SameSite=Lax` per-market cookie map in `proxy.ts`, remove `session_id` cleanly from `ChatRequest` & `frontend/src/lib/contracts.ts`, and update frontend tests + backend integration tests together in Feature 5.1. |
| **Spend-cap accounting drift or false fail-open during Redis outage** | Track both LLM token USD cost and configurable per-call Serper USD cost in the spend ledger; enforce `D22` strictly so Redis failure fails **open** on per-session/IP quotas (local counter) but fails **closed** into cache-only degraded mode for the global spend cap. |
| **Tier-0 rule router guessing ambiguous follow-ups (`D10`)** | Enforce strict confidence gating: Tier-0 only handles greetings/thanks and unambiguous follow-up patterns when a prior `active_intent` exists in the verified session; any ambiguity escalates to Tier-1 unless spend-cap degraded mode is active. |
| **3.0 s deadline budget starvation between LLM failover and Serper retry** | Propagate `deadline = start + 3.0s` through workflow nodes using `min(stage_cap, deadline - now)` (`<= 50 ms` guard/Tier-0, `<= 1.2 s` primary LLM, remaining for fallback, `<= 1.0 s` catalog with retry only if remaining budget allows). |
| **False positives in "Never Say" output guardrails on valid Arabic shopping text** | Scope regex/rule patterns carefully (e.g., store impersonation, medical/legal/financial claims, ungrounded prices/coupons) and test against the full Arabic/English golden dataset before committing. |
| **`AppSettings` field name collisions between Feature 5.1 and Feature 5.2** | Partition config prefixes cleanly (`session_signing_*` / `quota_*` / `spend_cap_*` in 5.1 vs. `deadline_*` / `circuit_breaker_*` / `tier0_*` / `explain_mode` in 5.2) and cross-verify both specs via `@spec-verifier` before STOP 1. |
| **Sensitive Area regression (signing keys, `401` bypass, or guardrail weakening)** | Explicitly flag all Sensitive Area files in STOP 1, `phase-5-architecture.md`, and STOP 2, and enforce negative security tests (`401`, tampered HMAC, injection/Never-Say probes) in `validation.md`. |

**Stop conditions**: Stop and ask the human if a feature stays red after `2` fix attempts, or if any fix requires changing project intent, scope, or a `spec/tech.md` invariant.

---

## 7. Execution Log (filled by the orchestrator)

| Feature | Subagent result | Validation | Local commit | Notes |
| :--- | :--- | :--- | :--- | :--- |
| **Feature 5.1** | ✅ Implemented by fresh subagent (`4ac6ddd8`) across Groups 1–5 (HMAC session signing, `HttpOnly` proxy cookie jar, daily quotas, spend ledger, `spend_cap_mode` hand-off, UI banners) | ✅ Orchestrator re-verified: `230 passed, 2 deselected` full backend (`29.09s`), `tests/evals` `1 passed, 1 deselected` (`2.22s`), `uv lock --check`, `ruff check .`, `ruff format --check .` (`90` files), `mypy src` (`58` files), `43 passed` frontend (`15.59s`), `eslint`, `tsc --noEmit`, `next build`; subagent `T7.1` ASGI smoke green; `T6.1` manual browser check preserved `[ ]` | `feat(security-cost): implement Feature 5.1 signed sessions, daily quotas and global spend cap` | Sensitive Areas (`session_tokens.py`, `settings.py`, `routes.py`, `proxy.ts`); small spec sync in `plan.md` §8 (`domain/pricing.py` extracted from `adapters/observability/pricing.py` for `INV-02`) |
| **Feature 5.2** | ✅ Implemented by fresh subagent (`87ec3888`) across Groups 1–5 (`IntentScope`, 6-rule "Never Say" guardrails, Tier-0 router + `spend_cap_mode` hook, `template` default, `DeadlineBudget` + `CircuitBreakerRegistry`, golden evals) | ✅ Orchestrator re-verified: `56 passed` targeted (`3.79s`), `247 passed, 2 deselected` full backend (`30.12s`), `tests/evals` `1 passed, 1 deselected` (`2.00s`; `39/39`, `100.00%` pass, `0.00%` hallucination, `100.00%` anti-acc/safety, `max_llm=2`, `max_cost=$0.0008090`), `uv lock --check`, `ruff check .`, `ruff format --check .` (`96` files), `mypy src` (`61` files); `T6.1` manual browser check preserved `[ ]` | `feat(agent-resilience): implement Feature 5.2 scope, Never-Say guardrails, Tier-0 router and 3s deadline circuit breakers` | Sensitive Area (`agent/guardrails.py`, `agent/prompts.py`); small spec sync in `plan.md` §6 (`adapters/llm/_resilience.py` shared LLM deadline/breaker helper) |
