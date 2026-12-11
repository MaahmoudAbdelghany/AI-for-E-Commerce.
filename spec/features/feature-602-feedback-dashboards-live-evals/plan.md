# Plan: Feature 6.2 — Thumbs Feedback, CloudWatch Dashboards & Alarms, and Weekly Live Eval Gate

- **Roadmap ID**: Feature 6.2
- **Folder**: `spec/features/feature-602-feedback-dashboards-live-evals/`
- **Phase branch**: `phase/6-performance-streaming-ops`
- **Phase overview (authoritative)**: [`phase-overview.md`](../../phases/phase-6-performance-streaming-ops/phase-overview.md) — shared decisions `P1`–`P14` and the Cross-Feature Contract
- **Size**: Medium (5 execution groups: backend feedback core, feedback endpoint + standardized log events, frontend 👍/👎 + proxy route, CloudWatch template + runbook, live eval workflow + harness)
- **Status**: Committed
- **Depends on**: Feature 6.1 (`request_id` in the SSE `done` event, `POST /api/v1/chat/stream`, `PROMPT_VERSION` / `SCORING_VERSION` / `catalog_version`, per-turn `cache_layer` field)

---

## 1. Objective & Why

Close production-operations gaps **`G9`** and **`G10`** ([`spec/system-design.md`](../../system-design.md) §3.10, §3.11, §7.1; [`spec/roadmap.md`](../../roadmap.md) Phase 6; [`spec/mission.md`](../../mission.md) §4, §6):

1. **Learn from users (`G9`, `D13`, `D25`)**: shoppers rate each assistant answer 👍/👎. The rating is bound to the exact turn (`request_id`) and to the same signed session that produced it, recorded as a Langfuse trace score plus a `structlog` event — no free text, no new table, no migration.
2. **See problems before users report them (`G9`, `D13`)**: a CloudFormation template under `infra/aws/observability/` turns the existing `structlog` JSON logs into CloudWatch metrics (metric filters), a dashboard covering every §3.10 widget, the five alarms with exact thresholds, and rollback-trigger alarms. The runbook documents the rollback trigger, rollout/rollback steps, and the weekly 👎 review loop.
3. **Catch silent model/prompt regressions (`G10`, `D14`, `D24`)**: a scheduled (Monday) + manual GitHub Actions workflow runs at most 20 golden cases against the real primary (Gemini) and fallback (Groq) models and real Serper, under a per-run cost cap, failing below 90 % pass rate and stamping `PROMPT_VERSION` / `SCORING_VERSION` into its report. It skips green with a notice when secrets are absent.

---

## 2. Scope

### In scope
- **Feedback binding (`P6`)**: after every successful (`HTTP 200`) turn, both `POST /api/v1/chat` and `POST /api/v1/chat/stream` (6.1) write `request_id → session hash` into `CacheStore` for **24 h**, via one shared helper. Session hash = SHA-256 digest of the verified session id (never the raw id or token). First writer wins: an existing binding owned by a different session is never overwritten. A binding write failure never fails the chat turn.
- **`POST /api/v1/feedback`**: body `{request_id, rating: "up" | "down", country?, language?}` (strict, `extra="forbid"` → no free text). Requires a valid signed `X-Session-Token` (missing/invalid → `401 invalid_session_token`; the endpoint never mints a session). Unknown, expired, or foreign `request_id` → `404 feedback_target_not_found` with one identical body. Latest rating wins. Does not consume daily quotas, does not touch the spend ledger, is covered by the per-IP RPM limiter.
- **`TelemetryTracer.record_feedback(...)`**: new port method; `LangfuseTracer` sends one `score-create` ingestion event via the existing `httpx` batch path (deterministic score id per `request_id` so the latest rating overwrites); `NoOpTracer` does nothing. Best-effort: tracer failure never changes the HTTP result.
- **Standardized `structlog` events (6.2-owned fields, `P7`)**:
  - Per-turn event (`chat_turn_completed`, emitted by both chat endpoints) gains the 6.2 fields: `session_hash`, `tier`, `llm_fallback_used`, `status`, `degraded`, `degraded_reason`, `scope`, `cost_usd`, `llm_cost_usd`, `catalog_cost_usd`, `llm_calls`, `tokens_in`, `tokens_out`, `llm_provider`, `breaker_open`, `breaker_states`, `country` — alongside the 6.1 fields (`cache_layer`, `prompt_version`, `scoring_version`, `catalog_version`) and `latency_ms`.
  - `spend_recorded` event wherever the spend ledger records spend (`/chat`, `/chat/stream`, `/search`) with `cost_usd` and `source` — the single source for the daily-spend alarm.
  - `feedback_recorded` event with `request_id`, `session_hash`, `rating`.
