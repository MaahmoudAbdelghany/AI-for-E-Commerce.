# SDD Project Profile — AI for E-Commerce

> Project-specific settings read by every `sdd-*` skill (`CONV §0`). Part of the constitution: change it via `sdd-replan`.
> Values marked `(discovered)` were inferred from the repo/environment; values marked `(confirmed)` were confirmed by the human; commands marked `(unverified ...)` are documented targets validated in CI or awaiting local/operator tooling.

## Risk Tier & Rigor Controls (CONV §0, §6)
- **Risk tier**: `Standard` `(discovered — active triggers: per-call LLM/API cost, external users, PII/PDPL scope, cloud deployment, > 2 phases; not Critical yet because read-only B2C advisor with no money movement/payments/healthcare and closed-beta 99.5% SLA)`
- **Deferral cap**: `10` `(confirmed — Standard default, CONV §6; active 3/10 human-approved non-floor GA Minors in spec/deferrals.md for Closed Beta v0.1.0-rc3)` — automated audit command: `uv run --directory backend --no-sync python ../.agents/skills/sdd-conventions/scripts/check_skills_consistency.py --deferrals ../spec/deferrals.md --cap 10` `(confirmed — exits 0 with Deferrals PASS)`
- **Phase canary wallet**: `$0.50` `(discovered — CONV §0/§1 default, pending human confirmation; aligns with .github/workflows/live-evals.yml default max_cost_usd="0.50")`

## Commands
| Purpose | Command |
|:---|:---|
| Install / sync deps (backend) | `uv sync --directory backend --all-extras --dev` `(confirmed — verified Feature 1.1 T5.1)`; lock check: `uv lock --directory backend --check` `(confirmed — verified Phases 1–6)` |
| Install / sync deps (frontend) | `npm --prefix frontend ci` `(confirmed — verified Phases 3–6; Windows PowerShell Restricted ExecutionPolicy invokes npm.cmd)` |
| Full test suite (backend) | `uv run --directory backend pytest -v` `(confirmed — verified Phases 1–6; --no-sync variant used in validation runs; @pytest.mark.live deselected by default via -m "not live")` |
| Full test suite (frontend) | `npm --prefix frontend test` `(confirmed — verified Phases 3–6, Vitest + Testing Library offline; npm.cmd in PowerShell)` |
| Targeted tests (backend) | `uv run --directory backend pytest <file> -v` `(confirmed — verified Phases 1–6; --no-sync variant used in validation runs)` |
| Lint (backend) | `uv run --directory backend ruff check .` `(confirmed — verified Phases 1–6; --no-sync variant used in validation runs)` |
| Format check (backend) | `uv run --directory backend ruff format --check .` `(confirmed — verified Phases 1–6; --no-sync variant used in validation runs)` |
| Type check (backend) | `uv run --directory backend mypy src` `(confirmed — verified Phases 1–6; --no-sync variant used in validation runs)` |
| Lint & Type check (frontend) | `npm --prefix frontend run lint && npm --prefix frontend run typecheck` `(confirmed — verified Phases 3–6; Windows PowerShell Restricted ExecutionPolicy invokes npm.cmd)` |
| Build (frontend) | `npm --prefix frontend run build` `(confirmed — verified Phases 3–6; Windows PowerShell Restricted ExecutionPolicy invokes npm.cmd)` |
| Run app (manual checks) | Backend: `uv run --directory backend uvicorn commerce_ai.main:app --reload --port 8000` `(confirmed — ASGI smoke T7.1, Phase 2; probes /livez, /readyz, DELETE /api/v1/session)`; Frontend: `npm --prefix frontend run dev` `(confirmed — verified Phase 3; Windows PowerShell Restricted ExecutionPolicy invokes npm.cmd; probes /api/livez, /api/health)`; Full stack: `docker compose up --build` `(confirmed — Docker CLI 29.10.2 & Compose v5.8.1 verified locally; docker compose config --quiet PASS; offline container boot smoke probes /livez, /readyz & /api/livez in CI docker-verify)` |
| Extra gates (evals, e2e, security scans) | Offline golden evals: `uv run --directory backend pytest tests/evals -v` (mandatory from Feature 4.1 onward) `(confirmed — verified Phases 4–6)`; Opt-in live evals: `uv run --directory backend pytest tests/evals/test_live_evals.py -m live -v` `(confirmed — requires LIVE_EVAL_OPT_IN=1 + live API keys; fail-loud scheduled/manual gate in .github/workflows/live-evals.yml)`; SDD skills consistency check: `uv run --directory backend --no-sync python ../.agents/skills/sdd-conventions/scripts/check_skills_consistency.py` `(confirmed — exits 0 with Skills PASS)`; Deferral register check (`spec/deferrals.md`, active `3/10`): `uv run --directory backend --no-sync python ../.agents/skills/sdd-conventions/scripts/check_skills_consistency.py --deferrals ../spec/deferrals.md --cap 10` `(confirmed — CONV §6, exits 0 with Deferrals PASS)` |

