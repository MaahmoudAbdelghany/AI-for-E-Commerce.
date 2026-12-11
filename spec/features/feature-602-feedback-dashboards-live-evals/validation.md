# Validation Criteria: Feature 6.2 — Thumbs Feedback, CloudWatch Dashboards & Alarms, and Weekly Live Eval Gate

## 1. Success Definition
Feature 6.2 is validated when: (1) `POST /api/v1/feedback` enforces signed-session ownership (`401` on invalid/missing token, `404 feedback_target_not_found` identically on unknown/expired/foreign `request_id`, `422` on extra/invalid fields, `429` via per-IP RPM limiter without consuming daily chat quotas or touching the spend ledger), records latest rating wins, emits `feedback_recorded`, and dispatches one best-effort Langfuse `score-create` via `TelemetryTracer.record_feedback` (`NoOpTracer` safe); (2) both `/api/v1/chat` and `/api/v1/chat/stream` emit standardized `chat_turn_completed` and `spend_recorded` JSON events without PII/secrets; (3) the `Next.js` proxy `feedback` route forwards market-scoped signed cookies without minting/exposing tokens and `FeedbackButtons` in `ChatThread` persist/revert ratings in AR/EN; (4) `infra/aws/observability/cloudformation-observability.yaml`, `infra/aws/RUNBOOK.md`, and `.github/workflows/live-evals.yml` pass offline structural, secret, and IAM least-privilege checks (`Sensitive Areas`); and (5) the live-eval harness enforces `<= 20` cases, cost cap, Gemini + Groq passes, tolerant live-catalog grounding, `>= 90 %` gate, and version-stamped reports completely offline via fakes while skipping gracefully when opt-in/secrets are absent.

---

## 2. Requirement Traceability

| Requirement | Checks |
| :--- | :--- |
| **R1** (`request_id -> session_hash` 24 h binding, first-writer-wins) | T1.2, T1.3, T2.1, T2.3, T3.3, T3.6 |
| **R2** (`POST /api/v1/feedback` contract + OpenAPI + `401`/`422`) | T1.4, T2.1, T3.1, T3.2, T7.1, T7.3 |
| **R3** (`404 feedback_target_not_found` byte-identical) | T2.4, T3.5, T3.6 |
| **R4** (Latest rating wins + deterministic Langfuse score id) | T1.3, T1.5, T2.2 |
| **R5** (No daily quota/spend impact; per-IP RPM limiter applies) | T2.5, T2.6, T3.7 |
| **R6** (`TelemetryTracer.record_feedback` + Langfuse/NoOp + best-effort) | T1.5, T1.8, T3.4 |
| **R7** (`feedback_recorded` `structlog` event, no PII/secrets) | T1.7, T2.1, T2.2, T3.4 |
| **R8** (`chat_turn_completed` & `spend_recorded` standardized fields) | T1.6, T1.7, T2.7 |
| **R9** (Proxy `feedback` route + cookie isolation — Sensitive) | T2.8 |
| **R10** (Frontend `FeedbackButtons`, pending/error revert, persistence) | T1.9, T1.10, T1.11, T2.9, T3.9, T6.1, T6.2 |
| **R11** (CloudWatch Logs metric filters over exact JSON fields) | T1.12 |
| **R12** (CloudWatch dashboard covering all §3.10 widgets) | T1.14 |
| **R13** (5 standard alarms + 2 rollback alarms + SNS + ratio guards) | T1.13 |
| **R14** (`RUNBOOK.md` deploy, dashboard/alarms, rollback, live eval, 👎 loop) | T1.16 |
| **R15** (`.github/workflows/live-evals.yml` triggers, pins, secrets, skip) | T1.17, T3.11 |
| **R16** (Live eval harness caps, Gemini/Groq passes, tolerant checks, report) | T1.18, T3.10, T7.2 |
| **NFR1** (No free text, PII, raw session ids, tokens, or secrets) | T1.4, T1.5, T1.6, T1.7, T1.18, T3.2 |
| **NFR2** (Secrets & IAM least-privilege across template/workflow/runbook) | T1.15, T1.17, T5.1 |
| **NFR3** (Hexagonal `INV-02`, no `boto3` in app code) | T1.8, T5.2 |
| **NFR4** (100 % offline determinism + opt-in skip for `-m live`) | T4.1, T4.2, T7.2, TX.1 |
| **NFR5** (Bounded latency, 0 LLM/catalog calls on feedback, fail-open) | T2.1, T2.5, T3.3, T3.4 |
| **NFR6** (Case/cost caps, unchanged lockfiles, offline golden gate `<= $0.002`) | T1.17, T1.18, T5.3, TX.1 |
| **NFR7** (Accessibility, `aria-pressed`, keyboard, AR/EN RTL) | T1.9, T6.1, T6.2 |
| **NFR8** (`P14` contract preservation across existing routes & tests) | T4.1, T4.2, TX.1 |
| **NFR9** (CI least privilege: no PR/push trigger, SHA-pinned, `timeout-minutes`) | T1.17 |