- **Frontend**: proxy allow-list entry `feedback` (POST → `/api/v1/feedback`) that injects the market's `HttpOnly` cookie token and never writes a new token; `sendFeedback()` API client; 👍/👎 buttons on every assistant answer that has a `requestId` (AR/EN labels, `aria-pressed`, disabled while sending or when no `requestId`, inline localized error with revert); rating persisted with the message in local storage.
- **CloudWatch (`infra/aws/observability/cloudformation-observability.yaml`)**: parameters (backend log group name, metric namespace, daily spend cap, optional alarm e-mail, minimum turns for ratio alarms), metric filters over the standardized events, one dashboard with all §3.10 widgets, the five alarms + two rollback-trigger alarms, an SNS topic for alarm actions. No IAM resources, no secrets, no AWS SDK in application code.
- **`infra/aws/RUNBOOK.md`**: new sections — observability stack deploy (human-run commands), dashboard & alarm reference, rollback trigger, gradual rollout/rollback steps per topology, weekly live eval operation, weekly 👎 review → new golden cases.
- **Weekly live eval (`P8`)**: `.github/workflows/live-evals.yml` + changes to `backend/tests/evals/eval_runner.py` and `test_live_evals.py` (case cap ≤ 20, per-run cost cap, provider passes Gemini then Groq, real Serper, tolerant live-catalog assertions, ≥ 90 % gate, JSON + Markdown report stamped with versions, explicit opt-in so local runs never spend by accident).

### Out of scope (explicit exclusions)
- **Feature 6.1 items**: `PROMPT_VERSION` / `SCORING_VERSION` / `catalog_version` definitions and fingerprint test, `fetched_at`, `SALE_MODE`, L2/L3 caching, the SSE endpoint itself and its event schema, the streaming proxy/client, "last updated" on `OfferCard`, and the `cache_layer` / version log fields (6.2 only consumes them).
- **Feature 6.3 items**: distributed single-flight, autoscaling parameters, sale-day playbook, cache warming, Locust.
- Any DB table or migration (`backend/migrations/**`, `D25`); any change to session signing (`api/session_tokens.py`); `.github/workflows/ci.yml` (unchanged — new tests run inside the existing `pytest -v` step); `frontend/src/app/api/v1/[...path]/route.ts` (the catch-all already delegates to `proxy.ts`); `frontend/src/components/workspace/OfferCard.tsx`.
- Free-text feedback, per-card ratings, feedback analytics UI, automatic rollback automation, real AWS deployment, real workflow dispatch, `cfn-lint` (not installed; adding it is a `sdd-replan` tech-stack change).

---

## 3. Decisions