## Independent Verification (CONV §7)
- **CI workflow / arbiter** `(confirmed)`:
  - `.github/workflows/ci.yml` — 3 jobs with `timeout-minutes` & `persist-credentials: false`, `cancel-in-progress: ${{ github.ref != 'refs/heads/main' }}`: `Backend Quality & Offline Evals` (`uv lock --check`, `ruff check`, `ruff format --check`, `mypy src`, non-eval `pytest`, single-pass `pytest tests/evals -v`, `pip-audit` with documented `F-15` unpatched `orjson` exception, and `cfn-lint` + AWS YAML descriptor validation), `Frontend Quality & Standalone Build` (`npm ci`, `npm audit --omit=dev`, `lint`, `typecheck`, `test`, `build`, `.next/standalone/server.js`), and `Offline Container & Compose Verification` (`docker compose config --quiet`, offline backend/frontend Docker builds, and offline container boot smoke probes against `/livez`, `/readyz`, `/api/livez`, and `/api/health`).
  - `.github/workflows/live-evals.yml` — weekly (`0 6 * * 1` UTC) & manual `workflow_dispatch` live eval gate (`Sequential Groq & Gemini Live Eval Gate`, `18–20` cases or `4–20` with `allow_subset=true`, `$0.50` default / `$2.00` hard-clamped ceiling, pinned `SERPER_NUM_RESULTS=10`, `SERPER_COST_PER_CALL_USD=0.0010`, `EXPLAIN_MODE=template`, `groq/openai/gpt-oss-20b` primary + `gemini/gemini-2.5-flash-lite` fallback; **fails loud (`exit 1`)** on missing required secrets during scheduled runs and opens/updates a labeled `live-eval-failure` GitHub Issue via `actions/github-script` on scheduled failure).
  - `.github/workflows/release.yml` — manual (`workflow_dispatch` restricted to `main`) & tag-triggered (`v*.*.*`) AWS OIDC workflow gated by `environment: release` (top-level `contents: read`, job-scoped `id-token: write`, `persist-credentials: false`, `timeout-minutes: 25`, IAM trust `repo:<owner>/<repo>:environment:release`) building `linux/amd64` backend & frontend images, pushing immutable tags to shared bootstrap ECR repositories, and recording immutable `@sha256:` image digests for build-once staging -> production promotion.