---

## 3. Verification Tiers

### Tier 1: Unit Verification
- [x] **T1.1** — `AppSettings` validates `feedback_binding_ttl_seconds > 0` (default `86400`) and non-empty `feedback_key_prefix`, exposes both in `safe_summary()`, and `backend/.env.example` documents them (`backend/tests/unit/test_feedback_and_turn_log.py`).
- [x] **T1.2** — Session-hash helper computes deterministic SHA-256 hex digest of verified session id (never raw id or token) and builds namespaced `CacheStore` keys (`backend/tests/unit/test_feedback_and_turn_log.py`).
- [x] **T1.3** — Binding helper (`api/feedback.py`) writes `{session_hash, rating: None}` with 24 h TTL, enforces first-writer-wins (never overwrites a binding owned by another `session_hash`), and updates `rating` on repeat calls from the owner (`backend/tests/unit/test_feedback_and_turn_log.py`).
- [x] **T1.4** — `FeedbackRequest` / `FeedbackResponse` validate `rating in {"up","down"}`, `request_id` regex `^[A-Za-z0-9._:-]{1,128}$`, `country` default `EG`, and reject any extra field (such as `comment`) with `ValidationError` (`backend/tests/unit/test_feedback_and_turn_log.py`).
- [x] **T1.5** — `LangfuseTracer.record_feedback` posts one `score-create` batch event with `traceId=request_id`, `name="user_feedback"`, `value=1|0`, deterministic score id per `request_id`, and no PII/secret; `NoOpTracer.record_feedback` performs zero I/O (`backend/tests/unit/test_observability.py`).
- [x] **T1.6** — `chat_turn_completed` and `spend_recorded` log helpers emit JSON-native numeric/bool/string types covering all 6.2 fields (`session_hash`, `tier`, `llm_fallback_used`, `status`, `degraded`, `degraded_reason`, `scope`, `cost_usd`, `llm_cost_usd`, `catalog_cost_usd`, `llm_calls`, `tokens_in`, `tokens_out`, `llm_provider`, `breaker_open`, `breaker_states`, `country`) and omit message text, raw session id, and tokens (`backend/tests/unit/test_feedback_and_turn_log.py`).
- [x] **T1.7** — `feedback_recorded` emitter logs only `request_id`, `session_hash`, and `rating` (`backend/tests/unit/test_feedback_and_turn_log.py`).
- [x] **T1.8** — AST / import test confirms `domain/*` and `agent/*` import no vendor/adapter modules and `backend/src` contains no `boto3` or `botocore` imports (`backend/tests/unit/test_feedback_and_turn_log.py`).
- [x] **T1.9** — `FeedbackButtons` renders a labelled group with accessible Arabic/English button labels, updates `aria-pressed`, disables buttons while `pending=True`, and supports keyboard activation (`frontend/tests/unit/feedback-buttons.test.tsx`).
- [x] **T1.10** — Frontend `sendFeedback` client sends `POST /api/v1/feedback` with `{request_id, rating, country, language}` and parses `FeedbackResponse` or `ApiClientError` (`frontend/tests/unit/api.test.ts`).
- [x] **T1.11** — `storage.ts` persists and sanitizes `feedback` (`"up" | "down"`) on assistant `ChatMessageItem`s across local storage round-trips (`frontend/tests/unit/storage-and-format.test.ts`).
- [x] **T1.12** — `cloudformation-observability.yaml` parses cleanly via the CFN-safe YAML loader and defines `AWS::Logs::MetricFilter` resources matching exact `chat_turn_completed`, `spend_recorded`, and `feedback_recorded` event/field names (`backend/tests/unit/test_observability_manifests.py`).
- [x] **T1.13** — `cloudformation-observability.yaml` defines all 5 §3.10 alarms (`LatencyP95High > 3000`, `DegradedRateHigh > 0.05`, `CacheHitRatioLow < 0.40`, `DailySpendHigh > 0.8`, `CircuitBreakerOpen >= 1`) plus `RollbackTriggerLatency > 4000` and `RollbackTriggerDegraded > 0.10`, `MinTurnsForRatioAlarms` guard (default `20`), `TreatMissingData: notBreaching`, and an `AWS::SNS::Topic` target (`backend/tests/unit/test_observability_manifests.py`).
- [x] **T1.14** — `cloudformation-observability.yaml` defines an `AWS::CloudWatch::Dashboard` whose JSON body parses cleanly and includes widgets for every §3.10 metric (`backend/tests/unit/test_observability_manifests.py`).
- [x] **T1.15** — Secret and IAM scanners in `test_infra_manifests.py` and `test_observability_manifests.py` verify zero hardcoded secrets, zero IAM resources or wildcard policies in `cloudformation-observability.yaml`, and zero secret leakage in `.github/workflows/live-evals.yml`.
- [x] **T1.16** — `RUNBOOK.md` contains required sections/commands for observability stack deploy, dashboard/alarms, rollback trigger (`P95 > 4 s` or `degraded > 10 %` within 30 min), rollout/rollback steps, weekly live eval, weekly 👎 review, and preserves all prior Phase 4/5 keywords (`backend/tests/unit/test_observability_manifests.py`, `backend/tests/unit/test_infra_manifests.py`).
- [x] **T1.17** — `.github/workflows/live-evals.yml` triggers only on `schedule` (Monday) and `workflow_dispatch`, clamps case count `<= 20`, uses `permissions: contents: read`, SHA-pinned actions, `concurrency`, `timeout-minutes`, `${{ secrets.* }}` by name only, and checks missing secrets with green `::notice::` exit (`backend/tests/unit/test_observability_manifests.py`).
- [x] **T1.18** — Offline live-eval harness tests (`test_live_eval_harness.py`) verify case cap (`<= 20`), Gemini + Groq separate passes (missing key skips pass), tolerant live-catalog grounding, `cost_cap` abort/fail when cumulative USD reaches `LIVE_EVAL_MAX_COST_USD`, `>= 0.90` gate failure, and JSON/Markdown report stamped with `PROMPT_VERSION`, `SCORING_VERSION`, `catalog_version`, and zero secrets (`backend/tests/unit/test_live_eval_harness.py`).

