# Plan: Feature 6.1 — L2 Response Cache, Prompt Caching, Freshness & SSE Streaming

- **Roadmap ID**: Feature 6.1
- **Folder**: `spec/features/feature-601-response-cache-freshness-streaming/`
- **Phase branch**: `phase/6-performance-streaming-ops`
- **Phase overview (authoritative)**: [`phase-overview.md`](../../phases/phase-6-performance-streaming-ops/phase-overview.md) — shared decisions `P1`–`P14` and the Cross-Feature Contract
- **Size**: Medium — 5 execution groups across config/domain freshness primitives, LLM adapters/pricing, the LangGraph workflow, the FastAPI layer, and the Next.js proxy + UI. No new dependency, no new table, no new invariant.
- **Status**: Committed

---

## 1. Objective & Why

Feature 6.1 closes gaps `G6`, `G7`, and `G8` from [spec/system-design.md](../../system-design.md) (§3.4 caching, §3.5 freshness, §3.9 streaming, §3.11 versioning) and the first Phase 6 roadmap item in [spec/roadmap.md](../../roadmap.md). It serves the mission targets in [spec/mission.md](../../mission.md) §4: P95 ≤ 300 ms on cache hits, ≤ 3.0 s on misses, unit cost ≤ \$0.002, and 0 % hallucinated facts.

What the shopper and the operator get:
1. **Faster repeat answers (`G6`)**: an **L2 response cache** stores the final, deterministic, guardrail-approved Top-3 answer keyed by the fully resolved intent, so a repeated intent skips catalog fetch, ranking, and summary.
2. **Cheaper LLM calls (`G6`)**: **L3 implicit provider prompt caching** — static prompt prefix first, provider-reported cached tokens parsed and discounted in cost accounting.
3. **Never serve answers from an old prompt, scoring profile, or catalog (`G7`)**: `PROMPT_VERSION`, `SCORING_VERSION` (guarded by fingerprint tests), and an `AppSettings.catalog_version` are part of every L1/L2 key and appear in traces and logs.
4. **Honest freshness (`G7`)**: `SALE_MODE` shortens price freshness from 30 to 10 minutes; every offer carries its real `fetched_at`, and every card shows a localized "last updated X min ago".
5. **Lower perceived latency (`G8`)**: `POST /api/v1/chat/stream` (SSE) emits `intent` → `offers` → `summary` → `done` so cards appear before the summary. The browser streams by default through the Next.js proxy and falls back to `/api/v1/chat` automatically if the stream fails before the first event.
6. **Operable metrics foundation**: a standardized per-turn `structlog` event carrying `cache_layer`, `prompt_version`, `scoring_version`, and `catalog_version` (Feature 6.2 extends the same event).

---

## 2. Scope

### In scope
- **Versioning (`P3`)**: `PROMPT_VERSION` in `agent/prompts.py`, `SCORING_VERSION` in `config/scoring.py`, fingerprint unit tests, and `AppSettings.catalog_version` (default `"1"`).
- **Freshness (`P4`)**: `AppSettings.sale_mode` (default `False`), `sale_mode_cache_ttl_seconds` (default `600`), an `effective_cache_ttl_seconds` helper, `ProductOffer.fetched_at` (optional, timezone-aware UTC) stamped at upstream fetch time and preserved through L1, L2, and session storage, plus a read-time freshness guard.
- **L1 key versioning**: `CachedCatalogProvider` namespaces its keys with `catalog_version` and writes with the effective TTL.
- **L2 response cache (`P1`)**: a key builder, a cacheability policy, and read/write steps inside `ShoppingAssistantWorkflow` using the existing `CacheStore` port.
- **L3 implicit prompt caching (`P2`)**: static-prefix ordering of the Call #1 and Call #2 requests; parsing of Gemini `usageMetadata.cachedContentTokenCount` and OpenAI-compatible `usage.prompt_tokens_details.cached_tokens`; cached-token pricing in `domain/pricing.py`; cached tokens in Langfuse usage.
- **Telemetry (`P7` subset owned by 6.1)**: additive `TurnTelemetry.cache_layer`; `TurnTraceRecord` + Langfuse metadata gain `cache_layer`, `prompt_version`, `scoring_version`, `catalog_version`; a new per-turn `structlog` event `chat_turn_completed` with those fields (plus `endpoint`, `latency_ms`, and `request_id`) emitted once per turn by both chat endpoints.
- **SSE endpoint (`P5`)**: `POST /api/v1/chat/stream`, its event schemas, a gate shared with `/api/v1/chat` (signed session, quotas counted once, spend cap), RPM limiter coverage, and disconnect-safe completion.
- **Proxy streaming (`P5`, Sensitive Area)**: `frontend/src/lib/proxy.ts` allowlists `chat/stream`, pipes the SSE body without buffering, and applies the **unchanged** `HttpOnly` signed-session cookie logic.
- **Frontend**: SSE parser, `streamChatTurn` client with pre-first-event fallback, progressive rendering in `ShoppingWorkspace`, "last updated" on `OfferCard` (AR/EN), contract and storage updates, plus a `NEXT_PUBLIC_CHAT_STREAMING` kill switch.