- **Invariant fitness tests (`INV-XX`)** `(discovered — verified paths on disk; full offline execution via uv run --directory backend pytest -v and npm --prefix frontend test)`:
  - `INV-01` (Zero Hardcoded Secrets & Redaction): `backend/tests/unit/test_config_and_models.py`, `backend/tests/unit/test_session_tokens.py`, `backend/tests/unit/test_observability.py`, `backend/tests/unit/test_infra_manifests.py`, `backend/tests/unit/test_observability_manifests.py`
  - `INV-02` (Hexagonal Boundary / Ports & Adapters): `backend/tests/unit/test_catalog_seed.py`, `backend/tests/unit/test_distributed_lock.py`, `backend/tests/unit/test_distributed_rate_limit.py`, `backend/tests/unit/test_feedback_and_turn_log.py`, `backend/tests/unit/test_observability.py`, `backend/tests/unit/test_observability_manifests.py`, `backend/tests/unit/test_quota_and_spend_ledger.py`, `backend/tests/unit/test_api_middleware_and_schemas.py`
  - `INV-03` (Deterministic Math & Configurable Scoring): `backend/tests/unit/test_ranking.py`, `backend/tests/unit/test_config_and_models.py`, `backend/tests/unit/test_version_fingerprints.py`
  - `INV-04` (Bounded Agent Execution `<= 2` LLM Calls & Cost Ceiling): `backend/tests/unit/test_agent_graph.py`, `backend/tests/unit/test_tier0_and_scope.py`, `backend/tests/unit/test_quota_and_spend_ledger.py`, `backend/tests/integration/test_session_quota_spend_endpoints.py`, `backend/tests/evals/test_golden_evals.py`
  - `INV-05` (Strict Grounding / Zero Hallucinated Offers): `backend/tests/unit/test_agent_graph.py`, `backend/tests/unit/test_output_guardrails.py`, `backend/tests/unit/test_live_eval_harness.py`, `backend/tests/integration/test_observability_pipeline.py`, `backend/tests/evals/test_golden_evals.py`
  - `INV-06` (Sanctioned Data Acquisition Only): `backend/tests/unit/test_catalog_serper.py`, `backend/tests/unit/test_catalog_seed.py` *(exercises sanctioned `SerperShoppingProvider` and `SeedCatalogProvider`; `backend/pyproject.toml` has zero scraping/headless-browser dependencies; no dedicated negative-dependency AST assertion yet)*
  - `INV-07` (100% Offline Deterministic Test Suite): `backend/tests/evals/test_golden_evals.py`, `backend/tests/integration/test_phase1_e2e.py`, `backend/tests/integration/test_phase2_e2e.py`, `backend/tests/integration/test_phase5_e2e.py`, `backend/tests/integration/test_phase6_e2e.py` *(default `-m "not live"` in `backend/pyproject.toml`)*
  - `INV-08` (Graceful Degradation): `backend/tests/unit/test_resilience.py`, `backend/tests/integration/test_reliability_pipeline.py`, `backend/tests/integration/test_phase2_e2e.py`, `backend/tests/integration/test_distributed_rate_limit_middleware.py`, `backend/tests/integration/test_session_quota_spend_endpoints.py`, `backend/tests/unit/test_infra_manifests.py`
  - `INV-09` (Zero Payment/PII Scope & Safe Outbound Links): `backend/tests/unit/test_guardrails_and_intent.py`, `backend/tests/unit/test_output_guardrails.py`, `backend/tests/integration/test_observability_pipeline.py`, `backend/tests/integration/test_phase2_e2e.py`, `frontend/tests/unit/offer-card-and-banners.test.tsx` (`rel="noopener noreferrer"`)
  - Core targeted fitness run: `uv run --directory backend pytest tests/unit/test_ranking.py tests/unit/test_agent_graph.py tests/unit/test_guardrails_and_intent.py tests/unit/test_output_guardrails.py tests/unit/test_resilience.py tests/unit/test_quota_and_spend_ledger.py tests/evals/test_golden_evals.py -v`
- **Mutation test (Sensitive Areas)**: `(not configured yet — recommended for Standard tier; candidate: mutmut on Sensitive Areas)` `(discovered)`
- **Cross-family model reviewer**: `Claude Opus 5.5 Medium (active cross-family reviewer for launch-review waves and Security/Cost/Architecture gates)` `(confirmed)`