| # | Decision | Source | Rationale |
| :--- | :--- | :--- | :--- |
| D1 | `POST /api/v1/feedback` `{request_id, rating}` requires a valid signed session, accepts only a `request_id` bound to the same session hash (24 h binding in `CacheStore`, written by both chat endpoints), latest rating wins, no quota consumption, per-IP RPM applies, no free text, `404 feedback_target_not_found` for unknown/foreign ids | `P6` (Human Q6) + `D25` | Abuse-resistant feedback without new persistence or ownership leaks. |
| D2 | Recorded as a Langfuse trace score through a new `TelemetryTracer.record_feedback` (NoOp when Langfuse is off) + `structlog` `feedback_recorded` event | `P6` + `INV-02` | Port keeps `httpx`/Langfuse in `adapters/`; the log line is the durable record for CloudWatch. |
| D3 | Metrics come from CloudWatch Logs metric filters over standardized `structlog` JSON events; dashboard, alarms, and filters live in one CloudFormation template; no AWS SDK in app code | `P7` (Human Q7) | Zero new runtime dependency; reuses Phase 4 JSON logging. |
| D4 | Five alarms with exact thresholds: P95 latency > 3000 ms for 10 min; degraded > 5 % over 15 min; cache hit ratio < 40 % over 1 h; daily spend > 80 % of cap; any circuit breaker open | `system-design.md` §3.10 (`D13`) | Matches the signed-off alert table. |
| D5 | Rollback trigger = within 30 min after a deploy, P95 > 4 s **or** degraded > 10 % → roll back to the previous immutable image; documented in `RUNBOOK.md` and backed by two dedicated 5-minute alarms (`RollbackTriggerLatency`, `RollbackTriggerDegraded`) that the operator watches during the 30-min window | `system-design.md` §3.10 + agent default (alarm backing) | Alarms cannot know deploy time; dedicated short-period alarms make the manual trigger objective. |
| D6 | Weekly live eval: cron Monday + `workflow_dispatch`; secrets referenced by name only; skip green with a notice when absent; ≤ 20 cases; per-run cost cap; primary Gemini pass then fallback Groq pass; real Serper; ≥ 90 % gate; tolerant assertions; report stamps `PROMPT_VERSION` / `SCORING_VERSION` | `P8` (Human Q9) + `D24` + `system-design.md` §3.8 ("fallback LLM must pass the same golden set") | Bounded-cost detection of silent regressions in both models. |
| D7 | Validation is fully offline: template/workflow/runbook structure tests in the `test_infra_manifests.py` style, offline harness tests with fakes, no AWS call, no paid provider call by the agent | `P13` (Human Q12) + `INV-07`, `D23` | Zero spend, deterministic evidence. |
| D8 | Phase 5 contracts preserved: signed sessions, `X-Session-Token`, `X-Degraded-Mode`, quotas, spend cap, Tier-0, 3 s deadline, breakers; `ChatResponse` unchanged; new fields additive only and internal | `P14` | No regressions to security/cost controls. |
| D9 | Binding is **first-writer-wins** (a binding owned by another session hash is never overwritten) | Agent default (see Assumption A4) | `X-Request-ID` is client-controllable today; prevents rebinding someone else's trace. |
| D10 | Spend alarm uses the `spend_recorded` event (emitted wherever the spend ledger is charged, incl. `/search`) and metric math `daily SUM / DailySpendCapUsd > 0.8` | Agent default (see Assumption A10) | The cap (`D17`) covers LLM + Serper across all endpoints; per-turn cost alone would miss direct search. |
| D11 | Ratio alarms (degraded, cache hit, rollback degraded) evaluate only when at least `MinTurnsForRatioAlarms` (default `20`) turns occur in the window; `TreatMissingData: notBreaching` everywhere | Agent default | Avoids false alarms during low closed-beta traffic (≤ 200 testers). |
| D12 | Live evals require an explicit opt-in (`LIVE_EVAL_OPT_IN=1`, set only by the workflow) **and** the provider secrets; otherwise the test skips | Agent default supporting `P13` / `INV-07` | A developer with keys in a local `.env` can never trigger paid calls by running `pytest -m live` accidentally. |

---

## 4. Open Questions / Assumptions for STOP 1

No blocking open questions. The following assumptions resolve gaps between the overview and the real code using the least-surprising option; each must be confirmed or changed at STOP 1:

1. **A1 — Per-turn event does not exist yet (overview ↔ code gap)**: the overview (`P7`) speaks of "the existing `structlog` JSON (standardized per-turn event…)", but today the code only emits `http_request_completed` (middleware); per-turn data goes to `TelemetryTracer.record_chat_turn` (Langfuse/NoOp), not to logs. Assumption: Feature 6.1 introduces the per-turn event (it owns `cache_layer` and version fields) under the name `chat_turn_completed`; Feature 6.2 adds its fields to the same event through one shared emitter. If 6.1 lands without an emitter (or with another name), 6.2 creates `api/turn_log.py` with event `chat_turn_completed` (or adopts 6.1's name) and the metric-filter patterns follow that name.
2. **A2 — Feedback body carries `country` (and optional `language`)**: the overview contract is `{request_id, rating}`. The Next.js proxy selects the session token from the per-market cookie map using the JSON body's `country` (`resolveCountryFromJsonBody`), so without `country` it would always use `EG`. Assumption: `FeedbackRequest` adds optional `country` (default `EG`, same enum as chat) and optional `language` (`ar`/`en`, for localized errors). Both are additive and carry no free text.
3. **A3 — Missing token on feedback → `401 invalid_session_token`**: unlike `/chat`, the feedback endpoint never mints a session (a fresh session can own no `request_id`). Reusing the existing error code keeps the proxy's stale-cookie handling unchanged.
4. **A4 — `X-Request-ID` is client-controllable (security observation)**: `RequestIDMiddleware` accepts any valid client `X-Request-ID`, and the proxy forwards the browser's header. A client could therefore reuse another turn's id. Mitigation inside scope: first-writer-wins binding (D9). Changing request-id issuance is out of scope (would alter Phase 4 tracing behaviour).
5. **A5 — `app.state.cache_store` can be `None`**: when a custom `catalog_provider` is injected (most tests), `create_app` leaves `cache_store=None`. Assumption: the feedback binding uses `app.state.cache_store` when present, otherwise a dedicated bounded `InMemoryTTLCache` owned by the app (exposed via a `get_feedback_store` dependency). Production runs on Redis so bindings are shared across containers; without Redis, multi-container feedback may return `404` (documented in RUNBOOK).
6. **A6 — "Degraded" for alarms = `status == "degraded"`**: spend-cap cache hits return `status="ok"` with a `degraded_reason`; they are counted by `degraded_reason` widgets but not by the degradation alarm.
7. **A7 — Cache hit ratio = (`l1` + `l2`) / (`l1` + `l2` + `miss`)** over turns whose `cache_layer` is one of those values (non-catalog turns such as clarify/off-topic/refused are excluded). Depends on 6.1's `cache_layer` values (`l2`/`l1`/`miss`, `P7`).
8. **A8 — Live eval run shape**: case selection ≤ 20 (`LIVE_EVAL_MAX_CASES`, default `20`, clamped to `1..20`); each selected case runs once per available provider pass (Gemini-only, then Groq-only, built from existing `llm_primary_model` / `llm_fallback_model` settings); per-run cost cap `LIVE_EVAL_MAX_COST_USD` default `0.50` across both passes; reaching the cap stops further cases and **fails** the run with a clear reason; `SERPER_API_KEY` plus at least one LLM key are required, otherwise skip green; a pass whose provider key is missing is reported as skipped (notice), not failed.
9. **A9 — Existing live gate raised from 85 % to 90 %**: `test_live_evals.py` currently asserts `pass_rate >= 0.85` against the **seed** catalog; `P8` requires ≥ 90 % with **real Serper**. The harness gains a catalog-provider override and live-tolerant grounding (every shown offer must come verbatim from that turn's provider results; no exact seed-offer checks).
10. **A10 — Spend metric source**: see D10.
11. **A11 — Latest rating stored in the binding record** (`{session_hash, rating}`) so "latest wins" is observable offline and a repeated identical rating is idempotent.
12. **A12 — Langfuse outage on feedback → still `200`** (the `structlog` event is still written; `INV-08`).
13. **A13 — Feature 6.1 spec is not yet on disk** at the time of writing; names used here (`chat_turn_completed`, `cache_layer`, `PROMPT_VERSION` in `agent/prompts.py`, `SCORING_VERSION` in `config/scoring.py`, `AppSettings.catalog_version`, the `done` event's `request_id`) follow the overview's Cross-Feature Contract and must be reconciled with 6.1's final spec at STOP 1.

---

## 5. Sensitive Areas Flagged

Per [`spec/sdd-profile.md`](../../sdd-profile.md) and the phase overview, this feature touches **Sensitive Areas**:
- ⚠️ **CI/CD pipelines — `.github/workflows/live-evals.yml` (new)**: holds the only path to paid provider calls. Must trigger only on `schedule` + `workflow_dispatch` (never `pull_request`/`push`, so fork PRs can never read secrets), `permissions: contents: read`, SHA-pinned actions (same pins as `ci.yml`), secrets referenced by name only (`GEMINI_API_KEY`, `GROQ_API_KEY`, `SERPER_API_KEY`), hard case/cost caps, `timeout-minutes`, and `concurrency`. `ci.yml` stays unchanged.
- ⚠️ **Cloud IaC — `infra/aws/observability/**` (new) and `infra/aws/RUNBOOK.md`**: no IAM resources, no secrets, no wildcard policies; existing secret/IAM scanners must cover the new template (file named `cloudformation-*.yaml` so `test_t3_3_*` picks it up). No real deploy by the agent (`D23`).
- ⚠️ **Session/proxy security boundary — `frontend/src/lib/proxy.ts`**: the new `feedback` route must keep the `HttpOnly` cookie logic intact: strip any browser `X-Session-Token`, inject the market's token from the cookie map, never expose or newly write a token from the feedback response.
- **Explicitly untouched**: `backend/migrations/**`, `api/session_tokens.py`, prompt guardrails.

---

## 6. Relevant Existing Architecture

- `backend/src/commerce_ai/api/routes.py`: `chat_turn` (signed-session verify/mint, daily quotas, spend cap, `workflow.run_turn`, `spend_ledger.record_spend`), `direct_search` (spend recording), `_error_json_response`.
- `backend/src/commerce_ai/api/middleware.py`: `RequestIDMiddleware` (client `X-Request-ID` accepted if valid; `http_request_completed` log), `DEFAULT_RATE_LIMITED_PATHS = {"/api/v1/chat", "/api/v1/search"}`, CORS config.
- `backend/src/commerce_ai/api/dependencies.py`: `app.state` accessors; `backend/src/commerce_ai/main.py`: `create_app` / `_lifespan` wiring (`cache_store` may be `None`; `circuit_breakers: CircuitBreakerRegistry` with `snapshot()`).
- `backend/src/commerce_ai/domain/ports.py`: `CacheStore` (`get`/`set`/`delete`), `TelemetryTracer` (`record_chat_turn`, `record_direct_search`, `aclose`); `domain/models.py`: `TurnTraceRecord` (`scope`, `tier_used`), `ChatTurnResult` (`extra="forbid"`), `CostBreakdown`, `LLMCallUsage`.
- `backend/src/commerce_ai/adapters/observability/`: `langfuse.py` (`_post_batch` to `/api/public/ingestion`, trace id = `request_id`, scrubbing), `noop.py`, `factory.py`, `logging.py` (`configure_logging`, JSON renderer, secret-key scrubbing).
- `backend/src/commerce_ai/adapters/cache/`: `InMemoryTTLCache`, `RedisCacheStore` (raises `CacheStoreError` on Redis failures).
- `backend/tests/evals/eval_runner.py` (`evaluate_scenarios`, `RecordingTracer`, seed-only grounding) and `test_live_evals.py` (`@pytest.mark.live`, 8-case subset, `>= 0.85`); `backend/pyproject.toml` `addopts = ["-m", "not live"]`.
- `backend/tests/unit/test_infra_manifests.py`: CFN-safe YAML loader, SHA-pin regex, IAM/secret scanners (`rglob("cloudformation-*.yaml")`), runbook keyword test.
- `infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml` (log group `/ecs/${ProjectName}-${Environment}-backend`), App Runner templates, `infra/aws/RUNBOOK.md` §6 Rollback, §7 Cost Monitoring.
- Frontend: `frontend/src/lib/proxy.ts` (`ALLOWED_V1_ROUTES`, `forwardToBackend(..., { manageSessionCookie })`, `resolveCountryFromJsonBody`), `lib/api.ts` (`requestJson`, `ApiClientError`), `lib/contracts.ts` (`ChatMessageItem.requestId`), `lib/storage.ts` (message sanitizer), `lib/i18n.ts`, `components/workspace/ChatThread.tsx`, `ShoppingWorkspace.tsx`.

---

## 7. Proposed Approach

```mermaid
flowchart TD
    UI["ChatThread: 👍/👎 per assistant answer"] -->|"sendFeedback(request_id, rating, country)"| Proxy["proxy.ts 'feedback' route (inject cookie token, never write token)"]
    Proxy --> RL["Per-IP RPM limiter (path added)"]
    RL --> FB["POST /api/v1/feedback"]
    FB -->|"verify X-Session-Token (401 if missing/invalid)"| Hash["session hash = SHA-256(session id)"]
    Hash --> Lookup{"CacheStore binding for request_id owned by same hash?"}
    Lookup -->|"no / expired / foreign"| E404["404 feedback_target_not_found"]
    Lookup -->|"yes"| Save["store latest rating in binding"]
    Save --> Tracer["TelemetryTracer.record_feedback (Langfuse score-create / NoOp, best-effort)"]
    Save --> Log1["structlog feedback_recorded"]
    Chat["/api/v1/chat and 6.1 /api/v1/chat/stream"] -->|"HTTP 200 turn"| Bind["bind request_id -> session hash (24 h, first writer wins)"]
    Chat --> Log2["structlog chat_turn_completed (6.1 + 6.2 fields)"]
    Chat --> Log3["structlog spend_recorded (also /search)"]
    Log1 --> CW["CloudWatch metric filters -> dashboard + 5 alarms + 2 rollback-trigger alarms -> SNS"]
    Log2 --> CW
    Log3 --> CW
    GH["live-evals.yml (Mon cron + dispatch)"] -->|"opt-in + secrets"| Harness["eval_runner live mode: <=20 cases, cost cap, Gemini pass, Groq pass, real Serper"]
    Harness --> Report["report JSON/Markdown stamped with PROMPT_VERSION / SCORING_VERSION, gate >= 90 %"]
```

### New `AppSettings` fields (additive, no clash with 6.1/6.3)

| Field | Type & default | Purpose |
| :--- | :--- | :--- |
| `feedback_binding_ttl_seconds` | `int = Field(default=86400, gt=0)` | TTL of the `request_id → session hash` binding (24 h, `P6`) |
| `feedback_key_prefix` | `str = "commerce_ai:feedback"` | Namespace for binding keys in `CacheStore` |

### Feedback API contract

| Case | Response |
| :--- | :--- |
| Valid token, `request_id` bound to same session, `rating` up/down | `200` `{request_id, rating, status: "recorded"}`; no `X-Session-Token` in the response |
| Missing / malformed / tampered token | `401 invalid_session_token` (no binding lookup, no tracer call) |
| Body invalid (`rating` not up/down, extra fields, `request_id` not matching `^[A-Za-z0-9._:-]{1,128}$`) | `422` |
| Unknown, expired, or foreign `request_id` | `404 feedback_target_not_found` — one identical message, no hint of existence |
| Binding store unavailable on read | `503 feedback_unavailable` (`retriable=true`) |
| Per-IP RPM exceeded | `429 rate_limit_exceeded` (existing middleware) |

### Standardized log event contract (consumed by the CloudWatch template)

| Event | Emitted by | Fields (JSON types) |
| :--- | :--- | :--- |
| `chat_turn_completed` | `/chat`, `/chat/stream` after a `200` turn | `request_id`, `session_hash` (str), `tier` (`tier0`/`tier1`/`rule_fallback`), `llm_fallback_used` (bool), `status`, `degraded` (bool), `degraded_reason` (str/null), `scope` (str/null), `cost_usd`, `llm_cost_usd`, `catalog_cost_usd` (numbers), `llm_calls`, `tokens_in`, `tokens_out` (ints), `llm_provider` (str/`none`), `breaker_open` (bool), `breaker_states` (object), `country`, `latency_ms` (number), + 6.1: `cache_layer`, `prompt_version`, `scoring_version`, `catalog_version` |
| `spend_recorded` | every `spend_ledger.record_spend` call site | `request_id`, `cost_usd` (number), `source` (`chat`/`chat_stream`/`search`) |
| `feedback_recorded` | `/feedback` on `200` | `request_id`, `session_hash`, `rating` (`up`/`down`) |

Never logged in these events: message text, raw session id, session token, secrets.

### CloudWatch template contents (`infra/aws/observability/cloudformation-observability.yaml`)

| Alarm | Metric / expression | Threshold & window |
| :--- | :--- | :--- |
| `LatencyP95High` | `TurnLatencyMs` p95 | `> 3000` ms, Period 300 s × 2 evaluation periods (10 min) |
| `DegradedRateHigh` | `DegradedTurns / ChatTurns` (guarded by min turns) | `> 0.05`, Period 900 s × 1 (15 min) |
| `CacheHitRatioLow` | `(CacheHitL1 + CacheHitL2) / (CacheHitL1 + CacheHitL2 + CacheMiss)` (guarded) | `< 0.40`, Period 3600 s × 1 (1 h) |
| `DailySpendHigh` | `SUM(SpendUsd) / DailySpendCapUsd` | `> 0.8`, Period 86400 s × 1 (UTC day) |
| `CircuitBreakerOpen` | `BreakerOpenTurns` sum | `>= 1`, Period 60 s × 1 |
| `RollbackTriggerLatency` | `TurnLatencyMs` p95 | `> 4000` ms, Period 300 s × 1 |
| `RollbackTriggerDegraded` | `DegradedTurns / ChatTurns` (guarded) | `> 0.10`, Period 300 s × 1 |

Dashboard widgets (§3.10): requests/s; P50/P95 latency split by cache layer (hit vs miss); Tier-0 share; L1/L2 hit ratio; degraded-response rate; out-of-scope rate; tokens & spend per provider per day (Logs Insights widget); provider error / degraded reasons & breaker states; thumbs-up/down ratio; alarm status.

---

## 8. Expected Files / Areas Affected

| Path | Change | Purpose |
| :--- | :--- | :--- |
| `backend/src/commerce_ai/config/settings.py` | Modify | `feedback_binding_ttl_seconds`, `feedback_key_prefix` (+ `safe_summary()`) |
| `backend/.env.example` | Modify | Document `FEEDBACK_BINDING_TTL_SECONDS`, `FEEDBACK_KEY_PREFIX` |
| `backend/src/commerce_ai/domain/models.py` | Modify | `FeedbackRating`, `FeedbackRecord`; additive internal `ChatTurnResult` fields (`tier_used`, `scope`, token/provider summary) — not exposed in `ChatResponse` |
| `backend/src/commerce_ai/domain/__init__.py` | Modify | Re-export new models |
| `backend/src/commerce_ai/domain/ports.py` | Modify | `TelemetryTracer.record_feedback(record: FeedbackRecord)` |
| `backend/src/commerce_ai/agent/graph.py` | Modify | Pass `tier_used` / `scope` / token summary already in state into `ChatTurnResult` (no behaviour change) |
| `backend/src/commerce_ai/adapters/observability/noop.py` | Modify | No-op `record_feedback` |
| `backend/src/commerce_ai/adapters/observability/langfuse.py` | Modify | `record_feedback` → one `score-create` event (deterministic id, `traceId=request_id`, name `user_feedback`, value 1/0) via `_post_batch` |
| `backend/src/commerce_ai/api/feedback.py` | Create | Session-hash helper, binding write (first-writer-wins, 24 h) / read / rating update over `CacheStore` |
| `backend/src/commerce_ai/api/turn_logging.py` | Modify (extended from Feature 6.1) | `chat_turn_completed`, `spend_recorded`, `feedback_recorded` emitters with JSON-safe types |
| `backend/src/commerce_ai/api/schemas.py` | Modify | `FeedbackRequest`, `FeedbackResponse` |
| `backend/src/commerce_ai/api/dependencies.py` | Modify | `get_feedback_store` (cache store or dedicated in-memory fallback) |
| `backend/src/commerce_ai/api/routes.py` | Modify | `POST /api/v1/feedback`; binding write + turn event in `/chat`; `spend_recorded` in `/chat` and `/search` |
| `backend/src/commerce_ai/api/sse.py` (+ `api/routes.py`) | Modify | Binding write + `chat_turn_completed` + `spend_recorded` before SSE `done` via shared `_finalize_chat_turn` |
| `backend/src/commerce_ai/api/middleware.py` | Modify | Add `/api/v1/feedback` to per-IP RPM protected paths |
| `backend/src/commerce_ai/main.py` | Modify | Wire the dedicated in-memory feedback store fallback on `app.state` |
| `backend/tests/unit/test_feedback_and_turn_log.py` | Create | Settings, hash, binding helper, schemas, log-event field/type tests |
| `backend/tests/unit/test_observability.py` | Modify | `LangfuseTracer.record_feedback` / `NoOpTracer.record_feedback` tests (`httpx.MockTransport`) |
| `backend/tests/integration/test_feedback_endpoint.py` | Create | End-to-end feedback flows over `/chat` and `/chat/stream`, 401/404/422/429/503, quota/spend independence, log events |
| `backend/tests/unit/test_observability_manifests.py` | Create | CloudFormation template, dashboard, alarms, runbook, and `live-evals.yml` structure tests |
| `backend/tests/unit/test_infra_manifests.py` | Modify | Secret/permission scanner also covers `.github/workflows/live-evals.yml` |
| `backend/tests/unit/test_live_eval_harness.py` | Create | Offline tests for case cap, cost cap, provider passes, tolerant grounding, skip logic, report stamping |
| `backend/tests/evals/eval_runner.py` | Modify | Catalog override, live-tolerant grounding, case/cost caps, provider passes, report writer; `RecordingTracer.record_feedback` |
| `backend/tests/evals/test_live_evals.py` | Modify | Opt-in + secrets skip, ≤ 20 cases, Gemini then Groq passes, real Serper, ≥ 90 % gate, report |
| `backend/tests/integration/test_phase5_e2e.py`, `backend/tests/unit/test_agent_graph.py` | Modify (only if needed) | Add `record_feedback` to local fake tracers if protocol conformance requires it |
| `infra/aws/observability/cloudformation-observability.yaml` | Create | Metric filters, dashboard, 5 + 2 alarms, SNS topic, parameters |
| `infra/aws/RUNBOOK.md` | Modify | Observability deploy, dashboard/alarms, rollback trigger, rollout/rollback, weekly live eval, weekly 👎 review |
| `.github/workflows/live-evals.yml` | Create | Weekly + manual live eval gate |
| `frontend/src/lib/proxy.ts` | Modify | `feedback` allow-list route with cookie-token injection (read-only cookie use) |
| `frontend/src/lib/contracts.ts` | Modify | `FeedbackRating`, `FeedbackRequest`, `FeedbackResponse`; `ChatMessageItem.feedback?` |
| `frontend/src/lib/api.ts` | Modify | `sendFeedback()` |
| `frontend/src/lib/storage.ts` | Modify | Persist/sanitize `feedback` on messages |
| `frontend/src/lib/i18n.ts` | Modify | AR/EN labels, group label, error text |
| `frontend/src/components/workspace/FeedbackButtons.tsx` | Create | Accessible 👍/👎 pair |
| `frontend/src/components/workspace/ChatThread.tsx` | Modify | Render `FeedbackButtons` on assistant messages |
| `frontend/src/context/ShopSessionContext.tsx` | Modify | `setMessageFeedback()` market-scoped message rating persistence |
| `frontend/src/components/workspace/ShoppingWorkspace.tsx` | Modify | Submit handler, pending/error state, persistence |
| `frontend/tests/unit/feedback-buttons.test.tsx` | Create | Component tests |
| `frontend/tests/unit/api.test.ts`, `frontend/tests/unit/storage-and-format.test.ts` | Modify | `sendFeedback` + storage tests |
| `frontend/tests/integration/proxy-routes.test.ts`, `frontend/tests/integration/shopping-workspace.test.tsx` | Modify | Proxy feedback route + workspace flow tests |

Not modified: `.github/workflows/ci.yml`, `frontend/src/app/api/v1/[...path]/route.ts`, `frontend/src/components/workspace/OfferCard.tsx`, `backend/src/commerce_ai/api/session_tokens.py`, `backend/migrations/**`, `backend/pyproject.toml` / `uv.lock`, `frontend/package.json` / lockfile.

---

## 9. Execution Groups

- **Group 1 — Backend feedback core**: settings fields, `FeedbackRecord` + port method, `NoOpTracer` / `LangfuseTracer.record_feedback`, `api/feedback.py` (hash + binding helpers), `RecordingTracer.record_feedback`. Done when `test_feedback_and_turn_log.py` (settings/hash/binding parts) and the new `test_observability.py` cases pass, plus `ruff` + `mypy src`.
- **Group 2 — Feedback endpoint & standardized log events**: schemas, `get_feedback_store` + `main.py` fallback, `/api/v1/feedback`, binding writes + `chat_turn_completed` in `/chat` and `/chat/stream`, `spend_recorded` at every spend call site, RPM path, internal `ChatTurnResult` fields. Done when `test_feedback_endpoint.py` and the log-event unit tests pass and the full backend suite + golden evals stay green.
- **Group 3 — Frontend 👍/👎 & proxy route**: `proxy.ts` `feedback` route, contracts, `sendFeedback`, `FeedbackButtons`, `ChatThread`/`ShoppingWorkspace` wiring, storage, i18n. Done when Vitest unit/integration tests, lint, typecheck, and build pass.
- **Group 4 — CloudWatch template & runbook**: `cloudformation-observability.yaml`, `RUNBOOK.md` sections, `test_observability_manifests.py` (template/dashboard/alarm/runbook parts). Done when manifest tests (new + existing `test_infra_manifests.py`) pass.
- **Group 5 — Weekly live eval gate**: `eval_runner.py` live mode, `test_live_evals.py`, `.github/workflows/live-evals.yml`, `test_live_eval_harness.py`, workflow manifest tests, scanner coverage. Done when harness/manifest tests pass offline and `pytest tests/evals/test_live_evals.py -m live` **skips** without opt-in (zero network).

---

## 10. Constraints

- `INV-01`: no secrets in code, templates, workflow, specs, logs, or reports; workflow references `secrets.<NAME>` only.
- `INV-02`: `httpx`/Langfuse/Redis stay in `adapters/`; `domain/` and `agent/` only gain models/port methods; no AWS SDK anywhere in application code.
- `INV-03`: ranking untouched.
- `INV-04`: feedback and logging add **0** LLM calls; live evals keep `<= 2` LLM calls per turn.
- `INV-05`: live-eval grounding still forbids any offer not returned verbatim by the provider.
- `INV-07`: `pytest` stays 100 % offline; live evals behind `@pytest.mark.live` **and** opt-in.
- `INV-08`: binding/telemetry failures degrade gracefully (chat never fails because of feedback plumbing).
- `INV-09`: no free text, no PII, no message text in feedback logs or scores.
- `P14`: `ChatResponse`, `X-Session-Token`, `X-Degraded-Mode`, quotas, spend cap, Tier-0, deadline, breakers unchanged; additive only.
- No new dependencies (backend lock and frontend lockfile unchanged); no migrations; `ci.yml` unchanged.

---

## 11. Risks & Trade-offs

| Risk / Trade-off | Impact | Mitigation |
| :--- | :--- | :--- |
| Client-chosen `X-Request-ID` collides with another session's turn | Wrong session could rate a trace | First-writer-wins binding (D9); `404` identical for foreign/unknown |
| No shared Redis in a multi-container deploy | Feedback `404` when the binding lives in another container's memory | Production uses Redis (`RedisCacheStore`); documented in RUNBOOK |
| Metric-filter percentiles/ratios noisy at closed-beta traffic | False alarms | `MinTurnsForRatioAlarms` guard, `notBreaching` missing data |
| Template syntax drift without `cfn-lint` | Deploy-time failure found late | Structure tests (types, required properties, exact thresholds, JSON dashboard body parse); human `validate-template` at deploy time per RUNBOOK |
| Live evals flaky on real catalog changes | False red runs | Tolerant assertions (category/grounding/relevance/budget), ≤ 20 cases, 90 % gate |
| Live run cost overrun | Unexpected spend | ≤ 20 cases, two passes, `LIVE_EVAL_MAX_COST_USD` hard stop, weekly cadence, opt-in |
| Dependency on Feature 6.1 names not yet on disk | Rework if names differ | Assumption A13; reconcile at STOP 1 before Group 2 |
| Awaiting Langfuse inside `/feedback` | Up to `langfuse_timeout_seconds` (1.5 s) added to a non-critical endpoint | Bounded timeout; failure still returns `200` |
