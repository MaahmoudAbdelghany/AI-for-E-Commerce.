# Phase Overview: Phase 4 — LLMOps Observability, Evaluation Gate, Containers & AWS Deployment

- **Phase branch**: `phase/4-llmops-evals-and-aws-deployment`
- **Roadmap section**: `spec/roadmap.md` → Phase 4
- **Execution mode**: Hybrid — **Feature 4.1** first on the phase branch, followed by **Feature 4.2** in dedicated **Feature mode** (`sdd-feature-spec` → Gate 1 → `sdd-implement` → `sdd-review` with mandatory 4-lens deep review → Gate 2) because Feature 4.2 touches `spec/sdd-profile.md` Sensitive Areas (`infra/aws/**`, `.github/workflows/**`)
- **Status**: Validated & Committed (Ready to Merge)

---

## 1. Phase Goal & Why

Phase 4 completes the production-readiness pillars of the **AI for E-Commerce MVP** ([`spec/mission.md`](../../mission.md)):

1. **Measurable Cost, Latency & Safety Governance (Feature 4.1)**: Instrument the FastAPI + LangGraph shopping assistant with a hexagonal `TelemetryTracer` port, lightweight `httpx` `Langfuse` ingestion adapter (with graceful `NoOpTracer` default), structured `structlog` JSON logging with `request_id` correlation and secret redaction, deterministic post-LLM output prose guardrails (`ChatResponse.reply` & `clarification_question`), and an automated offline golden Arabic/English evaluation suite (`backend/tests/evals/`) proving `>= 90%` quality, `0%` hallucination, `<= 2` LLM calls, and `<= $0.002` uncached unit cost.
2. **Reproducible Packaging, CI/CD & Cloud Deployment (Feature 4.2 — Dedicated Feature Mode)**: Package backend and frontend in hardened non-root multi-stage Docker images + `docker-compose.yml` (`PostgreSQL 16` + `Redis 7`), add a Redis-backed distributed sliding-window rate limiter with in-memory fallback (`INV-08`), automate lint/type/test/eval/build/Docker gates in `.github/workflows/ci.yml`, and ship declarative `AWS App Runner` (`eu-central-1`) + `AWS ECS Fargate` (`me-central-1` with ALB & `AWS WAF`) deployment templates and handover runbook under `infra/aws/`.

---

## 2. Features in This Phase

| Order | Roadmap ID | Folder | Mode & Gate Scope | Size | Status | Depends on |
|:---|:---|:---|:---|:---|:---|:---|
| 1 | **Feature 4.1** | [`spec/features/feature-401-observability-guardrails-and-evals/`](../../features/feature-401-observability-guardrails-and-evals/) | Phase 4 Gate 1 → Implement → Validate → Local Commit | Medium (5 groups) | ✅ Done | Phases 1–3 (`main` at `8ad0a66`) |
| 2 | **Feature 4.2** | [`spec/features/feature-402-containers-ci-distributed-rate-limit-and-aws/`](../../features/feature-402-containers-ci-distributed-rate-limit-and-aws/) | Dedicated **Feature Mode** (`sdd-feature-spec` → Gate 1 → `sdd-implement` → `sdd-review` + mandatory 4-lens deep review → Gate 2) | Medium (5 groups) | ✅ Done | Feature 4.1 |

### Scope & Backlog Decisions Made During the Phase 4 Interview
- **Split execution for Sensitive Areas**: Per `spec/sdd-profile.md`, `infra/aws/**` and `.github/workflows/**` are Sensitive Areas. The human approved executing **Feature 4.1** first, then running **Feature 4.2** under dedicated **Feature mode** with its own Gate 1, Gate 2, and mandatory 4-lens deep review before any push or merge.
- **Open Phase 2 backlog folded cleanly** ([`spec/backlog/2026-11-15-phase2-post-llm-and-distributed-rate-limit-followups.md`](../../backlog/2026-11-15-phase2-post-llm-and-distributed-rate-limit-followups.md)):
  - Post-LLM output prose validation on `ChatResponse.reply` and `clarification_question` → scheduled into **Feature 4.1**.
  - Redis-backed distributed sliding-window rate limiting + `AWS WAF` edge rate rule → scheduled into **Feature 4.2**.
