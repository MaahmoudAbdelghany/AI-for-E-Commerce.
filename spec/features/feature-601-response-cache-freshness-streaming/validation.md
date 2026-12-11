# Validation Criteria: Feature 6.1 — L2 Response Cache, Prompt Caching, Freshness & SSE Streaming

## 1. Success Definition
Feature 6.1 is validated when: (1) `PROMPT_VERSION` / `SCORING_VERSION` fingerprint tests, `AppSettings` freshness/version settings (`catalog_version`, `sale_mode`, `sale_mode_cache_ttl_seconds`, `response_cache_enabled`), `ProductOffer.fetched_at` stamping and read-time freshness guards, L1 key namespacing, and L2 deterministic response caching all pass 100 % offline; (2) L3 static-prefix prompt ordering (with unchanged grounding/Never-Say text) and Gemini/OpenAI-compatible `cached_input_tokens` parsing, pricing discount, and Langfuse metadata/usage reporting pass offline; (3) `POST /api/v1/chat/stream` emits `intent` → `offers` → `summary` → `done` (or sanitized `error`) on the shared `LangGraph` `astream` workflow with identical Phase 5 session/quota/spend-cap gating, disconnect safety, and `chat_turn_completed` logging; (4) the `Next.js` proxy pipes SSE unbuffered while preserving the `HttpOnly` signed-session cookie map (`Sensitive Area`), the frontend renders progressively with pre-first-event fallback, and `OfferCard` displays localized AR/EN "last updated" relative timestamps; and (5) all backend and frontend regression suites, lint/format/type/build gates, and the offline golden eval gate (`>= 90 %` pass, `0 %` hallucination, `<= $0.002` unit cost) pass cleanly.

---

## 2. Requirement Traceability

| Requirement | Checks |
| :--- | :--- |
| **R1** (Version constants + fingerprints) | T1.1, T2.2 |
| **R2** (`catalog_version` setting + invalidation) | T1.2, T2.2, T2.4 |
| **R3** (`SALE_MODE` TTL + `safe_summary` + `.env.example`) | T1.2, T2.3 |
| **R4** (`ProductOffer.fetched_at` stamping & preservation) | T1.3, T1.4, T1.10, T2.1, T2.4 |
| **R5** (Read-time freshness guard on L1/L2) | T1.6, T2.4 |
| **R6** (Deterministic L2 key + full resolved intent) | T1.5, T2.1, T2.2 |
| **R7** (L2 write policy: deterministic ok turns only) | T1.6, T2.5 |
| **R8** (L2 read path, session save, telemetry, quotas) | T2.1, T2.7, T7.1 |
| **R9** (L2 resilience on error/corrupt/disabled) | T1.6, T3.5, T3.6 |
| **R10** (`cache_layer` telemetry + frontend contract) | T1.7, T1.12, T2.1, T2.5 |
| **R11** (L3 static-prefix ordering, no `cachedContents`) | T1.8, TX.1 |
| **R12** (Cached-token accounting & discounted pricing) | T1.9, T1.11, T2.9 |
| **R13** (Versions in `TurnTraceRecord`, Langfuse & `chat_turn_completed` log) | T2.9 |
| **R14** (`POST /api/v1/chat/stream` SSE + gate parity + single spend) | T1.13, T2.7, T2.8, T7.1 |
| **R15** (Single shared `astream` workflow path, sink isolation) | T2.6, T3.7 |
| **R16** (Disconnect-safe completion & sanitized `error` event) | T3.3, T3.4 |
| **R17** (Proxy SSE pipe & unchanged cookie logic — Sensitive) | T2.10 |
| **R18** (Frontend streaming client, fallback rules & kill switch) | T1.14, T2.11, T3.1, T3.2 |
| **R19** ("Last updated" on `OfferCard` + storage preservation) | T1.15, T1.16, T1.17, T6.3 |
| **R20** (Per-IP RPM rate limiting on `/api/v1/chat/stream`) | T1.13, T2.8 |
| **NFR1** (Latency: L2 hit `< 300 ms`, `intent` before catalog) | T2.1, T2.6 |
| **NFR2** (Cost & `<= 2` LLM calls, non-negative discount) | T1.9, T2.1, T2.6, TX.1 |
| **NFR3** (Grounding: identical offers, L2 re-validation, real `fetched_at`) | T2.1, T2.7, T3.6, TX.1 |
| **NFR4** (Security & privacy: no tokens/PII/stack traces) | T1.5, T2.9, T2.10, T3.3 |
| **NFR5** (100 % offline determinism + hexagonal AST boundary) | T1.18, T4.1, T4.2 |
| **NFR6** (Backward compatibility + legacy JSON parsing) | T1.3, T4.1, T4.2, T5.1, T5.2, T5.3, T5.4, T5.5, T5.6, T5.7 |
| **NFR7** (i18n AR/EN, Latin digits, RTL `dir="auto"`, `aria-live`) | T1.15, T1.16, T6.1, T6.3 |