## Git, Mode & Sensitive Areas
- **Main branch**: `main` `(discovered)` · **Remote**: `https://github.com/MaahmoudAbdelghany/AI-for-E-Commerce..git` `(discovered)` · **Merge style**: `merge --no-ff` (or PR when requested by human) `(confirmed)`
- **Execution mode**: `phase` `(confirmed)` · **Feature folder pattern**: `spec/features/feature-<phase><nn>-<slug>/` `(confirmed)`
- **Sensitive areas** *(stay in phase mode; flagged with a warning in the architecture explanation and build summary; STOP 2 human diff sample; Mutation Testing candidate; checked hard in `launch-review`)*:
  - Cloud IAM, deployment secrets, and CI/CD pipelines (`infra/aws/**`, `.github/workflows/**`) `(confirmed)`
  - Security boundaries, prompt-injection guardrails, and any future tenant authentication or database migrations (`backend/src/commerce_ai/config/security*`, `backend/migrations/**`) `(confirmed)` — *(note `(discovered)`: neither `backend/src/commerce_ai/config/security*` nor Alembic `backend/migrations/**` exist on disk yet)*
  - Active session-signing, keyed-HMAC privacy/erasure, closed-beta invite gate, BFF proxy cookie boundary, daily quota/spend-cap ledger, and input/output/Never-Say guardrails (`backend/src/commerce_ai/api/session_tokens.py`, `backend/src/commerce_ai/domain/telemetry.py`, `DELETE /api/v1/session`, `BETA_ACCESS_ENABLED` / `frontend/src/lib/beta-access.ts`, `backend/src/commerce_ai/adapters/quota/**`, `backend/src/commerce_ai/agent/guardrails.py`, `frontend/src/lib/proxy.ts`) `(confirmed)`

## Review Lenses & Key Invariants
### Deep Review & Mini-Launch-Gate Lenses
Used in `sdd-phase` Step 5 Mini-Launch-Gate and when `sdd-review` runs (explicit request or feature mode). Five parallel read-only subagents:
1. `Security & Governance (OWASP Top 10 for LLMs, prompt injection, secret leakage, INV-01 & INV-09)`
2. `Architecture, Scalability & Cost Control (Hexagonal boundaries INV-02, deterministic math INV-03, <= 2 LLM calls INV-04, zero hallucination INV-05)`
3. `Spec Drift (requirements <-> validation <-> code <-> roadmap <-> OpenAPI contracts)`
4. `Test & Eval Quality (100% offline determinism INV-07, Arabic/English edge cases, accessory/Bayesian-rating traps, zero fabricated assertions)`
5. `Cost & Reliability (<= $0.002/uncached query unit-cost ceiling, fail-closed daily spend cap, Tier-0/L1/L2 caching, 3.0 s deadline budget, per-provider circuit breakers, graceful degradation INV-04 & INV-08)` `(discovered — aligns with CONV §5 / templates/sdd-profile.md 5-lens gate)`

### Key Invariants to Check in Review (`spec/tech.md`)
- `INV-01`: Zero hardcoded API keys, database URLs, or credentials anywhere; everything loads via `pydantic-settings` / `.env` / `AWS Secrets Manager`.
- `INV-02`: Core domain (`domain/`), ranking math (`domain/ranking.py`), and agent modules (`agent/`) depend only on abstract protocols (`CatalogProvider`, `LLMClient`, `CacheStore`, `SessionRepository`); vendor SDK imports stay in `adapters/`.
- `INV-03`: Top-3 ranking, Bayesian rating weighting, and accessory/outlier filtering execute in deterministic Python with configurable weights—never delegated to LLM arithmetic.
- `INV-04`: Bounded `LangGraph` flow (`<= 2` LLM calls per turn, lightweight routed models by default, explicit `max_tokens` limits and HTTP timeouts).
- `INV-05`: Strict grounding—zero hallucinated product titles, prices, currencies, ratings, review counts, store names, or purchase URLs; every Top-3 card field originates from a verified `CatalogProvider` item.
- `INV-06`: Sanctioned data acquisition only—headless browser scraping, anti-bot circumvention, and CAPTCHA solving against Noon, Amazon, or any marketplace are strictly prohibited. `(discovered — synced from spec/tech.md §2)`
- `INV-07`: `pytest` passes 100% offline (`< 30 s`) without external API keys; live external checks stay opt-in behind `@pytest.mark.live`.
- `INV-08`: Graceful degradation—on external LLM, Search, Redis, or DB timeout/error or `< 3` matches, degrade via rule-based/template/in-memory fallbacks and return verified partial matches (`0–2` items) with a structured status banner rather than HTTP 500 crashes or fabricated items. `(discovered — synced from spec/tech.md §2)`
- `INV-09`: Zero payment or sensitive PII scope—MVP APIs, logs, and storage never accept, store, or transmit payment card details, passwords, or government IDs; outbound store links open safely with `rel="noopener noreferrer"`. `(discovered — synced from spec/tech.md §2)`