### Out of scope (explicit exclusions)
- **Feature 6.2**: `POST /api/v1/feedback`, the `request_id → session hash` binding, `TelemetryTracer.record_feedback`, 👍/👎 UI, the remaining per-turn log fields (`tier`, `status`, `degraded_reason`, `scope`, `cost_usd`, `breaker_open`), CloudWatch templates, RUNBOOK sections, and live-eval workflow/version stamping. 6.1 only leaves a single post-turn hook point that both chat endpoints share.
- **Feature 6.3**: `DistributedLock` / Redis single-flight, autoscaling parameters, the sale-day playbook (including how `SALE_MODE` is set in `infra/aws/**`), cache warming, and Locust.
- **Not built**: no explicit/paid `cachedContents` API (`P2`); no token-by-token LLM streaming (the summary is sent whole); no embedding/semantic cache (`D7`); no message queue.
- **Untouched**: `backend/migrations/**` (`D25`), `api/session_tokens.py` (signing), `infra/**`, `.github/workflows/**`, `frontend/src/app/api/v1/[...path]/route.ts` (the catch-all already routes `chat/stream` and is `force-dynamic`), and public enums `TurnAction` / `TurnStatus`.

---

## 3. Decisions

| # | Decision | Source | Rationale |
| :--- | :--- | :--- | :--- |
| **D1** | **L2 stores deterministic results only**: post-guardrail Top-3 offers + ranking result + template summary + status + source mode. It is written only when `action=search`, `status=ok`, `used_template_summary=true`, no degraded reason, ≥ 1 offer, and not in spend-cap mode. It is never written for clarify, off-topic, refused, compare, degraded, or LLM-summary turns. | `P1`, `INV-03`, `system-design.md` §3.4 | Zero risk of replaying free LLM prose or a partial/degraded state. |
| **D2** | **L2 key** = namespace + `catalog_version` + `PROMPT_VERSION` + `SCORING_VERSION` + a fingerprint of the **effective** `ScoringConfig` + response language + a digest of the **full resolved `SearchIntent`** (country, store, language, normalized query slug, `max_budget`, `min_rating`, `exclude_keywords`, `include_accessories`). It never contains the session id or the raw message. | `P1`, `P3` + agent refinement (see A2) | `catalog_cache_key()` alone omits budget and rating, which change the ranking. The effective-config fingerprint also invalidates on env-tuned weights. Equal resolved intents from different phrasings still share an entry. |
| **D3** | **L2 lookup happens after `parse` → `route`** (post session-context merge, Tier-0 or Tier-1), only for `search` turns with a resolved intent. A hit skips `fetch_catalog`, `rank_offers`, and `explain`, then still runs `save_session` (so `last_intent` and `last_ranked_offers` are updated for follow-ups). Quotas still count; L2 reads are also allowed in spend-cap mode. | `P1` + agent default (A5) | Follow-ups such as "هات حاجة أرخص" resolve to a new intent → a different key. Cache reads cost nothing, so spend-cap turns benefit. |
| **D4** | **Version constants + fingerprint tests**: `PROMPT_VERSION` fingerprints the Call #1 system prompt (`agent/intent.py`), the Call #2 system prompts (`agent/prompts.py`), the request-building shape for a fixed fixture, and the deterministic template output (`agent/templates.py`) for a fixed fixture. `SCORING_VERSION` fingerprints the default `ScoringConfig` plus the `rank_top_offers` output for a fixed fixture. The test keeps a `{version: sha256}` registry and fails when the computed fingerprint does not match the registered value for the current version. | `P3` + agent refinement (A3) | L2 stores template summaries and rankings, so template or ranking-code changes must invalidate too, not only prompt strings. Fixture-output hashing ignores pure refactors. |
| **D5** | **`catalog_version`** is an `AppSettings` string (default `"1"`, charset `[A-Za-z0-9._-]`, 1–32 chars) prefixed into L1 and L2 keys. Bumping it makes every old entry unreachable. | `P3` | One-env-var global flush without touching Redis. |
| **D6** | **Effective TTL** = `min(sale_mode_cache_ttl_seconds, cache_ttl_seconds)` when `sale_mode` is on, else `cache_ttl_seconds`. It applies to L1 and L2 writes. Read at startup; changing it requires a redeploy. | `P4`, `system-design.md` §3.5 | Sale mode can never lengthen freshness; no validator conflict when `cache_ttl_seconds < 600` in tests. |
| **D7** | **Read-time freshness guard**: an L1 or L2 entry whose oldest offer `fetched_at` is older than the effective TTL (or missing in an L2 entry) is treated as a miss. | `P4`, `INV-05` + agent refinement (A4) | Honors the ≤ 30 / ≤ 10 min target even after enabling `SALE_MODE` on top of entries written with the 30-min TTL, and even when an L2 entry was written from an already-aging L1 hit. |
| **D8** | **`fetched_at` stamping**: `SeedCatalogProvider` and `SerperShoppingProvider` stamp UTC `fetched_at` at fetch time (injectable clock). `CachedCatalogProvider` stamps any offer still missing it before the L1 write, and never rewrites an existing value. Ranking, guardrails, and LLM prompts ignore the field. | `P4`, `INV-05` | A cache hit shows the real fetch time, not the response time. Keeping it out of prompts keeps the L3 prefix stable. |
| **D9** | **Implicit prompt caching only**: system instructions stay first and the Call #1 user JSON puts stable fields before the variable `message` (last). The guardrail and Never-Say text stays semantically identical. Prompts are **not** padded to reach provider minimum cache sizes. | `P2`, Sensitive Area (prompt guardrails) | Zero infra cost. Padding would raise cost for an uncertain hit rate (A6). |
| **D10** | **Cached-token accounting**: `LLMResponse` and `LLMCallUsage` gain `cached_input_tokens` (clamped to `0..input_tokens`, absent → `0`, preserved by `ModelRouterLLMClient`). `ModelRate` gains an optional cached-input rate, and cost = uncached × input rate + cached × cached rate. A model without a configured cached rate gets **no discount** (conservative). | `P2` | Measurable savings that can never under-report spend. |
| **D11** | **SSE emission = one shared execution path via LangGraph `astream(stream_mode="updates")`**: the workflow's single turn core consumes graph updates, keeps the merged state, and maps node completions to public events through a pure mapper. `run_turn(...)` gains an optional keyword `event_sink`; REST passes none. **Rejected**: (a) duplicating the workflow in the route; (b) passing a queue into every node (couples nodes to transport); (c) `astream_events` (verbose and version-sensitive). | `P5` + agent decision (requested in brief) | Nodes stay unchanged; REST and SSE share 100 % of business logic. Equivalence is tested. |
| **D12** | **Event contract**: every successful stream emits exactly one `intent`, one `offers` (possibly `[]`), one `summary`, then one `done`, in that order. `intent` fires as soon as routing resolves the action/intent (before any catalog work). For guard-refused turns it fires right before `offers`. `offers` fires after ranking, an L2 hit, or a saved-offer compare. `summary` fires after explain/respond. `done` carries the exact `ChatResponse` JSON the REST endpoint would return (incl. `request_id`, final `status`, `telemetry`). A terminal `error` event carries a sanitized `ErrorResponse`. | `P5`, `system-design.md` §3.9 | A uniform state machine for the client; `done` is a drop-in for the REST body. |
| **D13** | **Stream runner**: the route runs the gate (shared helper with `/api/v1/chat`: signed session verify/mint, IP + session quota **once**, spend-cap check), then starts the turn as a background task that pushes events into a queue. Spend recording and the per-turn log happen in that task. The SSE response streams from the queue. Pre-stream failures (401/422/429) return the **same JSON envelopes and status codes** as `/api/v1/chat`. A client disconnect stops writing but never cancels the task (bounded by the 3.0 s deadline). | `P5`, `P14` | Headers (`X-Session-Token`, `X-Request-ID`, `X-Degraded-Mode`) are known before the body, so the proxy can set the cookie before piping. Session, spend, and trace stay consistent on disconnect. The task-local `ContextVar` deadline budget stays safe. |
| **D14** | **Proxy streaming** (Sensitive Area): `chat/stream` is allowlisted as a 2-segment POST route (every other multi-segment path stays 404). Upstream `200 text/event-stream` responses are piped as a `ReadableStream` (no `await text()`), with `Content-Type: text/event-stream; charset=utf-8`, `Cache-Control: no-cache, no-transform`, `X-Accel-Buffering: no`. The cookie map logic is **reused unchanged**: strip browser `X-Session-Token`, inject the token for the body's market, set the `HttpOnly` cookie from upstream `X-Session-Token` before returning, clear on 401, never expose the token. Non-SSE upstream responses take the existing JSON path. Abort-listener cleanup is deferred until the stream ends. | `P5`, `P14`, overview risk table | Progressive rendering without weakening the Phase 5 boundary; `no-transform` prevents compression buffering. |
| **D15** | **Client fallback rules**: fall back to `/api/v1/chat` exactly once if the stream fails **before the first event** (network error, 5xx, 404/405, non-SSE content type, stream closed with no event). **No fallback** on 401/413/422/429 (surfaced exactly like REST errors, avoiding a double quota hit) or after the first event (retriable `stream_interrupted` error). An `error` event maps to `ApiClientError`. `NEXT_PUBLIC_CHAT_STREAMING=false` disables streaming. | `P5` + agent refinement (A8, A10) | Reliability without double-charging quotas in the common error cases; an ops kill switch for buffering intermediaries. |
| **D16** | **`cache_layer`** values: `"l2"` (L2 hit), `"l1"` (catalog served from L1, incl. spend-cap L1 hit), `"miss"` (upstream fetch attempted, failed, or spend-cap cache miss), `null` (no catalog route: clarify / off-topic / refused / compare). On an L2 hit `catalog_called=false`, `catalog_cache_hit=true`, `used_template_summary=true`. | `P7` (6.1 subset), `P14` additive-only | One authoritative field for hit-ratio dashboards (alarm < 40 %) without breaking existing telemetry fields. |
| **D17** | **Per-turn log event** `chat_turn_completed`: emitted exactly once per completed turn by both endpoints from the API layer, with `endpoint` (`chat` / `chat_stream`), `cache_layer`, `prompt_version`, `scoring_version`, `catalog_version`, `latency_ms`, plus the bound `request_id`. Feature 6.2 adds its fields to the same event. | `P7`, Cross-Feature Contract | Metric filters need one stable event name; logging stays outside `agent/` (`INV-02`). |
| **D18** | **Kill switches**: `AppSettings.response_cache_enabled` (default `True`) disables L2 reads and writes. `NEXT_PUBLIC_CHAT_STREAMING` (default on) disables browser streaming. | Agent default (A10) | Instant rollback of either mechanism without code changes. |