---

## 3. Verification Tiers

### Tier 1: Unit Verification
- [x] **T1.1** — `PROMPT_VERSION` / `SCORING_VERSION` fingerprint tests pass for current constants and fail when prompt/template/scoring outputs or config are mutated without bumping versions (`backend/tests/unit/test_version_fingerprints.py`).
- [x] **T1.2** — `AppSettings` accepts valid `catalog_version` (`[A-Za-z0-9._-]`, 1–32 chars), rejects invalid values, computes `effective_cache_ttl_seconds = min(sale_mode_cache_ttl_seconds, cache_ttl_seconds)` when `sale_mode=True`, exposes all 4 new settings in `safe_summary()`, and documents them in `backend/.env.example` (`backend/tests/unit/test_config_and_models.py`).
- [x] **T1.3** — `ProductOffer.fetched_at` accepts timezone-aware datetimes and normalizes to UTC, rejects naive datetimes, parses legacy JSON lacking `fetched_at`, and `TurnTelemetry` / `TurnTraceRecord` accept legacy payloads (`backend/tests/unit/test_config_and_models.py`).
- [x] **T1.4** — `SeedCatalogProvider` stamps injectable UTC `fetched_at` on every returned offer; `SerperShoppingProvider` (`httpx.MockTransport`) stamps UTC `fetched_at` upon receipt (`backend/tests/unit/test_catalog_seed.py`, `backend/tests/unit/test_catalog_serper.py`).
- [x] **T1.5** — L2 key builder (`agent/response_cache.py`) produces identical keys for equivalent resolved `SearchIntent`s, changes on every key component (`country`, `store`, `intent.language`, normalized query, `max_budget`, `min_rating`, `exclude_keywords`, `include_accessories`, response language, `PROMPT_VERSION`, `SCORING_VERSION`, effective `ScoringConfig` fingerprint, `catalog_version`), and never embeds `session_id` or raw user message (`backend/tests/unit/test_response_cache.py`).
- [x] **T1.6** — L2 cacheability predicate allows only `action=search`, `status=ok`, `used_template_summary=True`, no degraded reason, `>= 1` offer, and `spend_cap_mode=False`; L2 payload freshness helper rejects entries whose oldest `fetched_at` exceeds effective TTL or lacks `fetched_at`; `response_cache_enabled=False` disables reads/writes (`backend/tests/unit/test_response_cache.py`).
- [x] **T1.7** — `cache_layer` resolver returns `"l2"`, `"l1"`, `"miss"`, or `None` accurately across L2 hit, L1 hit (incl. spend-cap L1 hit), upstream miss/failure, and non-catalog turns (`backend/tests/unit/test_response_cache.py`).
- [x] **T1.8** — Call #1 and Call #2 prompt builders keep system instructions first, Call #1 user JSON places stable fields before `message` as the final key, Never-Say and grounding text remain intact, and zero `cachedContents` requests are sent (`backend/tests/unit/test_guardrails_and_intent.py`).
- [x] **T1.9** — `ModelRate` / `calculate_llm_call_cost` computes `(input - cached) * input_rate + cached * cached_rate` when a cached rate is configured, applies no discount when absent, never returns `< 0`, and never exceeds undiscounted cost (`backend/tests/unit/test_observability.py`).
- [x] **T1.10** — Ranking, guardrails, and LLM prompts ignore `ProductOffer.fetched_at` (`backend/tests/unit/test_ranking.py` / `backend/tests/unit/test_guardrails_and_intent.py`).
- [x] **T1.11** — Gemini adapter parses `usageMetadata.cachedContentTokenCount`, OpenAI-compatible adapter parses `usage.prompt_tokens_details.cached_tokens`, invalid/missing values become `0`, values clamp to `0..input_tokens`, and `ModelRouterLLMClient` preserves `cached_input_tokens` on fallback (`backend/tests/unit/test_llm_clients.py`).
- [x] **T1.12** — Frontend contracts & storage preserve optional `fetched_at` and `cache_layer` across serialization/restore without dropping valid timestamps (`frontend/tests/unit/storage-and-format.test.ts`).
- [x] **T1.13** — Backend SSE framing (`api/sse.py`) produces valid UTF-8 `event:` + single-line `data:` (`ensure_ascii=False`) + blank line; stream event schemas validate; `/api/v1/chat/stream` is listed in `DEFAULT_RATE_LIMITED_PATHS` (`backend/tests/unit/test_api_middleware_and_schemas.py`).
- [x] **T1.14** — Frontend incremental SSE parser (`frontend/src/lib/sse.ts`) handles split TCP/fetch chunks, CRLF/LF delimiters, comment heartbeats, and multi-event chunks (`frontend/tests/unit/sse-parser.test.ts`).
- [x] **T1.15** — `formatLastUpdated` (`frontend/src/lib/format.ts`) formats relative minutes/hours in Arabic and English with Latin digits, shows "just now" / `الآن` under 60 s and for future timestamps, and returns `null` for missing/invalid ISO timestamps (`frontend/tests/unit/storage-and-format.test.ts`).
- [x] **T1.16** — `OfferCard` renders the localized "last updated" line with `dir="auto"` when `fetched_at` is valid and omits it when absent or invalid (`frontend/tests/unit/offer-card-and-banners.test.tsx`).
- [x] **T1.17** — `storage.ts` round-trips `fetched_at` (valid ISO only; invalid stripped) and `cache_layer` on stored messages (`frontend/tests/unit/storage-and-format.test.ts`).
- [x] **T1.18** — AST boundary test verifies `agent/response_cache.py`, `agent/graph.py`, and `domain/*` import no vendor (`redis`, `httpx`, `langfuse`, `structlog`) or `commerce_ai.adapters.*` modules (`backend/tests/unit/test_config_and_models.py`).