- **Clean-slate handling**: Removed stray temporary SQLite WAL/SHM artifacts where unlocked; pre-existing local modifications under `.agents/skills/` remain untouched and excluded from all Phase 4 commits.

---

## 3. Shared Decisions (apply to all Phase 4 features)

| # | Decision | Source | Rationale |
|:---|:---|:---|:---|
| P1 | **Hybrid execution**: ship Feature 4.1 first, then execute Feature 4.2 in strict Feature mode with mandatory 4-lens deep review before push/merge | Human interview (Q2) + `spec/sdd-profile.md` Sensitive Areas | Keeps sensitive CI/CD and AWS IAM/deployment changes under isolated human-reviewed gates while delivering observability and evals cleanly first. |
| P2 | **Fold both Phase 2 backlog items into Phase 4**: post-LLM output prose guardrails in Feature 4.1; Redis distributed sliding-window rate limiter + AWS WAF in Feature 4.2 | Human interview (Q3) + Phase 2 backlog + Phase 3 retrospective | Closes all remaining security and multi-container production hardening debt before MVP handover. |
| P3 | **Hexagonal observability via `TelemetryTracer` port + lightweight `httpx` Langfuse Ingestion adapter + `NoOpTracer` + `structlog` JSON logging** | Human interview (Q4) + `spec/tech.md` (`INV-02`, `INV-07`, `INV-08`) | Mirrors Phase 2's zero-bloat `httpx` adapter design (avoiding heavy SDK transitive conflicts), guarantees strict `mypy` typing, offline `MockTransport` testability, and zero-error degradation when keys are absent. |
| P4 | **Zero breaking changes to Phase 2/3 public REST contracts** (`ChatResponse`, `TurnTelemetry`, `SearchResponse`, `MarketsResponse`, `HealthResponse`) | Human interview (Q5) | Keeps Phase 3's Next.js `frontend/` and all 40 frontend tests 100% intact with zero frontend edits in Feature 4.1; token counts and USD unit cost live in `TelemetryTracer` spans and structured JSON logs. |
| P5 | **Three-part deterministic post-LLM output prose guardrail** on `ChatResponse.reply` (Call #2) and `clarification_question` (Call #1 `CLARIFY`): unverified external URLs, prompt/secret leakage markers, and ungrounded currency-tagged price claims (whitelisting verified offer prices & active `max_budget`), with immediate fallback to `templates.py` | Human interview (Q6) + `INV-01`, `INV-05`, `INV-08` | Defense-in-depth on generated prose without risking false positives on legitimate budget references or natural integer rounding. |
| P6 | **30–36 case curated golden evaluation suite (`backend/tests/evals/`)** covering EG/SA/AE Egyptian, Gulf, MSA Arabic, English, mixed AR/EN, multi-turn refinement/compare, anti-accessory traps, 1-review 5-star traps, PII/injection refusal, and post-LLM hallucination probes — `>= 90%` aggregate pass rate, `0%` hallucination, `<= 2` LLM calls, `<= $0.002` estimated unit cost, 100% offline in `pytest tests/evals -v` + optional opt-in `@pytest.mark.live` eval harness | Human interview (Q7) + `spec/mission.md` §6 + `INV-04`, `INV-05`, `INV-07` | Automates MVP quality and cost gates in CI without paid keys while letting engineers optionally benchmark real cloud models on demand. |
| P7 | **Offline-first validation with optional manual live smoke & CI Docker verification**: Feature 4.1 is gated on 100% offline automated checks + optional manual Langfuse/LLM smoke commands; Feature 4.2 accounts for no local Windows Docker CLI via static/schema checks + CI `docker build` + manual `docker compose up --build` checklist | Human interview (Q8) + `INV-07` | Guarantees reproducible verification on this host and in GitHub Actions without fabricating unavailable checks. |
| P8 | **Dual AWS production deployment topology in Feature 4.2 (`infra/aws/`)**: `AWS App Runner` templates (`eu-central-1` Frankfurt) for lowest-cost MVP + `AWS ECS Fargate` with ALB & `AWS WAF` (`me-central-1` UAE) for enterprise MENA deployments, backed by `AWS Secrets Manager` | Human interview (Q9) + `spec/tech.md` §5 + ADR-05 | Balances rapid low-cost serverless MVP launch with regional MENA enterprise VPC/WAF readiness. |

---

## 4. Cross-Feature Architecture & Data Flow

```mermaid
flowchart LR
    subgraph Feature401["Feature 4.1 — Observability, Guardrails & Evals"]
        API["FastAPI Routes + RequestIDMiddleware"] -->|"request_id contextvar"| SLOG["structlog JSON Logger (secret-scrubbed)"]
        API -->|"trace turn / direct search"| TPORT["TelemetryTracer Port (domain/ports.py)"]
        WF["LangGraph Workflow + Intent"] -->|"post-LLM Call #1/#2 prose"| PGUARD["validate_llm_output_prose (agent/guardrails.py)"]
        PGUARD -->|"violation -> fallback"| TPL["templates.py"]
        WF -->|"LLM spans + token/USD cost"| TPORT
        TPORT -->|"keys configured"| LF["LangfuseTracer (httpx /api/public/ingestion)"]
        TPORT -->|"default / offline"| NOOP["NoOpTracer"]
        EVALS["backend/tests/evals/ (30-36 golden cases)"] -->|"100% offline gate"| WF
    end

    subgraph Feature402["Feature 4.2 — Containers, CI, Redis Rate Limit & AWS (Next — Feature Mode)"]
        REDIS["Redis Sliding-Window Rate Limiter + In-Memory Fallback"] -.->|"middleware.py"| API
        DOCKER["Multi-stage Backend/Frontend Dockerfiles + docker-compose.yml"] -.->|"runs"| API
        CI[".github/workflows/ci.yml"] -.->|"runs pytest, evals, lint, mypy, frontend, docker build"| EVALS
        AWS["infra/aws/ (App Runner eu-central-1 + ECS Fargate/WAF me-central-1)"] -.->|"deploys"| DOCKER
    end
```

### Shared Interfaces & Disjoint File Partition
- **Feature 4.1 owns**:
  - `backend/pyproject.toml`, `backend/uv.lock`, `backend/.env.example`
  - `backend/src/commerce_ai/config/settings.py` (Langfuse/observability settings + redaction)
  - `backend/src/commerce_ai/domain/models.py` (internal trace/cost models — zero breaking changes to existing API schemas)
  - `backend/src/commerce_ai/domain/ports.py` (`TelemetryTracer` protocol)
  - `backend/src/commerce_ai/adapters/observability/**` (`__init__.py`, `pricing.py`, `logging.py`, `noop.py`, `langfuse.py`, `factory.py`)
  - `backend/src/commerce_ai/agent/guardrails.py`, `intent.py`, `graph.py` (post-LLM output prose validation + tracer span/cost emission)
  - `backend/src/commerce_ai/api/errors.py`, `middleware.py`, `dependencies.py`, `routes.py`, `backend/src/commerce_ai/main.py` (request-ID structured logging context, Langfuse key scrubbing, tracer lifespan wiring & `/api/v1/chat` + `/api/v1/search` trace emission)
  - `backend/tests/unit/test_observability.py`, `backend/tests/unit/test_output_guardrails.py`, `backend/tests/integration/test_observability_pipeline.py`, `backend/tests/evals/**`
- **Feature 4.2 owns (deferred to dedicated Feature mode)**:
  - `backend/src/commerce_ai/api/middleware.py` (Redis distributed sliding-window rate limiter upgrade — only after Feature 4.1 commits)
  - `frontend/next.config.ts` (`output: "standalone"` for Docker runtime image)
  - `infra/docker/**`, `infra/aws/**`, `docker-compose.yml`, `.dockerignore`, `.github/workflows/ci.yml`
  - Feature 4.2 unit/static validation tests for distributed rate limiter and infra manifests

### Phase-Wide Invariants (`spec/tech.md`)
- **`INV-01`**: Zero hardcoded secrets; `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` use `SecretStr`, are redacted in `safe_summary()` / `scrub_error_text()` / structured logs, and never leak in error responses or container layers.
- **`INV-02`**: `domain/` and `agent/` depend strictly on `TelemetryTracer` protocol (`domain/ports.py`); `httpx` Langfuse ingestion and `structlog` setup live exclusively in `adapters/observability/`.
- **`INV-03`**: Cost calculation and ranking remain deterministic Python (`Decimal`/exact arithmetic for cost accounting, pure Python ranking).
- **`INV-04`**: Workflow remains strictly bounded to `<= 2` LLM calls per turn, verified across every case in `backend/tests/evals/`.
- **`INV-05`**: Zero hallucinated offers, prices, ratings, or store URLs — reinforced by deterministic post-LLM prose guardrails and golden eval assertions.
- **`INV-07`**: `uv run --directory backend pytest -v` and `uv run --directory backend pytest tests/evals -v` pass 100% offline with zero external API keys.
- **`INV-08`**: Langfuse outages, timeouts, or missing credentials degrade silently without failing or delaying user-facing API responses beyond bounded timeouts.
- **`INV-09`**: Structured logs and Langfuse trace payloads never record raw payment cards, passwords, or government IDs from `REFUSED` turns.

---

## 5. Phase-Level Integration Validation

*(Verified across Feature 4.1 now, and completed across Feature 4.1 + Feature 4.2 prior to Phase 4 merge)*

- [x] **PI.1** — End-to-end observability, post-LLM guardrail, and golden evaluation verification across FastAPI (`/api/v1/chat`, `/api/v1/search`), LangGraph, `LangfuseTracer` (`httpx.MockTransport`), and `structlog` JSON output → *Observed*: `tests/integration/test_observability_pipeline.py` (`5 passed`) + `T7.1` local ASGI smoke (`12` valid JSON stdout log lines matching `X-Request-ID`, `pii_leaked=False`, deterministic cost `<= $0.0008090 <= $0.002`, template fallback on adversarial LLM prose).
- [x] **PI.2** — Full suites (`100%` offline deterministic):
  - `uv run --directory backend pytest -v` → *Observed*: `178 passed, 2 deselected, 1 warning in 32.18s` (`@pytest.mark.live` deselected).
  - `npm --prefix frontend test` *(regression verifying zero Phase 3 breakage)* → *Observed*: `npm.cmd --prefix frontend test` → `Test Files 7 passed (7)`, `Tests 40 passed (40)` in `15.27s`.
- [x] **PI.3** — Lint, format, type, and lockfile checks:
  - `uv lock --directory backend --check` → *Observed*: `Resolved 71 packages in 2ms` (exit `0`).
  - `uv run --directory backend ruff check .` → *Observed*: `All checks passed!` (exit `0`).
  - `uv run --directory backend ruff format --check .` → *Observed*: `75 files already formatted` (exit `0`).
  - `uv run --directory backend mypy src` → *Observed*: `Success: no issues found in 49 source files` (exit `0`).
- [x] **PI.4** — Mandatory Extra Gate (`spec/sdd-profile.md` from Feature 4.1 onward):
  - `uv run --directory backend pytest tests/evals -v` → *Observed*: `1 passed, 1 deselected, 1 warning in 2.29s` (`32/32` golden cases passed = `100%` pass rate, `0.0000` hallucination, `100%` anti-accessory & safety compliance, `max_llm_calls=2`, `max_estimated_unit_cost_usd=$0.0008090`, `mean=$0.00055984375`).
- [x] **PI.5** *(completed in Feature 4.2 Feature mode)* — Redis distributed rate-limiter integration (`fakeredis` + circuit-breaker fallback + startup recovery), static/schema/security validation of Dockerfiles, `docker-compose.yml`, `.github/workflows/ci.yml`, and `infra/aws/**` templates → *Observed*: `39 passed` targeted (`31` manifest/security/negative tests + `8` distributed rate-limit unit/integration tests), `217 passed, 2 deselected` full backend (`24.56s`), `40 passed` frontend (`15.28s`), `next build` with `.next/standalone/server.js`, `T7.1` ASGI smoke green, and 4-lens deep review resolved (`5 High` + `10 Medium` fixed and re-validated).

---

## 6. Risks & Stop Conditions

| Risk | Mitigation |
|:---|:---|
| Langfuse HTTP telemetry latency or outage degrading `/api/v1/chat` P95 latency (`INV-08`) | Enforce strict bounded HTTP timeout (e.g., `1.5s`), catch all transport/HTTP errors cleanly in `LangfuseTracer`, swallow without raising, and default to `NoOpTracer` when keys are unset. |
| False positives in post-LLM currency-tagged price checks rejecting valid natural Arabic/English replies | Restrict price verification strictly to explicit currency-tagged monetary amounts (e.g., `EGP`/`SAR`/`AED`/`جنيه`/`ريال`/`درهم`), whitelist verified offer prices (exact & rounded integer) plus active `max_budget`, and test extensively on natural AR/EN fixtures. |
| Raw PII from `REFUSED` user turns leaking into structured logs or Langfuse traces (`INV-09`) | Redact `raw_message` / replace input payload with `"[REDACTED_REFUSED_INPUT]"` in trace and log emission whenever `guard_allowed=False` (`status == REFUSED`), and run secret scrubbing across all emitted attributes. |
| Accidental staging of pre-existing `.agents/skills/` edits or SQLite WAL files | Always stage explicit Phase 4 paths during commits (never `git add -A`) and inspect `git diff --cached --stat` before committing. |
| Sensitive Area boundary breach during Feature 4.1 | Feature 4.1 MUST NOT create or modify `infra/aws/**`, `.github/workflows/**`, `backend/src/commerce_ai/config/security*`, or `backend/migrations/**`. |

Stop and ask the human if: a feature stays red after 2 fix attempts, or a fix needs a change to intent, scope, or a `tech.md` invariant.

---

## 7. Execution Log (filled by the orchestrator)

| Feature | Subagent result | Validation | Local commit | Notes |
|:---|:---|:---|:---|:---|
| Feature 4.1 | ✅ Implemented (`b3d4bb28`) & verified independently by orchestrator | ✅ `14 passed` targeted (`3.69s`), `tests/evals` `32/32` (`100%` pass, `0.0000` hallucination, `$0.0008090` max unit cost, `2.29s`), `178 passed, 2 deselected` full backend (`32.18s`), `40 passed` frontend (`15.27s`), `uv lock --check`, `ruff`, `mypy src` (`49` files), `T7.1` ASGI smoke (`12` JSON log lines, `pii_leaked=False`) | `feat(observability): implement Feature 4.1 LLMOps tracing, guardrails, and golden evals` | Hexagonal `TelemetryTracer` port + `NoOpTracer` + async `httpx` `LangfuseTracer`, `Decimal` pricing, secret-scrubbed `structlog` JSON logs, 3-part post-LLM output prose guardrails (`CLARIFY` & `reply`), 32-case offline golden eval gate + `@pytest.mark.live` subset; `T6.1` optional manual live smoke preserved `[ ]` |
| Feature 4.2 | ✅ Implemented via `/swarm` (`ratelimit`, `containers`, `ci-aws`, `verifier`) + 4-lens deep review (`review-security`, `review-arch`, `review-spec`, `review-tests`) | ✅ `39 passed` targeted (`14.37s`), `tests/evals` `32/32` (`2.26s`), `217 passed, 2 deselected` full backend (`24.56s`), `40 passed` frontend (`15.28s`), `uv lock --check`, `ruff`, `mypy src` (`52` files), `next build` (`.next/standalone/server.js`), `T7.1` ASGI smoke green; `T6.1` manual Docker/AWS check preserved `[ ]` | `feat(infra): implement Feature 4.2 distributed rate limit, Docker, CI, and AWS templates` | Sensitive Areas (`infra/aws/**`, `.github/workflows/**`); all 5 High & 10 Medium 4-lens deep-review findings fixed & re-verified; Gate 2 approved |