---

## 4. Relevant Existing Architecture

> [!WARNING]
> **Sensitive Areas** (`spec/sdd-profile.md` + phase overview): this feature edits **(1) the session/proxy security boundary**: `frontend/src/lib/proxy.ts`, the `HttpOnly` signed-session cookie map and `X-Session-Token` injection/stripping. It also edits **(2) prompt guardrails**: `backend/src/commerce_ai/agent/prompts.py` and the Call #1 prompt builder in `agent/intent.py` (ordering and `PROMPT_VERSION`). The cookie logic must stay behaviorally identical for `/api/v1/chat` and be applied identically to `/api/v1/chat/stream`. The Never-Say and grounding instructions must keep their content. Flag both at STOP 1, STOP 2, and `launch-review`.

- **Workflow** (`agent/graph.py`): a bounded LangGraph `guard → load_session → parse → route → {respond_guard_or_clarify | fetch_catalog → rank_offers | compare_saved} → explain → save_session`. It is run via `ainvoke` inside `run_turn(...)`, which binds the 3.0 s `DeadlineBudget` `ContextVar` and then builds `TurnTelemetry`, the `CostBreakdown`, and the `TurnTraceRecord`. 6.1 adds an L2 lookup step on the search path and an L2 write step after `explain`, and swaps `ainvoke` for an `astream` consumer in the same core.
- **L1 cache** (`adapters/catalog/cached_provider.py`): key `intent.catalog_cache_key()` (`{country}:{store}:{language}:{slug}`), in-process single-flight, `ttl_seconds` from `settings.cache_ttl_seconds` via `adapters/catalog/factory.py`. It also serves `get_cached_offers` for spend-cap mode. Feature 6.3 will add a `DistributedLock` here; 6.1 keeps changes limited to key namespacing, TTL, `fetched_at`, and the freshness guard.
- **Ports** (`domain/ports.py`): `CacheStore` (`get`/`set`/`delete`) is reused for L2. No new port is needed.
- **API** (`api/routes.py`): `/api/v1/chat` verifies/mints the signed token, checks IP and session quotas, checks the spend cap, runs the workflow, records spend, and sets `X-Session-Token` / `X-Degraded-Mode`. 6.1 extracts that gate into a shared helper used by both endpoints. `api/middleware.py` `DEFAULT_RATE_LIMITED_PATHS` must include `/api/v1/chat/stream`.
- **Wiring** (`main.py`): `app.state.cache_store` is the owned `InMemoryTTLCache`/`RedisCacheStore`. The workflow will receive it as `response_cache` when owned and `response_cache_enabled`. Injected-workflow tests stay unaffected (no L2 unless explicitly passed).
- **Observability**: no per-turn `structlog` event exists today (only `http_request_completed` in `RequestIDMiddleware`). Langfuse metadata lives in `adapters/observability/langfuse.py`.
- **Frontend**: `proxy.ts` allows only 1-segment routes and buffers bodies (`await upstreamResponse.text()`). `api.ts` `requestJson` handles REST errors and `X-Degraded-Mode`. `storage.ts` rebuilds offers field by field, so it would drop `fetched_at` unless updated. `format.ts` uses Latin digits (`en-US`).
- **Invariants preserved** (`spec/tech.md` §2): `INV-01` (no secrets in keys, logs, or SSE payloads), `INV-02` (L2 via the `CacheStore` port; `agent/` and `domain/` import no vendor or adapter modules), `INV-03` (deterministic ranking; L2 stores deterministic output only), `INV-04` (≤ 2 LLM calls; streaming and caching add none), `INV-05` (cached and streamed offers are the verified originals; `fetched_at` is the real fetch time), `INV-07` (100 % offline tests), `INV-08` (cache/stream failures degrade gracefully), `INV-09` (no PII in keys or logs).