### Tier 2: Integration Verification
- [x] **T2.1** — L2 miss → L2 hit across two different sessions with equivalent intents returns identical offers (preserving original `fetched_at`), `0` catalog calls, `cache_layer="l2"`, `catalog_called=False`, `catalog_cache_hit=True`, `used_template_summary=True`, `0` catalog/Call #2 cost, saves session state for follow-ups, and completes offline in `< 300 ms` (`backend/tests/integration/test_response_cache_workflow.py`).
- [x] **T2.2** — Changing `PROMPT_VERSION`, `SCORING_VERSION`, effective `ScoringConfig`, `catalog_version`, budget, rating, store, or response language misses the prior L2 entry and recomputes (`backend/tests/integration/test_response_cache_workflow.py`).
- [x] **T2.3** — `CachedCatalogProvider` with `sale_mode=True` writes L1 with `effective_cache_ttl_seconds` (`600` vs `1800`) and namespaces keys by `catalog_version` (`backend/tests/integration/test_cached_catalog.py`).
- [x] **T2.4** — L1 and L2 read-time freshness guards reject entries whose oldest `fetched_at` is older than `effective_cache_ttl_seconds` (injectable clock) or whose L2 offers lack `fetched_at`, triggering a fresh fetch (`backend/tests/integration/test_cached_catalog.py`, `backend/tests/integration/test_response_cache_workflow.py`).
- [x] **T2.5** — Non-cacheable turns (clarify, off-topic, refused, compare, degraded, `explain_mode="llm"`, `spend_cap_mode=True`) never write to L2; `cache_layer` reports `null` or `"l1"`/`"miss"` appropriately; spend-cap mode still reads L2 on a valid hit (`backend/tests/integration/test_response_cache_workflow.py`).
- [x] **T2.6** — `ShoppingAssistantWorkflow.run_turn` with and without `event_sink` produces identical `ChatTurnResult`s (excluding `latency_ms`) across search miss, L2 hit, compare, clarify, off-topic, refused, and degraded paths; `intent` is emitted before any catalog call; LLM call count is unchanged (`backend/tests/unit/test_agent_graph.py`).
- [x] **T2.7** — `POST /api/v1/chat/stream` emits `intent` → `offers` → `summary` → `done` in order, `done` matches `/api/v1/chat`'s `ChatResponse` shape (incl. `request_id`, `status`, `telemetry`, preserved `fetched_at`), sets `X-Session-Token` / `X-Request-ID` / `X-Degraded-Mode` headers, and records spend + daily quotas once (`backend/tests/integration/test_chat_stream_endpoint.py`).
- [x] **T2.8** — `/api/v1/chat/stream` enforces identical signed-session (`401`), schema (`422`), daily session/IP quota (`429`), and per-IP RPM limiter (`429`) gates as `/api/v1/chat` before starting the stream (`backend/tests/integration/test_chat_stream_endpoint.py`).
- [x] **T2.9** — Langfuse ingestion payload includes cached tokens in generation usage and `cache_layer` / `prompt_version` / `scoring_version` / `catalog_version` in trace metadata; both `/api/v1/chat` and `/api/v1/chat/stream` emit `chat_turn_completed` once per turn with `endpoint`, `cache_layer`, `prompt_version`, `scoring_version`, `catalog_version`, `latency_ms`, and `request_id` and no raw user message/session id/secret (`backend/tests/unit/test_observability.py`, `backend/tests/integration/test_chat_stream_endpoint.py`, `backend/tests/integration/test_fastapi_endpoints.py`).
- [x] **T2.10** — `Next.js` proxy allows `POST /api/v1/chat/stream` (405 on GET, 404 on unallowlisted multi-segment paths), streams SSE body unbuffered with `no-cache, no-transform` and `X-Accel-Buffering: no`, injects the market's cookie token, strips browser/upstream `X-Session-Token`, updates `HttpOnly` cookie map, clears on 401, and keeps `/api/v1/chat` identical (`frontend/tests/integration/proxy-routes.test.ts`).
- [x] **T2.11** — `ShoppingWorkspace` renders progressive status on `intent`, cards on `offers`, reply on `summary`, finalizes on `done` (including `X-Degraded-Mode`), and falls back seamlessly to `/api/v1/chat` on pre-first-event stream failure (`frontend/tests/integration/shopping-workspace.test.tsx`).

