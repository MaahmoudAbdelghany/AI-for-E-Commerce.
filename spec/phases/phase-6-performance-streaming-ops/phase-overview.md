# Phase Overview: Phase 6 — Performance, Streaming & Production Operations

- **Phase branch**: `phase/6-performance-streaming-ops`
- **Roadmap section**: `spec/roadmap.md` → Phase 6
- **Execution mode**: Phase mode (7 steps, stop after each; Sensitive Areas flagged for STOP 1, STOP 2, and `launch-review`)
- **Status**: Validated
- **Architecture explanation**: [phase-6-architecture.md](file:///C:/Users/sadim/.gemini/antigravity/brain/23ff8a91-2da7-490a-856b-140edd88a49f/phase-6-architecture.md)
- **Sensitive areas touched** (`spec/sdd-profile.md`):
  - **CI/CD pipelines**: `.github/workflows/live-evals.yml` (new, Feature 6.2). `ci.yml` stays unchanged unless a check must be added for new test files (none expected).
  - **Cloud IaC**: `infra/aws/observability/**` (new CloudWatch dashboard + alarms + metric filters, Feature 6.2), `infra/aws/app-runner/*.yaml` and `infra/aws/ecs-fargate/*` (autoscaling parameters, Feature 6.3), `infra/aws/RUNBOOK.md` (rollback trigger, sale-day playbook).
  - **Session/proxy security boundary**: `frontend/src/lib/proxy.ts` and `frontend/src/app/api/v1/[...path]/route.ts` (SSE pass-through must keep the `HttpOnly` signed-session cookie logic intact; new `feedback` + `chat/stream` routes), Feature 6.1 / 6.2.
  - **Prompt guardrails**: `backend/src/commerce_ai/agent/prompts.py` (static-prefix reordering for implicit provider caching + `PROMPT_VERSION`), Feature 6.1.
  - **Explicitly untouched**: `backend/migrations/**` (no new tables, `D25`), session signing (`api/session_tokens.py`).

---

## 1. Phase Goal & Why

Phase 6 closes the last scheduled production gaps `G6`–`G11` from [`spec/system-design.md`](../../system-design.md) so the paused `v0.1.0-rc1` launch review (closed beta, EG/SA/AE, ≤ 200 testers) can resume (`D26`, `D27`):

1. **Feature 6.1 — Faster, cheaper, honest answers (`G6`, `G7`, `G8`)**: an L2 cache of the final deterministic response, provider-side implicit prompt caching (L3), version-in-key invalidation, a `SALE_MODE` that shortens price freshness from 30 to 10 minutes, a visible "last updated X min ago" on every card, and progressive SSE streaming so cards appear before the summary.
2. **Feature 6.2 — See problems, learn from users, catch regressions (`G9`, `G10`)**: thumbs 👍/👎 feedback recorded on the Langfuse trace + `structlog`, a CloudWatch dashboard with the five alerts and the rollback trigger, a rollout/rollback runbook, and a weekly + manual live eval gate (≥ 90 %).
3. **Feature 6.3 — Survive sale day (`G11`)**: cross-container single-flight on Redis so identical intents trigger one Serper call, configurable autoscaling (closed-beta `min 1` default, GA `2–10` Multi-AZ), a pre-sale L1 cache warming script, and a local mock-provider Locust load test targeting 120 req/s.

Mission link: P95 ≤ 3.0 s miss / ≤ 300 ms hit, unit cost ≤ \$0.002, 0 % hallucinated facts, and an operable, observable closed beta (`mission.md` §4).

---

## 2. Features in This Phase

| Order | Roadmap ID | Folder | Size | Status | Depends on |
| :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | **Feature 6.1** | [`spec/features/feature-601-response-cache-freshness-streaming/`](../../features/feature-601-response-cache-freshness-streaming/) | Medium (5 groups) | ✅ Committed | Phases 1–5 (`main`) |
| 2 | **Feature 6.2** | [`spec/features/feature-602-feedback-dashboards-live-evals/`](../../features/feature-602-feedback-dashboards-live-evals/) | Medium (4–5 groups) | ✅ Committed | **Feature 6.1** (`request_id` in SSE `done` event, version constants, `cache_layer` log field) |
| 3 | **Feature 6.3** | [`spec/features/feature-603-distributed-singleflight-scaling-loadtest/`](../../features/feature-603-distributed-singleflight-scaling-loadtest/) | Medium (4 groups) | ✅ Committed | **Feature 6.1** (`fetched_at`, effective TTL), **Feature 6.2** (runbook structure) |

Merge/split decisions made during the interview: none — the three roadmap features stay as scheduled (`D26`). Version constants (`G10`) are split by need: Feature 6.1 introduces `PROMPT_VERSION` / `SCORING_VERSION` + fingerprint test (needed for cache keys); Feature 6.2 adds them to the live eval report and documents rollout/rollback.

---

## 3. Shared Decisions (apply to all features)

| # | Decision | Source | Rationale |
| :--- | :--- | :--- | :--- |
| **P1** | **L2 response cache = deterministic results only**: stores the post-guardrail Top-3 offers + template summary + status, keyed by the **fully resolved intent** (after session-context merge, i.e. `catalog_cache_key()` input) + market + store filter + response language + `PROMPT_VERSION` + `SCORING_VERSION` + `catalog_version`. Never stores free LLM summaries, degraded, clarify, off-topic, or error responses. An L2 hit still saves the session (prior intent + last offers) so follow-ups keep working, still counts toward quotas, and records `0` spend. | Human (interview Q2) + `system-design.md` §3.5 | Correct for follow-ups ("هات حاجة أرخص") because the key is built after context merge; zero risk of replaying stale free-text LLM prose. |
| **P2** | **L3 provider prompt caching = implicit only**: reorder prompts so the static system/instruction prefix comes first and variable content last; parse and record provider-reported cached-token counts (Gemini `cachedContentTokenCount`, OpenAI-compatible `prompt_tokens_details.cached_tokens` when present) and discount them in cost accounting. No paid explicit `cachedContents` API. | Human (Q3) | Zero added infra or storage cost; measurable via traces. |
| **P3** | **Version-in-key invalidation**: `PROMPT_VERSION` (in `agent/prompts.py`) and `SCORING_VERSION` (in `config/scoring.py`) are code constants guarded by a fingerprint unit test that fails when prompt text or scoring weights change without a version bump; `catalog_version` is an `AppSettings` field (default `"1"`) bumped to invalidate all catalog/L2 entries. All three appear in L1/L2 keys and in traces/logs. | Human (Q8) + `system-design.md` §3.11 | Cache can never serve answers produced by an older prompt or scoring profile. |
| **P4** | **`SALE_MODE` + freshness**: `AppSettings.sale_mode: bool = False` read at startup (redeploy to change). Effective catalog TTL = `sale_mode_cache_ttl_seconds` (default `600`) when on, else `cache_ttl_seconds` (`1800`). L2 TTL = the same effective TTL. Every `ProductOffer` gets `fetched_at` (UTC) stamped when fetched from the upstream provider and persisted with it in L1/L2; the API exposes it (additive field) and each card shows a localized "last updated X min ago". | Human (Q5) + `system-design.md` §3.6 | Honest freshness; a cache hit shows the real fetch time, not the response time. |
| **P5** | **SSE streaming**: new `POST /api/v1/chat/stream` (`text/event-stream`) emitting `intent` → `offers` → `summary` → `done` (or `error`), reusing the exact same workflow (no duplicated business logic), the same signed-session auth, quotas (counted once per turn), spend cap, Tier-0, deadline budget, and guardrails as `/api/v1/chat`. The browser uses streaming by default through the `Next.js` proxy (body piped without buffering, signed-session cookie logic unchanged), and falls back automatically to `/api/v1/chat` if the stream fails **before the first event**. `/api/v1/chat` stays for API clients. | Human (Q4) + `system-design.md` §3.9 | Lower perceived latency without weakening the Phase 5 security boundary. |
| **P6** | **Feedback endpoint**: `POST /api/v1/feedback` `{request_id, rating: "up"\|"down"}`; requires a valid signed session; accepts only a `request_id` issued to the **same** session (binding `request_id → session hash` written to `CacheStore` with 24 h TTL by both chat endpoints); one rating per request (latest wins); does **not** consume the daily chat quota but is subject to the per-IP RPM limiter; no free text. Recorded as a Langfuse trace score (via a new `TelemetryTracer` method, no-op when Langfuse is off) + a `structlog` event. No DB table or migration (`D25`). Unknown/foreign `request_id` → `404 feedback_target_not_found` (no ownership leak). | Human (Q6) + `D25` | Abuse-resistant without new persistence. |
| **P7** | **Metrics source**: CloudWatch Logs **metric filters** over the existing `structlog` JSON (standardized per-turn event with `latency_ms`, `cache_layer` (`l2`/`l1`/`miss`), `tier`, `status`, `degraded_reason`, `scope`, `cost_usd`, `breaker_open`, plus feedback events). Dashboard, five alarms (system-design §3.10), and metric filters are a `CloudFormation` template; no AWS SDK in application code. | Human (Q7) | Zero new runtime dependency; reuses Phase 4 logging. |
| **P8** | **Weekly live eval gate**: `.github/workflows/live-evals.yml` — cron Monday + `workflow_dispatch`; real primary `Gemini` then fallback `Groq`, real `Serper`; max 20 cases per run and a per-run cost cap; skips gracefully (green, with a notice) when secrets are absent; fails when pass rate < 90 %. Assertions must tolerate live catalog variation (relevance/grounding/category checks, not exact products). | Human (Q9) + `D24` | Catches silent model/prompt regressions at bounded cost. |
| **P9** | **Distributed single-flight**: new `DistributedLock` port; Redis adapter uses `SET NX PX=3000` per `catalog_cache_key`; the lock holder fetches + writes L1; waiters poll L1 within the remaining deadline budget, then fetch themselves. Redis error → fail-open to the existing in-process single-flight (consistent with quota fail-open, `D22`). | `system-design.md` §3.9 (`D12`) + agent default (fail-open) | One Serper call per hot intent across containers without risking availability. |
| **P10** | **Autoscaling templates**: min/max/concurrency become template parameters; closed-beta default `min 1` (`99.5 %`), GA profile documented as `min 2 / max 10`, Multi-AZ (`99.9 %`). No live deploy. | Roadmap + `D16`, `D23` | Cost-appropriate beta, one-parameter switch for GA. |
| **P11** | **Load test**: `Locust` in a separate uv dependency group `loadtest` (not in the production image, not installed by CI's `--dev` sync) against the backend running with seed catalog + fake LLM; verified locally with a short smoke run only — 120 req/s is the documented target, not proven on this machine. | Human (Q10) + `D23` | Python-native tool, no extra binary. |
| **P12** | **Cache warming**: curated per-market intent list in the repo (top-N) + optional `--input` file exported from logs; dry-run by default; real warming needs an explicit `--execute` flag and respects the spend cap. | Human (Q11) | Safe by default; no surprise Serper bill. |
| **P13** | **Validation is fully offline**: tests, golden eval gate, template/workflow structure checks (`test_infra_manifests.py`-style), lint/format/type/build. Manual browser checks (streaming, feedback, "last updated") are done by the human. No real AWS deploy or paid provider call by the agent. | Human (Q12) + `INV-07`, `D23` | Zero spend, deterministic evidence. |
| **P14** | **Phase 5 contracts are preserved**: signed sessions, `X-Session-Token`, `X-Degraded-Mode`, quotas, spend cap, Tier-0, 3.0 s deadline, breakers, Never-Say. New response fields are additive only. | `phase-5` overview | No regressions to security/cost controls. |

---

## 4. Cross-Feature Architecture & Data Flow

```mermaid
flowchart TD
    Browser["Shopper Browser (RTL)"] -->|"POST /api/v1/chat/stream (default)"| Proxy["Next.js Proxy (6.1: streamed pipe, same signed cookie map)"]
    Browser -->|"POST /api/v1/feedback (6.2)"| Proxy
    Proxy -->|"fallback before first event"| ChatREST["/api/v1/chat"]
    Proxy --> Stream["6.1 /api/v1/chat/stream (SSE)"]
    Stream --> Gate["Phase 5 gate: signed session, quotas, spend cap"]
    ChatREST --> Gate
    Gate --> WF["ShoppingAssistantWorkflow (Tier-0 / Tier-1, 3 s budget)"]
    WF -->|"resolved intent"| L2{"6.1 L2 response cache (versioned key)"}
    L2 -->|"hit"| Emit["intent -> offers -> summary -> done"]
    L2 -->|"miss"| L1["L1 offers cache (SALE_MODE TTL, fetched_at)"]
    L1 -->|"miss"| SF["6.3 Distributed single-flight (Redis SET NX PX=3000)"]
    SF --> Serper["Serper (breaker, 1 retry)"]
    L1 --> Rank["Deterministic ranking (INV-03)"]
    Serper --> L1
    Rank --> Sum["Template summary + output guardrails"]
    Sum -->|"write"| L2
    Sum --> Emit
    Emit -->|"request_id -> session hash (24 h)"| Bind[("CacheStore binding")]
    Proxy --> FB["6.2 /api/v1/feedback"] --> Bind
    FB --> Tracer["Langfuse score + structlog"]
    WF --> Logs["structlog per-turn event (cache_layer, tier, latency, cost, versions)"]
    Logs --> CW["6.2 CloudWatch metric filters, dashboard, 5 alarms"]
    Warm["6.3 warm_cache script"] --> L1
    Locust["6.3 Locust (mock providers)"] --> Proxy
```

### Cross-Feature Contract
- **Feature 6.1 owns**: `PROMPT_VERSION`, `SCORING_VERSION`, `catalog_version`, fingerprint test; `ProductOffer.fetched_at`; `sale_mode` + `sale_mode_cache_ttl_seconds` and an `effective_cache_ttl_seconds` helper; L2 cache (key builder + read/write in the workflow path); implicit-cache prompt ordering + cached-token accounting; `POST /api/v1/chat/stream` and its SSE event schema (the `done` event carries `request_id`, final `status`, and telemetry like the REST response); proxy streaming route + frontend streaming client with fallback; "last updated" on `OfferCard`; standardized per-turn `structlog` fields `cache_layer`, `prompt_version`, `scoring_version`, `catalog_version`.
- **Feature 6.2 owns**: `request_id → session hash` binding (written by both chat endpoints via a small helper), `POST /api/v1/feedback`, `TelemetryTracer.record_feedback(...)` (Langfuse score + NoOp), proxy `feedback` route, 👍/👎 UI on each assistant answer; remaining standardized log fields needed by metric filters (`tier`, `status`, `degraded_reason`, `scope`, `cost_usd`, `breaker_open`, feedback event); `infra/aws/observability/` template; RUNBOOK sections (dashboard, alarms, rollback trigger, rollout/rollback, weekly 👎 review → golden cases); `.github/workflows/live-evals.yml` + live eval runner caps and version stamping.
- **Feature 6.3 owns**: `DistributedLock` port + Redis/in-memory adapters wired into `CachedCatalogProvider`; autoscaling template parameters + RUNBOOK sale-day playbook; `warm_cache` script + curated intent lists; `loadtest` dependency group + `locustfile.py` + mock-provider run instructions.

### Phase-Wide Invariants (`spec/tech.md`)
- **`INV-01`**: no secrets in code, templates, or workflows (GitHub Actions secrets only, referenced by name).
- **`INV-02`**: Redis/httpx/Langfuse stay in `adapters/`; domain/agent depend on ports (`CacheStore`, `DistributedLock`, `TelemetryTracer`).
- **`INV-03`**: ranking stays deterministic; the L2 cache stores deterministic output only.
- **`INV-04`**: ≤ 2 LLM calls per turn; streaming adds no LLM call.
- **`INV-05`**: zero hallucinated prices/URLs — cached and streamed payloads pass the same output guardrails; `fetched_at` is real fetch time.
- **`INV-07`**: `pytest` 100 % offline; live evals stay behind `@pytest.mark.live`.

---

## 5. Phase-Level Integration Validation (run in Step 5)
- [x] PI.1 — End-to-end (new `backend/tests/integration/test_phase6_e2e.py`): stream a first shopping turn (L2 miss) → events in order `intent`, `offers`, `summary`, `done` with `request_id`; repeat the same turn in a new session → L2 hit with identical offers, `cache_layer="l2"`, `0` spend; send 👍 for that `request_id` → `200`; send feedback for a foreign `request_id` → `404`; with `sale_mode=True` the L1/L2 TTL is 600 s; offers carry `fetched_at`; concurrent identical intents across two provider instances sharing a fake lock → one upstream fetch.
- [x] PI.2 — Full suites: `uv run --directory backend pytest -v` and `npm --prefix frontend test`.
- [x] PI.3 — Lint / format / type / build: `uv lock --directory backend --check`, `uv run --directory backend ruff check .`, `uv run --directory backend ruff format --check .`, `uv run --directory backend mypy src`, `npm --prefix frontend run lint`, `npm --prefix frontend run typecheck`, `npm --prefix frontend run build`.
- [x] PI.4 — Extra gates: `uv run --directory backend pytest tests/evals -v` (≥ 90 % pass, 0 % hallucination, `max_llm ≤ 2`).
- [ ] PI.5 — Manual (human): browser check of progressive rendering, fallback when the stream route is blocked, 👍/👎, and "last updated" in Arabic and English; Locust smoke run command from Feature 6.3.

| Check | Command | Result | Date |
| :--- | :--- | :--- | :--- |
| **PI.1** (Backend E2E) | `uv run --directory backend --no-sync pytest tests/integration/test_phase6_e2e.py -v` | Exit `0`: `3 passed, 1 warning in 4.75s` (collected `3 items`) | 2026-12-11 |
| **PI.2** (Backend suite) | `uv run --directory backend --no-sync pytest -v` | Exit `0`: `321 passed, 2 deselected, 1 warning in 56.60s` (`collected 323 items / 2 deselected / 321 selected`; `42` executed test files out of `44` `test_*.py` files under `backend/tests`) | 2026-12-11 |
| **PI.2** (Frontend suite) | `npm.cmd --prefix frontend test` (`vitest run`) | Exit `0`: `9 passed (9)` test files, `55 passed (55)` tests, Vitest duration `25.54s` (wall `28.68s`) | 2026-12-11 |
| **PI.3** (Backend lock) | `uv lock --directory backend --check` | Exit `0`: `Resolved 98 packages in 2ms` | 2026-12-11 |
| **PI.3** (Backend lint) | `uv run --directory backend --no-sync ruff check .` | Exit `0`: `All checks passed!` | 2026-12-11 |
| **PI.3** (Backend format) | `uv run --directory backend --no-sync ruff format --check .` | Exit `0`: `121 files already formatted` | 2026-12-11 |
| **PI.3** (Backend types) | `uv run --directory backend --no-sync mypy src` | Exit `0`: `Success: no issues found in 71 source files` | 2026-12-11 |
| **PI.3** (Frontend lint) | `npm.cmd --prefix frontend run lint` (`eslint src tests`) | Exit `0` (wall `6.76s`) | 2026-12-11 |
| **PI.3** (Frontend types) | `npm.cmd --prefix frontend run typecheck` (`tsc --noEmit`) | Exit `0` (wall `4.26s`) | 2026-12-11 |
| **PI.3** (Frontend build) | `npm.cmd --prefix frontend run build` (`next build` 15.5.29) | Exit `0`: compiled `3.8s` / `4/4` static pages (wall `54.97s`) | 2026-12-11 |
| **PI.4** (Golden evals) | `uv run --directory backend --no-sync pytest tests/evals -v` | Exit `0`: `1 passed, 1 deselected, 1 warning in 2.42s` (`collected 2 items / 1 deselected / 1 selected`); `evaluate_scenarios(load_golden_dataset())`: `39/39` passed (`100.0%` >= `90%`), `hallucination_rate=0.0%`, `anti_accessory_compliance_rate=100.0%`, `safety_compliance_rate=100.0%`, `max_llm_calls_per_turn=2`, `max_estimated_unit_cost_usd=$0.0008090` (<= `$0.002`), `mean_estimated_unit_cost_usd=$0.0005423...`, `total_cost_usd=$0.0237675` | 2026-12-11 |
| **PI.4** (Live opt-in skip) | `uv run --directory backend --no-sync pytest tests/evals/test_live_evals.py -m live -v` | Exit `0`: `1 skipped, 1 warning in 0.71s` (clean skip without `LIVE_EVAL_OPT_IN=1`) | 2026-12-11 |
| **PI.5** (Manual human checks) | Browser streaming/fallback/👍👎/freshness + Locust smoke command (Feature 6.3) | Pending manual human check | 2026-12-11 |

---

## 6. Risks & Stop Conditions

| Risk | Mitigation |
| :--- | :--- |
| SSE buffering by the Next.js route handler or App Runner/ALB breaks progressive rendering | Proxy pipes `ReadableStream` with `Cache-Control: no-cache`, `X-Accel-Buffering: no`; automatic fallback to `/api/v1/chat` before first event; manual check PI.5 |
| Cookie must be set after streaming has started | Session token is minted/verified before the workflow runs, so upstream headers (incl. `X-Session-Token`) arrive before the body; the proxy sets the cookie from headers before piping |
| L2 benefit is modest while `explain_mode=template` is default (summary already costs 0 tokens) | Accepted: L2 mainly lowers P95 on hits and skips ranking/guardrails; hit ratio is measured on the dashboard (alarm < 40 %) |
| Live evals flaky due to real catalog changes | Tolerant assertions (category/grounding/relevance), 20-case cap, 90 % gate |
| Locust cannot reach 120 req/s on a dev laptop | Documented as target; human runs it on adequate hardware (`D23`) |
| Template syntax drift (no `cfn-lint` installed) | Structure checks in `test_infra_manifests.py`; adding `cfn-lint` would be a `sdd-replan` tech-stack change |

Stop and ask the human if: a feature stays red after 2 fix attempts, or a fix needs a change to intent, scope, or a `tech.md` invariant.

---

## 7. Execution Log (filled by the orchestrator)

| Feature | Subagent result | Validation | Local commit | Notes |
| :--- | :--- | :--- | :--- | :--- |
| **Feature 6.1** | ✅ Implemented by fresh subagent (`f7a4a8aa`) across Groups 1–5 (version constants/fingerprints, `SALE_MODE` + `fetched_at` freshness, L1/L2 caching, L3 static prefix + cached tokens, `POST /api/v1/chat/stream` via shared `astream` core, unbuffered proxy SSE, progressive UI + relative timestamp) | ✅ Orchestrator re-verified: `122 passed` targeted (`15.87s`), `272 passed, 2 deselected` full backend (`72.92s`), `tests/evals` `1 passed, 1 deselected` (`2.78s`), `uv lock --check` (`71` packages), `ruff check .`, `ruff format --check .` (`104` files), `mypy src` (`64` files), `8 passed / 50 passed` frontend (`16.12s`), `eslint`, `tsc --noEmit`, `next build`; subagent `T7.1` ASGI smoke green; `T6.1`–`T6.3` manual checks preserved `[ ]` | `feat(cache-streaming): implement Feature 6.1 L2 response cache, prompt caching, freshness and SSE streaming` | Sensitive Areas (`frontend/src/lib/proxy.ts`, `agent/prompts.py`, `agent/intent.py`); small spec sync in `plan.md` §5.5 & §6 |
| **Feature 6.2** | ✅ Implemented by fresh subagent (`b6da638c`) across Groups 1–5 (session-bound `POST /api/v1/feedback`, `LangfuseTracer.record_feedback`, standardized `chat_turn_completed` / `spend_recorded` / `feedback_recorded` logs, CloudWatch zero-IAM template + 10 widgets + 5+2 alarms + `RUNBOOK.md`, weekly `.github/workflows/live-evals.yml`, UI `FeedbackButtons` + proxy route) | ✅ Orchestrator re-verified: `57 passed` targeted (`5.18s`), `test_live_evals.py -m live` `1 skipped` (`0.66s`), `292 passed, 2 deselected` full backend (`56.96s`), `tests/evals` `1 passed, 1 deselected` (`5.74s`), `uv lock --check` (`71` packages), `ruff check .`, `ruff format --check .` (`109` files), `mypy src` (`65` files), `9 passed / 55 passed` frontend (`16.50s`), `eslint`, `tsc --noEmit`, `next build`; `T6.1`–`T6.2` manual checks preserved `[ ]` | `feat(observability): implement Feature 6.2 thumbs feedback, CloudWatch stack and weekly live eval gate` | Sensitive Areas (`.github/workflows/live-evals.yml`, `infra/aws/observability/cloudformation-observability.yaml`, `infra/aws/RUNBOOK.md`, `frontend/src/lib/proxy.ts`); small spec sync in `plan.md` §8 (`api/turn_logging.py`, `api/sse.py`, `ShopSessionContext.tsx`) |
| **Feature 6.3** | ✅ Implemented by fresh subagent (`151c0f56`) across Groups 1–4 (`DistributedLock` port + `RedisDistributedLock` / `InMemoryDistributedLock`, `CachedCatalogProvider` + `main.py` single-flight wiring, `commerce_ai.ops.warm_cache` CLI + curated `eg/sa/ae.json`, `[dependency-groups].loadtest` + `locustfile.py`, App Runner & ECS Fargate autoscaling + `SaleMode`, `RUNBOOK.md` Sale-Day Playbook) | ✅ Orchestrator re-verified: `97 passed` targeted + observability manifests (`5.80s`; `test_cached_catalog.py` unmodified), `318 passed, 2 deselected` full backend (`50.65s`), `tests/evals` `1 passed, 1 deselected` (`2.82s`), `uv lock --check` (`98` packages; `locust` isolated from `--dev` and `--no-dev`), `ruff check .`, `ruff format --check .` (`120` files + `locustfile.py`), `mypy src` (`71` files), `warm_cache --market eg --top 3` dry-run exit `0`; `T6.1`–`T6.3` manual checks preserved `[ ]` | `feat(scaling-ops): implement Feature 6.3 distributed single-flight, autoscaling, cache warming and load test` | Sensitive Areas (`infra/aws/app-runner/*.yaml`, `infra/aws/ecs-fargate/*`, `infra/aws/RUNBOOK.md`) — zero IAM/SG/wildcard/secret edits; note Windows full-suite runtime `50.65s` vs `< 30 s` Linux target |