---

## 5. Proposed Approach

```mermaid
flowchart TD
    B["Browser: streamChatTurn()"] -->|"POST /api/v1/chat/stream"| P["Next.js proxy (cookie map unchanged, SSE piped)"]
    B -.->|"fallback before first event"| PR["POST /api/v1/chat"]
    P --> G["Shared gate: signed session, IP+session quota (once), spend cap"]
    PR --> G
    G -->|"stream"| T["Background task: workflow.run_turn(event_sink=queue)"]
    G -->|"REST"| W["workflow.run_turn()"]
    T --> Core["Turn core: graph.astream(updates) + merged state"]
    W --> Core
    Core --> Parse["guard -> load_session -> parse -> route"]
    Parse -->|"search + resolved intent"| L2{"L2 lookup (versioned key, freshness guard)"}
    L2 -->|"hit"| Save["save_session"]
    L2 -->|"miss"| L1["fetch_catalog (L1: catalog_version key, effective TTL, fetched_at)"]
    L1 --> Rank["rank_offers (INV-03)"] --> Exp["explain (template default)"]
    Exp --> L2W["L2 write if cacheable"] --> Save
    Core -->|"node updates -> pure mapper"| Ev["intent -> offers -> summary"]
    Save --> Done["telemetry (cache_layer) + trace (versions) -> done"]
    Done --> Log["chat_turn_completed log (API layer)"]
```