### Tier 3: Error & Edge-Case Verification
- [x] **T3.1** — Frontend `streamChatTurn` falls back to `/api/v1/chat` once on network error, 500/502/503, 404/405, non-SSE content-type, or empty stream close; does **not** fall back on 401/413/422/429 or when `NEXT_PUBLIC_CHAT_STREAMING=false` (`frontend/tests/unit/api.test.ts`).
- [x] **T3.2** — Stream drop after `intent` or `offers` does **not** fall back to REST and raises retriable `stream_interrupted`; `error` SSE event maps to `ApiClientError`; abort/epoch guards discard stale stream chunks (`frontend/tests/unit/api.test.ts`, `frontend/tests/integration/shopping-workspace.test.tsx`).
- [x] **T3.3** — Unexpected workflow exception mid-stream emits one sanitized `error` event (`error_code="internal_error"`, `retriable=True`, `request_id`; zero stack traces or secrets) and no `done` event (`backend/tests/integration/test_chat_stream_endpoint.py`).
- [x] **T3.4** — Client disconnect mid-stream does not cancel the background turn task: session state, spend recording, and `chat_turn_completed` log still complete (`backend/tests/integration/test_chat_stream_endpoint.py`).
- [x] **T3.5** — `CacheStoreError` on L2 `get` or `set` degrades gracefully to a normal miss/un-cached turn with zero HTTP 5xx (`backend/tests/integration/test_response_cache_workflow.py`).
- [x] **T3.6** — Corrupt L2 JSON or offers failing domain re-validation are treated as L2 misses and never returned to the caller (`backend/tests/integration/test_response_cache_workflow.py`).
- [x] **T3.7** — Exceptions raised by `event_sink` inside `run_turn` are swallowed and logged without changing `ChatTurnResult` (`backend/tests/unit/test_agent_graph.py`).