### Tier 2: Integration Verification
- [x] **T2.1** — `POST /api/v1/chat` and `POST /api/v1/chat/stream` both write the `request_id -> session_hash` binding on `200`; `POST /api/v1/feedback` with the owning `X-Session-Token` returns `200` `{request_id, rating, status: "recorded"}`, emits `feedback_recorded`, and performs 0 LLM/catalog calls (`backend/tests/integration/test_feedback_endpoint.py`).
- [x] **T2.2** — Repeated `POST /api/v1/feedback` from the owning session updates the stored rating (`up` → `down`) and sends a score with the same deterministic score id (`backend/tests/integration/test_feedback_endpoint.py`).
- [x] **T2.3** — First-writer-wins binding protection: a second session submitting a turn with an existing `request_id` does not overwrite the original owner's binding (`backend/tests/integration/test_feedback_endpoint.py`).
- [x] **T2.4** — `POST /api/v1/feedback` for an unknown, expired, or foreign `request_id` returns `404 feedback_target_not_found` with byte-identical payloads and zero tracer/`feedback_recorded` calls (`backend/tests/integration/test_feedback_endpoint.py`).
- [x] **T2.5** — `POST /api/v1/feedback` succeeds even after the daily session/IP chat quota is exhausted, never increments daily chat quotas, never reads/writes the spend ledger, and succeeds while `spend_cap_mode` is active (`backend/tests/integration/test_feedback_endpoint.py`).
- [x] **T2.6** — `/api/v1/feedback` is enforced by the per-IP sliding-window RPM limiter and returns `429 rate_limit_exceeded` with `Retry-After` when exceeded (`backend/tests/integration/test_feedback_endpoint.py`).
- [x] **T2.7** — Both `/api/v1/chat` and `/api/v1/chat/stream` emit `chat_turn_completed` with all 6.1 + 6.2 fields, and `/chat`, `/chat/stream`, and `/search` emit `spend_recorded` with numeric `cost_usd` and `source` (`backend/tests/integration/test_feedback_endpoint.py`).
- [x] **T2.8** — `Next.js` proxy allowlists `POST /api/v1/feedback` (405 on GET), injects the token for the body's `country` from `commerce_ai_sessions`, strips browser/upstream `X-Session-Token`, never writes a new cookie on 200, and clears only that market on 401 (`frontend/tests/integration/proxy-routes.test.ts`).
- [x] **T2.9** — `ShoppingWorkspace` renders 👍/👎 buttons per assistant message with `requestId`, persists the rating on success, and keeps user messages free of feedback buttons (`frontend/tests/integration/shopping-workspace.test.tsx`).