### Contracts & boundaries (goal-level; names are indicative, not line-level)
1. **Settings** (`config/settings.py`): `sale_mode: bool = False`, `sale_mode_cache_ttl_seconds: int = 600 (> 0)`, `catalog_version: str = "1"` (validated charset), `response_cache_enabled: bool = True`, and a read-only `effective_cache_ttl_seconds`. All four are in `safe_summary()`, get the same inline-comment env hygiene as existing scalars, and are documented in `backend/.env.example` (`SALE_MODE`, `SALE_MODE_CACHE_TTL_SECONDS`, `CATALOG_VERSION`, `RESPONSE_CACHE_ENABLED`).
2. **Domain models** (`domain/models.py`, all additive with defaults):
   - `ProductOffer.fetched_at: datetime | None = None` — timezone-aware, normalized to UTC; naive datetimes rejected.
   - `LLMResponse.cached_input_tokens` and `LLMCallUsage.cached_input_tokens: int = 0`.
   - `TurnTelemetry.cache_layer: Literal["l2","l1","miss"] | None = None`.
   - `TurnTraceRecord` gains `cache_layer`, `prompt_version`, `scoring_version`, `catalog_version`.
   - A pure `TurnStreamEvent` (type ∈ `intent|offers|summary` + payload) used by the event sink.
   - Legacy JSON (cache, sessions) without the new fields must still parse.
3. **L2 module** (`agent/response_cache.py`, new, pure — imports only `domain`, `config`, and `agent`): key builder, cacheability predicate, `cache_layer` resolver, a payload model (offers, ranking result, reply, status, source mode, `degraded_fewer_than_k`, written-at), and freshness check. On read the payload is re-validated through domain models (trusted-cache context as in L1). Invalid, stale, or corrupt → miss. `CacheStoreError` on get/set → logged and ignored (fail-open).
4. **Workflow** (`agent/graph.py`): constructor gains `response_cache: CacheStore | None = None` and an injectable UTC clock. The graph gains an L2 lookup node on the `route → fetch_catalog` edge and an L2 write step after `explain`. The single turn core consumes `astream(stream_mode="updates")`. `run_turn(..., event_sink=None)` keeps its existing signature otherwise. Sink exceptions are swallowed and logged. LLM call counts are unchanged.
5. **API** (`api/routes.py`, `api/schemas.py`, new `api/sse.py`, new `api/turn_logging.py`): a shared gate helper; `POST /api/v1/chat/stream` (OpenAPI documents `text/event-stream` + the same error responses as `/chat`); typed event payload schemas: `StreamIntentEvent` (`action`, `status`, `intent`, `language`, `tier_used`), `StreamOffersEvent` (`top_offers`, `ranking_result`, `catalog_called`, `catalog_cache_hit`, `catalog_source_mode`, `cache_layer`), `StreamSummaryEvent` (`reply`, `action`, `status`, `used_template_summary`, `degraded_reason`), `done` = `ChatResponse`, `error` = `ErrorResponse`. SSE framing is `event: <name>` + one-line UTF-8 JSON `data:` + blank line, with `ensure_ascii=False`. `chat_turn_completed` is emitted by both endpoints.
6. **Adapters**: Gemini/OpenAI-compatible cached-token parsing; router preserves the field on fallback; Langfuse generation usage + trace metadata; `domain/pricing.py` cached rates. Seed/Serper stamp `fetched_at`; `CachedCatalogProvider` gets `catalog_version`-namespaced keys (a public helper for the L1 key so tests and Feature 6.3 reuse it), the effective TTL from the factory, preserve/stamp `fetched_at`, and the read-time freshness guard.
7. **Frontend**: `contracts.ts` (`fetched_at?: string | null`, `cache_layer?`, stream event types); new `lib/sse.ts` (incremental parser: chunk boundaries, CRLF, comments, multi-event chunks); `api.ts` `streamChatTurn(payload, handlers, signal)` → `Promise<ChatResponse>` with D15 fallback, attaching `degradedMode` like `requestJson`; `proxy.ts` (D14); `format.ts` `formatLastUpdated(fetchedAtIso, now, language)` using `Intl.RelativeTimeFormat` with Latin digits; `i18n.ts` labels; `OfferCard.tsx` renders the line (hidden when absent/invalid, `dir="auto"`); `storage.ts` preserves the validated `fetched_at` and `cache_layer`; `ShoppingWorkspace.tsx` uses streaming with provisional cards on `offers` and finalization on `done`, under the existing epoch/abort guards; `frontend/.env.example` documents `NEXT_PUBLIC_CHAT_STREAMING`.

---

## 6. Expected Files / Areas Affected