### Tier 4: Regression Checks
- [x] **T4.1** — Full backend test suite passes offline: `uv run --directory backend pytest -v` (all existing Phase 1–5 + new Phase 6.1 tests pass; `@pytest.mark.live` deselected).
- [x] **T4.2** — Full frontend test suite passes offline: `npm --prefix frontend test` (all Vitest unit and integration specs pass).

### Tier 5: Build, Lint & Type Checks
- [x] **T5.1** — Backend lockfile check clean: `uv lock --directory backend --check`.
- [x] **T5.2** — Backend lint clean: `uv run --directory backend ruff check .`.
- [x] **T5.3** — Backend format check clean: `uv run --directory backend ruff format --check .`.
- [x] **T5.4** — Backend type check clean: `uv run --directory backend mypy src`.
- [x] **T5.5** — Frontend lint clean: `npm --prefix frontend run lint` (invoke via `npm.cmd` in Windows PowerShell).
- [x] **T5.6** — Frontend type check clean: `npm --prefix frontend run typecheck` (invoke via `npm.cmd` in Windows PowerShell).
- [x] **T5.7** — Frontend production build clean: `npm --prefix frontend run build` (invoke via `npm.cmd` in Windows PowerShell).

### Tier 6: Manual / Visual Verification
- [ ] **T6.1** — Progressive SSE rendering: launch backend (`uv run --directory backend uvicorn commerce_ai.main:app --reload --port 8000`) and frontend (`npm --prefix frontend run dev`), submit an Arabic query (`عايز سماعة بلوتوث أنكر تحت ٢٠٠٠ جنيه`) in `http://localhost:3000`, open DevTools Network tab → confirm `POST /api/v1/chat/stream` returns `200 text/event-stream`, progress state updates on `intent`, Top-3 cards render on `offers` before the final summary completes, and a repeated identical query completes in `< 300 ms` (`cache_layer="l2"`).
- [ ] **T6.2** — Fallback check: set `NEXT_PUBLIC_CHAT_STREAMING=false` (or block `/api/v1/chat/stream` before first byte in DevTools) and send a query → confirm the UI seamlessly falls back to `POST /api/v1/chat` and displays verified Top-3 cards without user-visible errors.
- [ ] **T6.3** — "Last updated" AR/EN & RTL check: inspect `OfferCard` in Arabic (`RTL`) and switch UI language to English (`LTR`) → confirm `آخر تحديث: الآن` / `آخر تحديث: قبل X دقيقة` and `Last updated: just now` / `Last updated: X minutes ago` render with Latin digits, proper alignment (`dir="auto"`), and survive a page reload from `localStorage`.

### Tier 7: API / CLI / Application Checks
- [x] **T7.1** — FastAPI ASGI/Uvicorn offline smoke check (`TestClient` / `httpx.AsyncClient(ASGITransport)`): `POST /api/v1/chat/stream` with valid/missing token returns `200 text/event-stream` (`intent` → `offers` → `summary` → `done` matching `/api/v1/chat` schema with `fetched_at` and `cache_layer`), and a repeat call returns `cache_layer="l2"`.