### Tier 3: Error & Edge-Case Verification
- [x] **T3.1** — `POST /api/v1/feedback` with missing, malformed, or tampered `X-Session-Token` returns `401 invalid_session_token`, never mints a token, and never reads the binding store (`backend/tests/integration/test_feedback_endpoint.py`).
- [x] **T3.2** — `POST /api/v1/feedback` rejects extra fields (e.g. `{"comment": "pii"}`), invalid `rating`, or invalid `request_id` characters with `422` (`backend/tests/integration/test_feedback_endpoint.py`).
- [x] **T3.3** — Binding `CacheStore` write failure during `/api/v1/chat` or `/api/v1/chat/stream` logs a warning and still completes the `200` chat response (`backend/tests/integration/test_feedback_endpoint.py`).
- [x] **T3.4** — `LangfuseTracer.record_feedback` raising or returning HTTP 500 does not fail `/api/v1/feedback`: endpoint still returns `200` and emits `feedback_recorded` (`backend/tests/integration/test_feedback_endpoint.py`, `backend/tests/unit/test_observability.py`).
- [x] **T3.5** — Binding store outage (`CacheStoreError` on read) in `/api/v1/feedback` returns `503 feedback_unavailable` (`retriable=True`) (`backend/tests/integration/test_feedback_endpoint.py`).
- [x] **T3.6** — `401`/`422`/`429` chat failures never write a `request_id` binding; an expired binding returns the same `404 feedback_target_not_found` (`backend/tests/integration/test_feedback_endpoint.py`).
- [x] **T3.7** — Feedback when `app.state.cache_store` is `None` falls back to the app-owned bounded `InMemoryTTLCache` feedback store (`backend/tests/integration/test_feedback_endpoint.py`).
- [x] **T3.8** — Repeated double-clicks while pending are ignored (button disabled); subsequent click after completion updates rating cleanly (`frontend/tests/unit/feedback-buttons.test.tsx`).
- [x] **T3.9** — Failed `sendFeedback` call reverts the UI button state to the prior rating and renders a localized AR/EN inline error (`frontend/tests/integration/shopping-workspace.test.tsx`).
- [x] **T3.10** — Live eval runner stops early and fails with `cost_cap` when injected cumulative cost hits `LIVE_EVAL_MAX_COST_USD` (`backend/tests/unit/test_live_eval_harness.py`).
- [x] **T3.11** — Secret scanner verifies zero raw secret values or unguarded `pull_request`/`push` triggers in `.github/workflows/live-evals.yml` (`backend/tests/unit/test_infra_manifests.py`, `backend/tests/unit/test_observability_manifests.py`).

### Tier 4: Regression Checks
- [x] **T4.1** — Full backend test suite passes offline: `uv run --directory backend pytest -v`.
- [x] **T4.2** — Full frontend test suite passes offline: `npm --prefix frontend test`.

### Tier 5: Build, Lint & Type Checks
- [x] **T5.1** — Secret/IAM checks pass (`test_infra_manifests.py`, `test_observability_manifests.py`) plus `uv run --directory backend ruff check .` and `uv run --directory backend ruff format --check .`.
- [x] **T5.2** — Backend type check (`uv run --directory backend mypy src`) and frontend lint/typecheck (`npm --prefix frontend run lint`, `npm --prefix frontend run typecheck`) pass.
- [x] **T5.3** — Lockfiles unchanged and verified (`uv lock --directory backend --check`) + frontend build clean (`npm --prefix frontend run build`).