| Path | Change | Purpose |
| :--- | :--- | :--- |
| `backend/src/commerce_ai/config/settings.py` | Modify | `sale_mode`, `sale_mode_cache_ttl_seconds`, `catalog_version`, `response_cache_enabled`, `effective_cache_ttl_seconds`, `safe_summary()` |
| `backend/src/commerce_ai/config/scoring.py` | Modify | `SCORING_VERSION` constant |
| `backend/src/commerce_ai/config/__init__.py` | Modify | Export `SCORING_VERSION` |
| `backend/.env.example` | Modify | Document `SALE_MODE`, `SALE_MODE_CACHE_TTL_SECONDS`, `CATALOG_VERSION`, `RESPONSE_CACHE_ENABLED` (no secrets) |
| `backend/src/commerce_ai/domain/models.py` | Modify | `ProductOffer.fetched_at`, `cached_input_tokens` on `LLMResponse`/`LLMCallUsage`, `TurnTelemetry.cache_layer`, `TurnTraceRecord` version fields, `TurnStreamEvent` |
| `backend/src/commerce_ai/domain/__init__.py` | Modify | Export new domain types if the package re-exports models |
| `backend/src/commerce_ai/domain/pricing.py` | Modify | Optional cached-input rate on `ModelRate`; discounted cost; conservative default |
| `backend/src/commerce_ai/adapters/observability/pricing.py` | Modify | Re-export `calculate_llm_call_cost` alias and updated pricing helpers |
| `backend/src/commerce_ai/adapters/observability/__init__.py` | Modify | Export `calculate_llm_call_cost` |
| `backend/src/commerce_ai/agent/prompts.py` | Modify | `PROMPT_VERSION`; static-prefix ordering preserved/enforced *(Sensitive Area)* |
| `backend/src/commerce_ai/agent/intent.py` | Modify | Call #1 user payload: stable fields first, `message` last (system prompt text unchanged) *(Sensitive Area)* |
| `backend/src/commerce_ai/agent/response_cache.py` | Create | Pure L2 key builder, cacheability policy, payload model, freshness check, `cache_layer` resolver |
| `backend/src/commerce_ai/agent/graph.py` | Modify | `response_cache` + UTC clock injection, L2 lookup/write steps, `cache_layer`, trace versions, `astream`-based core, `event_sink` |
| `backend/src/commerce_ai/adapters/catalog/cached_provider.py` | Modify | `catalog_version`-namespaced L1 key helper, effective TTL, `fetched_at` stamp/preserve, read-time freshness guard |
| `backend/src/commerce_ai/adapters/catalog/factory.py` | Modify | Pass effective TTL and `catalog_version` to `CachedCatalogProvider` |
| `backend/src/commerce_ai/adapters/catalog/seed_provider.py` | Modify | Stamp `fetched_at` (injectable clock) |
| `backend/src/commerce_ai/adapters/catalog/serper_provider.py` | Modify | Stamp `fetched_at` at response receipt (injectable clock) |
| `backend/src/commerce_ai/adapters/llm/gemini.py` | Modify | Parse `usageMetadata.cachedContentTokenCount` |
| `backend/src/commerce_ai/adapters/llm/openai_compat.py` | Modify | Parse `usage.prompt_tokens_details.cached_tokens` |
| `backend/src/commerce_ai/adapters/llm/router.py` | Modify | Preserve `cached_input_tokens` on fallback responses (verify; change only if dropped) |
| `backend/src/commerce_ai/adapters/observability/langfuse.py` | Modify | Cached tokens in generation usage; `cache_layer` + versions in trace metadata |
| `backend/src/commerce_ai/api/schemas.py` | Modify | Stream event payload schemas |
| `backend/src/commerce_ai/api/sse.py` | Create | SSE framing + queue-backed stream runner (disconnect-safe, sanitized `error`) |
| `backend/src/commerce_ai/api/turn_logging.py` | Create | `chat_turn_completed` structlog helper shared by both endpoints (extended by 6.2) |
| `backend/src/commerce_ai/api/routes.py` | Modify | Shared gate helper, `POST /api/v1/chat/stream`, per-turn log on `/chat` |
| `backend/src/commerce_ai/api/middleware.py` | Modify | Add `/api/v1/chat/stream` to `DEFAULT_RATE_LIMITED_PATHS` |
| `backend/src/commerce_ai/main.py` | Modify | Wire `response_cache` (owned cache store + `response_cache_enabled`) into the workflow in `create_app` and `_lifespan` |
| `backend/tests/unit/test_version_fingerprints.py` | Create | `PROMPT_VERSION` / `SCORING_VERSION` fingerprint registry tests |
| `backend/tests/unit/test_response_cache.py` | Create | L2 key, cacheability, `cache_layer`, payload/freshness unit tests |
| `backend/tests/unit/test_config_and_models.py` | Modify | New settings, `fetched_at` model rules, legacy JSON, AST boundary for `agent/response_cache.py` |
| `backend/tests/unit/test_catalog_seed.py` | Modify | Seed `fetched_at` stamping |
| `backend/tests/unit/test_catalog_serper.py` | Modify | Serper `fetched_at` stamping |
| `backend/tests/unit/test_llm_clients.py` | Modify | Cached-token parsing, clamp, router preservation |
| `backend/tests/unit/test_observability.py` | Modify | Cached-token pricing; Langfuse metadata/usage fields |
| `backend/tests/unit/test_guardrails_and_intent.py` | Modify | Call #1 ordering (`message` last; system prompt unchanged) |
| `backend/tests/unit/test_ranking.py` | Modify | Assert `rank_top_offers` ignores `fetched_at` while preserving offer timestamp (`T1.10`) |
| `backend/tests/unit/test_agent_graph.py` | Modify | Event order per path; `run_turn` ≡ sink-mode result; sink failure isolation |
| `backend/tests/unit/test_api_middleware_and_schemas.py` | Modify | SSE framing, event schemas, stream path rate-limited |
| `backend/tests/integration/test_cached_catalog.py` | Modify | Namespaced L1 key (`build_l1_catalog_cache_key`), effective TTL, `fetched_at` preserved, freshness guard |
| `backend/tests/integration/test_phase1_e2e.py` | Modify | Align L1 Redis TTL check with `build_l1_catalog_cache_key` |
| `backend/tests/integration/test_phase2_e2e.py` | Modify | Align L1 Redis TTL check with `build_l1_catalog_cache_key` |
| `backend/tests/integration/test_observability_pipeline.py` | Modify | Align exact-shape assertions with additive `cached_input_tokens` and `cache_layer` |
| `backend/tests/integration/test_response_cache_workflow.py` | Create | L2 miss→hit across sessions, invalidation, non-cacheable turns, fail-open, corrupt entries |
| `backend/tests/integration/test_chat_stream_endpoint.py` | Create | SSE endpoint, gate parity, quota/spend once, disconnect, error event, per-turn log |
| `backend/tests/integration/test_fastapi_endpoints.py` | Modify | L2 hit + `/chat` structured `chat_turn_completed` log verification |
| `frontend/src/lib/contracts.ts` | Modify | `fetched_at`, `cache_layer`, stream event types |
| `frontend/src/lib/sse.ts` | Create | Incremental SSE parser |
| `frontend/src/lib/api.ts` | Modify | `streamChatTurn` with fallback rules + kill switch |
| `frontend/src/lib/proxy.ts` | Modify | `chat/stream` allowlist, unbuffered SSE pipe, unchanged cookie logic *(Sensitive Area)* |
| `frontend/src/lib/format.ts` | Modify | `formatLastUpdated` |
| `frontend/src/lib/i18n.ts` | Modify | AR/EN "last updated" + streaming progress strings |
| `frontend/src/lib/storage.ts` | Modify | Preserve validated `fetched_at` and `cache_layer` on restore |
| `frontend/src/components/workspace/OfferCard.tsx` | Modify | Render "last updated" line |
| `frontend/src/components/workspace/ChatThread.tsx` | Modify | Progressive `streamingStatusMessage` and `streamingReply` rendering in `aria-live` region |
| `frontend/src/components/workspace/ShoppingWorkspace.tsx` | Modify | Streaming submit path, progressive rendering, finalize on `done` |
| `frontend/.env.example` | Modify | Document `NEXT_PUBLIC_CHAT_STREAMING` |
| `frontend/tests/unit/sse-parser.test.ts` | Create | Parser unit tests |
| `frontend/tests/unit/api.test.ts` | Modify | Stream client, fallback / no-fallback matrix, kill switch |
| `frontend/tests/unit/storage-and-format.test.ts` | Modify | `formatLastUpdated`, storage preservation |
| `frontend/tests/unit/offer-card-and-banners.test.tsx` | Modify | "Last updated" AR/EN render and hidden case |
| `frontend/tests/integration/proxy-routes.test.ts` | Modify | SSE pass-through, cookie behavior, allowlist/405/404 |
| `frontend/tests/integration/shopping-workspace.test.tsx` | Modify | Progressive rendering and fallback in the workspace |
| `frontend/tests/integration/phase3-e2e.test.tsx` | Modify | Pin `NEXT_PUBLIC_CHAT_STREAMING=false` to exercise REST kill-switch across Phase 3 E2E |