### Extra Gates
- [x] **TX.1** — Offline golden evaluation suite passes: `uv run --directory backend pytest tests/evals -v` (`>= 90 %` pass rate, `0.00 %` hallucination, `100 %` anti-accessory/safety, `max_llm <= 2`, unit cost `<= $0.002`).

---

## 4. Automated Execution Commands
```text
uv run --directory backend pytest tests/unit/test_version_fingerprints.py tests/unit/test_response_cache.py tests/unit/test_config_and_models.py tests/unit/test_catalog_seed.py tests/unit/test_catalog_serper.py tests/unit/test_llm_clients.py tests/unit/test_observability.py tests/unit/test_guardrails_and_intent.py tests/unit/test_agent_graph.py tests/unit/test_api_middleware_and_schemas.py tests/integration/test_cached_catalog.py tests/integration/test_response_cache_workflow.py tests/integration/test_chat_stream_endpoint.py tests/integration/test_fastapi_endpoints.py -v
uv run --directory backend pytest -v
uv run --directory backend pytest tests/evals -v
uv lock --directory backend --check
uv run --directory backend ruff check .
uv run --directory backend ruff format --check .
uv run --directory backend mypy src
npm --prefix frontend test
npm --prefix frontend run lint
npm --prefix frontend run typecheck
npm --prefix frontend run build
```

---

## 5. Execution Results
| Check | Result (✅ / ❌ / ⏭ N/A) | Evidence (command output summary, counts) |
| :--- | :--- | :--- |
| Feature 6.1 targeted backend suite (`T1.1`–`T1.18`, `T2.1`–`T2.9`, `T3.3`–`T3.7`) | ✅ | `uv run --directory backend --no-sync pytest tests/unit/test_version_fingerprints.py ... tests/integration/test_fastapi_endpoints.py -v` → `122 passed in 15.62s` |
| `T4.1` Full offline backend suite | ✅ | `uv run --directory backend --no-sync pytest -v -m "not live"` → `272 passed, 2 deselected in 56.27s` |
| `TX.1` Golden evaluation suite | ✅ | `uv run --directory backend --no-sync pytest tests/evals -v` → `1 passed, 1 deselected in 2.42s` |
| `T5.1` Backend lockfile check | ✅ | `uv lock --directory backend --check` → `Resolved 71 packages in 2ms` (exit 0) |
| `T5.2` Backend ruff lint | ✅ | `uv run --directory backend --no-sync ruff check .` → `All checks passed!` (exit 0) |
| `T5.3` Backend ruff format check | ✅ | `uv run --directory backend --no-sync ruff format --check .` → `104 files already formatted` (exit 0) |
| `T5.4` Backend mypy strict | ✅ | `uv run --directory backend --no-sync mypy src` → `Success: no issues found in 64 source files` (exit 0) |
| `T4.2` Frontend Vitest unit & integration suite (`T1.12`, `T1.14`–`T1.17`, `T2.10`–`T2.11`, `T3.1`–`T3.2`) | ✅ | `npm.cmd --prefix frontend test` → `8 test files passed, 50 passed in 31.91s` |
| `T5.5` Frontend eslint | ✅ | `npm.cmd --prefix frontend run lint` → exit 0 |
| `T5.6` Frontend typecheck | ✅ | `npm.cmd --prefix frontend run typecheck` (`tsc --noEmit`) → exit 0 |
| `T5.7` Frontend production build | ✅ | `npm.cmd --prefix frontend run build` (`next build`) → compiled cleanly (exit 0) |
| `T7.1` FastAPI ASGI offline SSE + L2 smoke check | ✅ | `ASGITransport` smoke test against `POST /api/v1/chat/stream` → `200 text/event-stream` (`intent` → `offers` → `summary` → `done`), turn 1 `miss` with 3 offers + `fetched_at`, turn 2 `l2` (`T7.1_SMOKE_OK miss l2 3`) |
| `T6.1`–`T6.3` Manual UI / DevTools verification | ⏭ Human | Left unchecked for human live-browser verification (`STOP 2` handoff instructions included). |