### Tier 6: Manual / Visual Verification
- [ ] **T6.1** — Arabic RTL feedback UX: start backend + frontend (`uvicorn commerce_ai.main:app --reload --port 8000` and `npm --prefix frontend run dev`), complete a chat turn, click 👍 on the assistant reply → confirm button highlights (`aria-pressed="true"`), `POST /api/v1/feedback` returns `200`, then click 👎 → rating updates and persists across browser reload (`localStorage`).
- [ ] **T6.2** — English LTR & error-revert check: switch UI to English, intercept `/api/v1/feedback` to return `500` in DevTools (or stop backend momentarily) and click 👍 → confirm selection reverts and localized error message displays cleanly without breaking chat history.

### Tier 7: API / CLI / Application Checks
- [x] **T7.1** — OpenAPI contract check: inspect generated `/openapi.json` (in ASGI test) to verify `POST /api/v1/feedback` documents `200`, `401`, `404`, `422`, `429`, `503` and `FeedbackRequest` rejects extra properties.
- [x] **T7.2** — Live eval opt-in safety check: run `uv run --directory backend pytest tests/evals/test_live_evals.py -m live -v` without `LIVE_EVAL_OPT_IN=1` → confirm it skips immediately with zero network or paid API calls.
- [x] **T7.3** — End-to-end ASGI feedback round-trip: `POST /api/v1/chat` → extract `request_id` + `X-Session-Token` → `POST /api/v1/feedback` returns `200` `{request_id, rating: "up", status: "recorded"}` with no `X-Session-Token` header returned.

### Extra Gates
- [x] **TX.1** — Offline golden evaluation suite passes: `uv run --directory backend pytest tests/evals -v` (`>= 90 %` pass rate, `0.00 %` hallucination, `max_llm <= 2`, unit cost `<= $0.002`).

---

## 4. Automated Execution Commands
```text
uv run --directory backend pytest tests/unit/test_feedback_and_turn_log.py tests/unit/test_observability.py tests/unit/test_observability_manifests.py tests/unit/test_infra_manifests.py tests/unit/test_live_eval_harness.py tests/integration/test_feedback_endpoint.py -v
uv run --directory backend pytest tests/evals/test_live_evals.py -m live -v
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
| Targeted backend tests (`uv run --directory backend --no-sync pytest tests/unit/test_feedback_and_turn_log.py tests/unit/test_observability.py tests/unit/test_observability_manifests.py tests/unit/test_infra_manifests.py tests/unit/test_live_eval_harness.py tests/integration/test_feedback_endpoint.py -v`) | ✅ | `57 passed` in `7.52s` |
| Live eval opt-in safety check without `LIVE_EVAL_OPT_IN=1` (`uv run --directory backend --no-sync pytest tests/evals/test_live_evals.py -m live -v`) | ✅ | `1 skipped` in `0.64s` (zero live API calls) |
| Full backend suite (`uv run --directory backend --no-sync pytest -v`) | ✅ | `292 passed, 2 deselected` in `51.83s` (`evals` + `live` deselected by `pyproject.toml`, verified separately above/below) |
| Offline golden eval gate (`uv run --directory backend --no-sync pytest tests/evals -v`) | ✅ | `1 passed, 1 deselected` in `2.51s` (`test_golden_arabic_english_evaluation_gate` passed; `live` deselected) |
| Backend lockfile check (`uv run --directory backend --no-sync uv lock --check`) | ✅ | `Resolved 71 packages in 2ms` (exit `0`, unchanged) |
| Backend Ruff lint (`uv run --directory backend --no-sync ruff check .`) | ✅ | `All checks passed!` (exit `0`) |
| Backend Ruff format check (`uv run --directory backend --no-sync ruff format --check .`) | ✅ | `109 files already formatted` (exit `0`) |
| Backend Mypy strict typecheck (`uv run --directory backend --no-sync mypy src`) | ✅ | `Success: no issues found in 65 source files` (exit `0`) |
| Frontend Vitest suite (`npm.cmd --prefix frontend test`) | ✅ | `9 passed test files (55 passed tests)` in `16.03s` |
| Frontend ESLint (`npm.cmd --prefix frontend run lint`) | ✅ | `eslint src tests` exited `0` (0 warnings/errors) |
| Frontend TypeScript check (`npm.cmd --prefix frontend run typecheck`) | ✅ | `tsc --noEmit` exited `0` |
| Frontend Next.js production build (`npm.cmd --prefix frontend run build`) | ✅ | `next build` compiled cleanly in `2.3s` (exit `0`) |
| Manual Tier 6 checks (`T6.1` AR RTL reload persistence, `T6.2` EN LTR error-revert) | ⏸ Pending human check | Left unchecked `[ ]` above for manual browser verification at review gate |