**Explicitly unchanged**: `frontend/src/app/api/v1/[...path]/route.ts` (the catch-all already forwards `chat/stream`; `dynamic = "force-dynamic"`), `backend/src/commerce_ai/api/session_tokens.py`, `backend/migrations/**`, `infra/**`, `.github/workflows/**`.

---

## 7. Execution Groups

- **Group 1 — Versions, settings & freshness primitives**: `SCORING_VERSION`, `PROMPT_VERSION` (constant only), fingerprint tests; new `AppSettings` fields + `.env.example`; `ProductOffer.fetched_at`; Seed/Serper stamping; `CachedCatalogProvider` namespaced key + effective TTL + stamp/preserve + freshness guard; factory wiring. *Testable via* `test_version_fingerprints.py`, `test_config_and_models.py`, `test_catalog_seed.py`, `test_catalog_serper.py`, `test_cached_catalog.py`.
- **Group 2 — L3 prompt ordering & cached-token accounting** *(Sensitive: prompts)*: Call #1 payload ordering; `cached_input_tokens` on `LLMResponse`/`LLMCallUsage`; Gemini/OpenAI-compatible parsing; router preservation; pricing discount; Langfuse usage. Re-register the `PROMPT_VERSION` fingerprint after the ordering change. *Testable via* `test_llm_clients.py`, `test_observability.py`, `test_guardrails_and_intent.py`, `test_version_fingerprints.py`.
- **Group 3 — L2 response cache in the workflow + telemetry/log fields**: `agent/response_cache.py`; graph L2 lookup/write; `TurnTelemetry.cache_layer`; trace versions + Langfuse metadata; `main.py` wiring; `api/turn_logging.py` + `/chat` per-turn log. *Testable via* `test_response_cache.py`, `test_response_cache_workflow.py`, `test_observability.py`, `test_fastapi_endpoints.py`.
- **Group 4 — SSE endpoint on the shared workflow**: `astream`-based core + `event_sink` + `TurnStreamEvent`; shared gate; `api/sse.py`; event schemas; `POST /api/v1/chat/stream`; rate-limited path. *Testable via* `test_agent_graph.py`, `test_api_middleware_and_schemas.py`, `test_chat_stream_endpoint.py`.
- **Group 5 — Proxy streaming, frontend client & "last updated"** *(Sensitive: proxy)*: `proxy.ts`, `sse.ts`, `api.ts`, contracts, format/i18n/storage, `OfferCard`, `ShoppingWorkspace`, `.env.example`, frontend tests; then the full offline gates (backend + frontend suites, lint/format/type/build, evals). *Testable via* the Vitest files listed in §6 + validation Tiers 4–5.

---

## 8. Risks & Trade-offs