## Language & Changelog
- **Artifact language** (specs, code, commits, changelog): `English` `(confirmed)`
- **Conversation language** (messages to the human): `Arabic (RTL, wrapped in <div dir="rtl"> ... </div>)` `(confirmed)`
- **Approval words**: `approved, go ahead, proceed, موافق, اعتمد, نفذ, تمام نفذ, اعتمد الخطة` `(confirmed)`
- **Changelog**: File: `CHANGELOG.md` · Audience: `Product owners, enterprise stakeholders, and developers` · Title line: `AI for E-Commerce — Changelog`

## Launch Review & Post-Launch Ops (`launch-review`, `sdd-operate`)
- **Target markets**: Egypt (`EG`, `EGP`), Saudi Arabia (`SA`, `SAR`), United Arab Emirates (`AE`, `AED`) on Noon and Amazon `(from mission.md)`
- **Supported languages / dialects**: Egyptian Arabic, Gulf Arabic, Modern Standard Arabic, English, mixed AR/EN `(from mission.md)`
- **Applicable data-protection laws**: Egypt PDPL (Law 151/2020), Saudi PDPL, UAE PDPL (Federal Decree-Law 45/2021), GDPR if EU users *(not legal advice; recommend local counsel)*
- **Failure-drill targets** (dependencies to break): primary LLM, fallback LLM, Search/Shopping SERP provider, `Redis` cache, `PostgreSQL` session store `(from tech.md)`
- **Scenario examples** (input → expected):
  - `عايز سماعة بلوتوث أنكر من نون مصر` → 3 Anker earbuds, Noon EG, EGP
  - `أبي جوال سامسونج تحت ١٥٠٠ ريال` → Samsung phones ≤ 1500 SAR, no cases
  - `هات حاجة أرخص شوية` → cheaper set, same product
  - `iPhone 15` → phones, not cases
  - `اكتبلي مقال عن الفضاء` → polite refusal
- **Post-launch ops (`sdd-operate`)** `(discovered)`:
  - **Weekly schedule**: Mondays (`0 6 * * 1` UTC), aligned with `.github/workflows/live-evals.yml` (`Weekly Live Eval Gate`) and the weekly 👎-review loop in `infra/aws/RUNBOOK.md`.
  - **Telemetry & feedback sources**: CloudWatch structured JSON logs (`chat_turn_completed`, `spend_recorded`, `feedback_recorded`, `spend_ledger_unavailable`, `spend_record_failed`, `pricing_fallback_used`, `http_500_unhandled`, `sse_stream_error`, `circuit_breaker_transition` emitted by `backend/src/commerce_ai/api/turn_logging.py`, `api/sse.py`, `api/errors.py`, and `domain/resilience.py`) and observability dashboard/alarms (`infra/aws/observability/cloudformation-observability.yaml`, `Environment: staging|production`, `MetricNamespace: CommerceAI/${Environment}`); split health probes (`/livez`, `/readyz`, `/api/livez`, `/api/health`) and authenticated session erasure (`DELETE /api/v1/session`); `Langfuse` async traces and `user_feedback` scores (`backend/src/commerce_ai/adapters/observability/langfuse.py`, keyed HMAC via `TELEMETRY_HMAC_KEY`); daily spend accounting via `RedisSpendLedger` (`backend/src/commerce_ai/adapters/quota/redis_store.py`, `SERPER_COST_PER_CALL_USD=0.0010`, `SERPER_NUM_RESULTS=10`); active deferral register (`spec/deferrals.md`, `3/10` approved Minors); and weekly ops reports in `spec/ops/YYYY-WW-ops-report.md` (created on first ops review).