| Risk / Trade-off | Impact | Mitigation |
| :--- | :--- | :--- |
| SSE buffered by the Next.js route handler, compression, or App Runner/ALB | Cards no longer appear early (correctness unaffected) | Unbuffered `ReadableStream` pipe; `Cache-Control: no-cache, no-transform`; `X-Accel-Buffering: no`; pre-first-event fallback; `NEXT_PUBLIC_CHAT_STREAMING=false` kill switch; manual T6.1 |
| Static prompt prefixes are below provider minimum cache sizes (e.g. ~1,024 tokens for Gemini 2.5 Flash implicit caching) | L3 savings may be ~0 today | Accepted (A6): ordering + accounting are delivered; no padding; savings become visible in traces if prompts grow |
| L2 benefit is modest while `explain_mode=template` is the default | Lower-than-hoped cost savings | Main win is P95 on hits (skips catalog/rank); hit ratio measured via `cache_layer` (6.2 alarm < 40 %) |
| Tier-1 intent call still runs before an L2 lookup (key needs the resolved intent) | An L2 hit is not always `0` spend when Tier-1 runs | Honest accounting (A1); Tier-0 and rule-parser turns are `0`; an exact-message pre-intent cache is out of scope |
| Fallback after the backend already accepted the stream request but before the first event reached the browser | Rare double quota increment + duplicated session turn | No fallback on 4xx; only pre-first-event transport failures; accepted as rare (A8) |
| Changing the L1 key format at deploy | One-time cold L1 cache (orphaned Redis keys expire by TTL) | Accepted (A13); a deploy outside peak hours, or warming (6.3) |
| `SALE_MODE` switch with entries already written at 1800 s | Up to 30-min-old prices served | Read-time freshness guard (D7) rejects entries older than the effective TTL immediately |
| `astream` merged state diverging from `ainvoke` final state | REST/SSE inconsistency | Equivalence test across paths (T2.6); nodes unchanged |
| Async generator + `ContextVar` deadline budget | Budget lost or token-reset errors | The turn runs in its own task; the generator only drains a queue (D13) |
| Editing the proxy cookie path | Session fixation/leak regression | Reuse the existing cookie functions unchanged; dedicated proxy tests for stream + REST; Sensitive Area review |

---

## 9. Open Questions

None blocking. Assumptions the human should confirm at STOP 1 are listed below.

---

## Open Questions / Assumptions for STOP 1

1. **A1 — "0 spend" on an L2 hit (wording conflict with `P1`)**: the L2 key requires the fully resolved intent, so Tier-1 intent extraction (Call #1) may already have run before the lookup. On an L2 hit, catalog and summary spend are `0`. Call #1 cost (if Tier-1 was used) is still recorded honestly. Tier-0 and rule-parser turns record `0` total. Least-surprising reading of `P1`; PI.1 (offline, no paid LLM) still observes `0` spend.
2. **A2 — L2 key uses the full resolved intent, not only `catalog_cache_key()`**: `catalog_cache_key()` omits `max_budget`, `min_rating`, `exclude_keywords`, and `include_accessories`, which change ranking results. The key also includes a fingerprint of the effective `ScoringConfig` (env-tuned weights) in addition to `SCORING_VERSION`.
3. **A3 — `PROMPT_VERSION` scope**: the fingerprint covers the Call #1 system prompt in `agent/intent.py` (not only `prompts.py`) and the deterministic template output of `agent/templates.py`, because L2 stores template summaries. `SCORING_VERSION` also fingerprints the ranking output for a fixed fixture (catches algorithm changes, not just weights).
4. **A4 — Freshness refinements to `P4`**: effective TTL = `min(sale TTL, normal TTL)` in sale mode. There is also a read-time guard that treats L1/L2 entries older than the effective TTL (by oldest `fetched_at`) as misses.
5. **A5 — Spend-cap mode**: L2 **reads** are allowed in spend-cap mode (zero cost), while L2 **writes** never happen in spend-cap mode. Spend-cap telemetry and `X-Degraded-Mode` are unchanged.
6. **A6 — L3 realized savings**: no prompt padding is added to reach provider minimum prefix sizes. Savings may be ~0 until prompts grow.
7. **A7 — Event shape**: all four events are emitted for every successful turn (`offers` may be `[]`), and the summary is sent whole (no token streaming).
8. **A8 — Fallback boundaries**: no fallback on 401/413/422/429 or after the first event (avoids double quota counting in common cases). A rare double count is accepted if transport breaks after backend acceptance and before the first event.
9. **A9 — Log fields ownership**: 6.1's `chat_turn_completed` also carries `endpoint` and `latency_ms` (`latency_ms` is listed in `P7` but owned by neither feature in the Cross-Feature Contract; it is needed for "P95 hit vs miss").
10. **A10 — Kill switches**: `RESPONSE_CACHE_ENABLED` (backend) and `NEXT_PUBLIC_CHAT_STREAMING` (frontend) are agent defaults not named in the overview.
11. **A11 — `route.ts` unchanged**: the overview lists `frontend/src/app/api/v1/[...path]/route.ts` as touched. The catch-all already forwards `chat/stream` and is `force-dynamic`, so all changes land in `proxy.ts`.
12. **A12 — `SALE_MODE` in infra**: setting `SALE_MODE` in App Runner/ECS templates and the sale-day playbook stays with Feature 6.3. 6.1 only documents it in `backend/.env.example`.
13. **A13 — One-time cold L1 cache** at the deploy that introduces `catalog_version`-namespaced keys.
