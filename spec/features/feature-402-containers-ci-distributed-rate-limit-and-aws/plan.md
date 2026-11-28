# Plan: Feature 4.2 — Containers, CI Pipeline, Distributed Redis Rate Limiter & AWS Deployment

- **Roadmap ID**: Feature 4.2
- **Folder**: `spec/features/feature-402-containers-ci-distributed-rate-limit-and-aws/`
- **Phase branch**: `phase/4-llmops-evals-and-aws-deployment`
- **Execution Mode**: Dedicated **Feature Mode** (`sdd-feature-spec` → Gate 1 → `sdd-implement` → `sdd-review` with mandatory 4-lens deep review → Gate 2) — touches `spec/sdd-profile.md` Sensitive Areas (`infra/aws/**`, `.github/workflows/**`)
- **Size**: Medium (5 execution groups across hexagonal Redis distributed rate limiter, multi-stage Docker/Compose packaging, GitHub Actions CI, dual AWS declarative templates & runbook, and static/manifest verification tests)
- **Status**: Committed

---

## 1. Objective & Why

Complete the final MVP production-readiness milestone of **AI for E-Commerce** ([`spec/mission.md`](../../mission.md) §4–§5, [`spec/roadmap.md`](../../roadmap.md) Phase 4 — Feature 4.2, [`spec/phases/phase-4-llmops-evals-and-aws-deployment/phase-overview.md`](../../phases/phase-4-llmops-evals-and-aws-deployment/phase-overview.md), and folded Phase 2 backlog [`2026-11-15-phase2-post-llm-and-distributed-rate-limit-followups.md`](../../backlog/2026-11-15-phase2-post-llm-and-distributed-rate-limit-followups.md)):

1. **Multi-Container Cost & Abuse Protection (`INV-04`, `INV-08`)**: Upgrade the per-client sliding-window rate limiter from process-local memory to a Redis-backed distributed sliding window when `REDIS_URL` is configured, ensuring `N` horizontally scaled containers enforce a single global per-client RPM ceiling while degrading gracefully to in-memory limiting during Redis outages.
2. **Reproducible Hardened Packaging**: Ship non-root multi-stage `backend` and `frontend` Docker images and a zero-key local `docker-compose.yml` (`PostgreSQL 16` + `Redis 7` + `backend` + `frontend`) enabling one-command full-stack demos and on-premise enterprise portability (`ADR-05`).
3. **Automated Quality & Evaluation CI Gate (`.github/workflows/ci.yml`)**: Enforce backend linting, strict typing, offline unit/integration tests, mandatory golden AI evaluations (`pytest tests/evals -v`), frontend lint/typecheck/tests/production build, and offline Docker build checks on every push and pull request with least-privilege workflow permissions.
4. **Dual AWS Production Deployment & Handover (`infra/aws/`)**: Provide native, auditable AWS declarative templates for both lowest-cost MVP serverless containers (`AWS App Runner` in `eu-central-1`) and enterprise MENA regional VPC deployments (`AWS ECS Fargate` + `ALB` + `AWS WAFv2` edge rate limiting in `me-central-1`), backed by `AWS Secrets Manager` and an operator handover runbook (`RUNBOOK.md`).

---

## 2. Scope

### In scope
- **Hexagonal Rate-Limiter Port & Distributed Redis Adapter**:
  - Abstract `RateLimiter` protocol in `backend/src/commerce_ai/domain/ports.py` (`INV-02`).
  - New adapter package `backend/src/commerce_ai/adapters/ratelimit/` (`__init__.py`, `redis_limiter.py`, `factory.py`) implementing `RedisSlidingWindowRateLimiter` using atomic Redis Sorted Set (`ZSET`) `WATCH`/`MULTI`/`EXEC` transactions (bounded `WatchError` retries), returning `(allowed, retry_after_seconds)` with automatic TTL expiry (`PEXPIRE`), credential-scrubbed diagnostics (`INV-01`), and a bounded circuit-breaker cooldown (default `30.0s`) that falls back seamlessly to in-memory `SlidingWindowRateLimiter` on Redis errors/timeouts (`INV-08`).
  - Refactor `SlidingWindowRateLimitMiddleware` (`backend/src/commerce_ai/api/middleware.py`) to resolve `app.state.rate_limiter` when present while keeping direct constructor behavior backward-compatible for all existing Phase 2 tests.
  - Wire async Redis rate-limiter initialization and clean shutdown (`aclose`) into `backend/src/commerce_ai/main.py` `_lifespan`, emitting structured `structlog` JSON status events without modifying public REST schemas (`HealthResponse` unchanged).
  - Add typed configuration settings in `backend/src/commerce_ai/config/settings.py` (`rate_limit_key_prefix`, `rate_limit_redis_cooldown_seconds`) and document `RATE_LIMIT_RPM`, `TRUSTED_PROXY_CIDRS`, and rate-limit settings in `backend/.env.example`.
  - Add explicit `pyyaml` dev dependency in `backend/pyproject.toml` and refresh `backend/uv.lock` so manifest validation tests never rely on transitive dependencies.
- **Multi-Stage Dockerfiles, Next.js Standalone Mode & Local Compose Stack**:
  - Enable `output: "standalone"` in `frontend/next.config.ts` while preserving existing security headers, React strict mode, and Windows webpack canonicalization.
  - Create root `.dockerignore` excluding secrets, `.git`, local virtualenvs, SQLite artifacts, `node_modules`, `.next`, and spec/agent folders.
  - Create `infra/docker/backend.Dockerfile` (multi-stage Python `3.11-slim` + `uv --frozen --no-dev`, non-root user, port `8000`, `/health` `HEALTHCHECK`, `uvicorn --no-proxy-headers` so `TRUSTED_PROXY_CIDRS` in `middleware.py` is the single proxy-trust boundary).
  - Create `infra/docker/frontend.Dockerfile` (multi-stage Node `24-alpine` producing minimal `.next/standalone` runtime image, non-root user, port `3000`, `/` liveness `HEALTHCHECK` avoiding cascading restarts on backend rollouts per `INV-08`, runtime `BACKEND_API_URL` resolution with zero build-time URL baking).
  - Create root `docker-compose.yml` orchestrating `postgres:16-alpine`, `redis:7-alpine`, `backend`, and `frontend` with `service_healthy` dependencies, named Postgres volume, zero-key offline demo defaults (`CATALOG_MODE=auto`, `LLM_MODE=auto`, `OBSERVABILITY_MODE=auto`), optional `.env` overrides, and zero hardcoded external API keys.
- **Hardened GitHub Actions CI Pipeline**:
  - Create `.github/workflows/ci.yml` with `permissions: contents: read`, concurrency cancellation, `backend-quality` (lock check, `ruff`, `mypy src`, `pytest -v`, mandatory `pytest tests/evals -v`), `frontend-quality` (`npm ci`, `lint`, `typecheck`, `test`, `build`), and `docker-verify` (`docker compose config` + building both Dockerfiles offline).
- **Dual AWS Deployment Templates & Handover Runbook (`infra/aws/`)**:
  - **Topology A (`eu-central-1` — App Runner MVP)**:
    - `infra/aws/app-runner/cloudformation-apprunner.yaml` (ECR repos, least-privilege IAM `AccessRole` & scoped `InstanceRole`, VPC Connector, backend & frontend App Runner services pulling runtime secrets from `AWS Secrets Manager`, health checks).
    - `infra/aws/app-runner/apprunner-backend.yaml` & `infra/aws/app-runner/apprunner-frontend.yaml` (declarative service configuration descriptors).
  - **Topology B (`me-central-1` — ECS Fargate + ALB + AWS WAFv2 Enterprise MENA)**:
    - `infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml` (VPC security groups blocking `0.0.0.0/0` to backend/DB/Redis, least-privilege `ExecutionRole` & `TaskRole`, ALB + target groups, `AWS::WAFv2::WebACL` with custom `300 req / 5 min` per-IP rate-based rule scoped to `/api/v1/` + `AWSManagedRulesCommonRuleSet` + `AWSManagedRulesKnownBadInputsRuleSet`, ECS Cluster & Services).
    - `infra/aws/ecs-fargate/task-definition-backend.json` & `infra/aws/ecs-fargate/task-definition-frontend.json` (Fargate `awsvpc` definitions with `AWS Secrets Manager` `valueFrom` ARNs, non-root execution, `awslogs`, `TRUST_PROXY_HEADERS=true` on frontend, VPC CIDR in `TRUSTED_PROXY_CIDRS` on backend, container healthchecks).
  - **Operator Handover Runbook**: `infra/aws/RUNBOOK.md` covering local Compose smoke, Secrets Manager setup, GitHub OIDC IAM setup for ECR push, deploying App Runner vs ECS Fargate + WAF, proxy-trust alignment, rollback, cost guardrails, and on-premise portability.
- **Automated Offline Tests**:
  - `backend/tests/unit/test_distributed_rate_limit.py`
  - `backend/tests/integration/test_distributed_rate_limit_middleware.py`
  - `backend/tests/unit/test_infra_manifests.py`

### Out of scope (explicit exclusions)
- **No breaking REST or UI contract changes**: `HealthResponse`, `ChatResponse`, `SearchResponse`, `MarketsResponse`, and `frontend/src/**` components/contracts remain 100% unchanged.
- **No Alembic database migrations (`backend/migrations/**`)**: The single `commerce_sessions` table continues using idempotent `Base.metadata.create_all` in `SQLAlchemySessionRepository.initialize()` until post-MVP multi-table B2B schemas arrive.
- **No live AWS account provisioning or live `deploy-aws.yml` workflow**: AWS rollout steps and GitHub OIDC role creation are documented in `infra/aws/RUNBOOK.md`; CI remains 100% offline-deterministic (`INV-07`).
- **No Terraform HCL modules**: Native CloudFormation YAML + ECS JSON + App Runner YAML formats are used per Decision `D3`.
- **No edits to `.agents/skills/**`, `spec/sdd-profile.md`, or `CHANGELOG.md`**: Profile/changelog updates happen only after Gate 2 approval per `sdd-conventions`.

---

## 3. Decisions

| # | Decision | Source | Rationale |
|:---|:---|:---|:---|
| D1 | Implement distributed rate limiting via Redis Sorted Set (`ZSET`) `WATCH`/`MULTI`/`EXEC` transactions behind a `RateLimiter` port (`domain/ports.py`), with a 30s circuit-breaker cooldown falling back to in-memory `SlidingWindowRateLimiter` on Redis failures | Human `/grill-me` answer (Q1) + `INV-02`, `INV-07`, `INV-08` | Provides exact sliding-window semantics across containers, works identically in real Redis and `fakeredis` with zero extra C dependencies (`lupa` not needed), and prevents per-request socket timeout storms during Redis outages. |
| D2 | Configure `docker-compose.yml` for zero-key offline demo parity out of the box (`postgres:16-alpine`, `redis:7-alpine`, multi-stage non-root `backend` & `frontend`, `service_healthy`, `auto` modes, safe overridable local dev DB password, optional `.env` API keys) | Human `/grill-me` answer (Q2) + `INV-01`, `INV-07` | Allows any engineer or enterprise stakeholder to launch the full PostgreSQL + Redis + Next.js + FastAPI stack in one command without paid API keys while cleanly overriding secrets via `.env` when desired. |
| D3 | Author `infra/aws/` using native AWS declarative formats (CloudFormation YAML + ECS JSON task definitions + App Runner YAML configs + `RUNBOOK.md`) | Human `/grill-me` answer (Q3) + Phase 4 overview `P8` + `ADR-05` | Directly deployable via AWS CLI/Console without requiring Terraform state backends, and fully parseable and security-auditable by offline Python `pytest` checks. |
| D4 | Ship a single hardened `.github/workflows/ci.yml` (`permissions: contents: read`) with `backend-quality` (including mandatory `pytest tests/evals`), `frontend-quality` (including `next build`), and `docker-verify` (`docker compose config` + both Dockerfile builds); document OIDC ECR deploy in `RUNBOOK.md` | Human `/grill-me` answer (Q4) + `spec/sdd-profile.md` | Enforces full CI quality and container-build gates without unconfigured live AWS credentials or overly broad workflow tokens. |
| D5 | Keep `HealthResponse` schema 100% unchanged (`extra="forbid"`), log rate-limiter backend/fallback state via `structlog` JSON, pair `AWS WAFv2` edge rate limiting (`300 req / 5 min` on `/api/v1/*`) + managed rulesets with backend Redis `60 RPM`, and keep idempotent `create_all` for `commerce_sessions` | Human `/grill-me` answer (Q5) + Phase 4 overview `P4` | Zero Phase 3 frontend drift, defense-in-depth edge + application throttling, and avoids premature Alembic migration complexity. |
| D6 | Execute Feature 4.2 in dedicated Feature Mode with mandatory 4-lens deep review prior to Gate 2 push/merge | `spec/sdd-profile.md` Sensitive Areas + Phase 4 overview `P1` | Required governance for `infra/aws/**` and `.github/workflows/**`. |
| D7 | Declare `pyyaml` explicitly in `backend/pyproject.toml` `[dependency-groups] dev` and update `backend/uv.lock` | Agent technical safeguard + `INV-07` | Guarantees manifest validation tests (`test_infra_manifests.py`) never break if upstream transitive dependencies change. |

---

## 4. Relevant Existing Architecture

- `backend/src/commerce_ai/domain/ports.py`: Hexagonal ports (`CatalogProvider`, `CacheStore`, `LLMClient`, `SessionRepository`, `TelemetryTracer`) (`INV-02`).
- `backend/src/commerce_ai/adapters/cache/redis_store.py` & `factory.py`: Existing `redis.asyncio` initialization, `extract_secret_password`, `sanitize_redis_text`, and timeout-guarded `ping()` fallback patterns (`INV-01`, `INV-08`).
- `backend/src/commerce_ai/api/middleware.py`: `RequestIDMiddleware`, `extract_client_ip` (right-to-left `X-Forwarded-For` parsing via `trusted_proxy_cidrs`), `SlidingWindowRateLimiter`, `SlidingWindowRateLimitMiddleware`, `configure_middleware`.
- `backend/src/commerce_ai/main.py`: FastAPI `create_app()` and async `_lifespan` managing shared HTTP clients, Redis cache upgrade, session store init, tracer wiring, and graceful `_safe_close_resource` shutdown.
- `backend/src/commerce_ai/config/settings.py`: `AppSettings` (`redis_url`, `database_url`, `rate_limit_rpm`, `trusted_proxy_cidrs`, `cors_allowed_origins`, secret redaction helpers).
- `frontend/next.config.ts` & `frontend/src/lib/proxy.ts`: Runtime server-side `/api/v1/*` and `/api/health` proxy resolving `BACKEND_API_URL` and `TRUST_PROXY_HEADERS` at request runtime (no build-time URL coupling).
- `spec/tech.md` invariants: `INV-01` (zero hardcoded secrets), `INV-02` (hexagonal boundary), `INV-04` (cost/rate ceiling), `INV-07` (100% offline deterministic tests), `INV-08` (graceful degradation), `INV-09` (no PII/payment scope).

---

## 5. Proposed Approach

```mermaid
flowchart TD
    Edge["Shopper / Browser"] -->|"HTTPS"| WAF["AWS WAFv2 Edge Limit (300 req / 5m on /api/v1/*) + Managed Rules"]
    WAF --> ALB["ALB / App Runner Ingress (TLS Termination)"]
    ALB --> FE["Next.js 15 Standalone Container (Non-Root, Port 3000)"]
    FE -->|"Runtime BACKEND_API_URL + Trusted XFF"| BE1["FastAPI Container 1 (Non-Root, Port 8000)"]
    FE -->|"Runtime BACKEND_API_URL + Trusted XFF"| BE2["FastAPI Container N (Non-Root, Port 8000)"]

    BE1 --> RL["RateLimiter Port (domain/ports.py)"]
    BE2 --> RL
    RL -->|"REDIS_URL healthy"| RRL["RedisSlidingWindowRateLimiter (ZSET WATCH/MULTI)"]
    RRL -->|"Redis Error -> 30s Circuit Breaker"| MEM["In-Memory SlidingWindowRateLimiter Fallback"]
    RRL --> REDIS["Redis 7 (ElastiCache / Upstash / Compose)"]
    BE1 --> PG["PostgreSQL 16 (RDS / Compose)"]
    BE2 --> PG
    SM["AWS Secrets Manager (valueFrom ARNs)"] -.->|"Runtime Env Injection"| BE1
    SM -.->|"Runtime Env Injection"| BE2
```

### Key Design Boundaries
1. **Hexagonal Rate Limiting (`INV-02`)**: `domain/ports.py` defines `RateLimiter`; `adapters/ratelimit/redis_limiter.py` holds all `redis.asyncio` / `RedisError` / `WatchError` imports; `api/middleware.py` depends only on the `RateLimiter` protocol and local `SlidingWindowRateLimiter`.
2. **Atomic Sliding Window (`D1`)**: For each `client_key` on a protected path (`/api/v1/chat`, `/api/v1/search`), `RedisSlidingWindowRateLimiter.check()` executes a `WATCH`ed transaction on `<prefix>:<client_key>`:
   - `ZREMRANGEBYSCORE key -inf (now - window)`
   - Read current count (`ZCARD`) and oldest score (`ZRANGE key 0 0 WITHSCORES`) prior to `MULTI`:
     - If `count >= limit_rpm`: compute exact `retry_after_seconds` from oldest entry, `UNWATCH`, return `(False, retry_after)`.
     - Else: inside `MULTI/EXEC`, remove stale entries, `ZADD key {member: now}`, `PEXPIRE key window_ms`, commit; retry up to bounded attempts (e.g., 5) on `WatchError`.
   - Any `RedisError` / `OSError` / `TimeoutError` or exhausted `WatchError` retries logs a credential-scrubbed warning, opens the `30s` circuit breaker, and delegates to the in-memory `SlidingWindowRateLimiter` (`INV-08`).
3. **Lifespan Injection & Testability**: `create_app(..., rate_limiter: RateLimiter | None = None)` supports direct test injection; when omitted, `_lifespan` upgrades `app.state.rate_limiter` via `create_rate_limiter(settings, ...)` and closes owned Redis connections on shutdown.
4. **Zero-Secret Containers & Cloud Templates (`INV-01`)**: Neither Dockerfiles, `docker-compose.yml`, `.github/workflows/ci.yml`, nor `infra/aws/**` contain real credentials. CloudFormation IAM roles scope `secretsmanager:GetSecretValue` strictly to parameter-supplied Secret ARNs (never `*`), and backend/DB/Redis security groups never allow `0.0.0.0/0` ingress.

---

## 6. Expected Files / Areas Affected

| Path | Change | Purpose |
|:---|:---|:---|
| `backend/pyproject.toml` | Modify | Add explicit `pyyaml>=6.0,<7.0` to `[dependency-groups] dev` for deterministic manifest tests |
| `backend/uv.lock` | Modify | Sync lockfile with updated `dev` group |
| `backend/.env.example` | Modify | Document `RATE_LIMIT_RPM`, `TRUSTED_PROXY_CIDRS`, `RATE_LIMIT_KEY_PREFIX`, and `RATE_LIMIT_REDIS_COOLDOWN_SECONDS` |
| `backend/src/commerce_ai/config/settings.py` | Modify | Add typed `rate_limit_key_prefix` and `rate_limit_redis_cooldown_seconds` settings + `safe_summary()` |
| `backend/src/commerce_ai/domain/ports.py` | Modify | Add `@runtime_checkable` `RateLimiter` protocol (`INV-02`) |
| `backend/src/commerce_ai/adapters/ratelimit/__init__.py` | Create | Export `RedisSlidingWindowRateLimiter` and `create_rate_limiter` |
| `backend/src/commerce_ai/adapters/ratelimit/redis_limiter.py` | Create | Atomic Redis `ZSET` `WATCH`/`MULTI` sliding-window rate limiter with circuit-breaker in-memory fallback and secret scrubbing |
| `backend/src/commerce_ai/adapters/ratelimit/factory.py` | Create | Async `create_rate_limiter()` selecting Redis vs in-memory fallback with ping timeout |
| `backend/src/commerce_ai/api/middleware.py` | Modify | Allow `SlidingWindowRateLimitMiddleware` to delegate to `app.state.rate_limiter` (with backward-compatible fallback) and add `aclose()` on `SlidingWindowRateLimiter` |
| `backend/src/commerce_ai/main.py` | Modify | Wire optional `rate_limiter` injection, `_lifespan` upgrade/shutdown, and structured startup logging (keeping `HealthResponse` unchanged) |
| `frontend/next.config.ts` | Modify | Add `output: "standalone"` for minimal production Docker image |
| `.dockerignore` | Create | Exclude `.git`, `.env*`, local DBs, virtualenvs, `node_modules`, `.next`, and non-runtime directories |
| `infra/docker/backend.Dockerfile` | Create | Hardened multi-stage Python 3.11 + `uv` non-root backend image with `/health` healthcheck |
| `infra/docker/frontend.Dockerfile` | Create | Hardened multi-stage Node 24 Next.js `standalone` non-root frontend image with `/api/health` healthcheck |
| `docker-compose.yml` | Create | Local full-stack orchestration (`postgres`, `redis`, `backend`, `frontend`) with zero-key offline demo parity |
| `.github/workflows/ci.yml` | Create | Least-privilege CI workflow (`backend-quality` + evals, `frontend-quality` + build, `docker-verify`) |
| `infra/aws/app-runner/cloudformation-apprunner.yaml` | Create | Declarative `eu-central-1` App Runner CloudFormation stack (ECR, least-privilege IAM, VPC Connector, Secrets Manager) |
| `infra/aws/app-runner/apprunner-backend.yaml` | Create | Declarative App Runner backend runtime config reference |
| `infra/aws/app-runner/apprunner-frontend.yaml` | Create | Declarative App Runner frontend runtime config reference |
| `infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml` | Create | Declarative `me-central-1` ECS Fargate + ALB + `AWS WAFv2` (`300/5m` + managed rules) + least-privilege IAM & SGs stack |
| `infra/aws/ecs-fargate/task-definition-backend.json` | Create | ECS Fargate backend task definition (`awsvpc`, non-root, `Secrets Manager` `valueFrom`, `TRUSTED_PROXY_CIDRS`, healthcheck) |
| `infra/aws/ecs-fargate/task-definition-frontend.json` | Create | ECS Fargate frontend task definition (`awsvpc`, non-root, `BACKEND_API_URL`, `TRUST_PROXY_HEADERS=true`, healthcheck) |
| `infra/aws/RUNBOOK.md` | Create | Concise production handover, Secrets Manager, GitHub OIDC, deployment, rollback, and on-premise portability runbook |
| `backend/tests/unit/test_distributed_rate_limit.py` | Create | Unit tests for `RedisSlidingWindowRateLimiter` (`fakeredis`), circuit-breaker fallback, recovery, scrubbing, and hexagonal boundary |
| `backend/tests/integration/test_distributed_rate_limit_middleware.py` | Create | Multi-instance FastAPI integration tests sharing one `FakeRedis` store + fallback + unchanged `/health` schema |
| `backend/tests/unit/test_infra_manifests.py` | Create | Automated offline YAML/JSON/Dockerfile static & security validation across Docker, Compose, CI, and AWS templates |

---

## 7. Execution Groups

- **Group 1 — Distributed Redis Rate Limiter & FastAPI Lifespan Wiring**: Add `RateLimiter` port (`domain/ports.py`), `AppSettings` fields, `adapters/ratelimit/` (`RedisSlidingWindowRateLimiter` + `create_rate_limiter`), update `middleware.py` & `main.py` & `.env.example`, and pass unit + multi-instance integration tests (`test_distributed_rate_limit.py`, `test_distributed_rate_limit_middleware.py`) + `mypy src` + `ruff`.
- **Group 2 — Multi-Stage Dockerfiles, Frontend Standalone Output & `docker-compose.yml`**: Update `frontend/next.config.ts` (`output: "standalone"`), verify frontend lint/typecheck/test/build remain 100% green, and author `.dockerignore`, `infra/docker/backend.Dockerfile`, `infra/docker/frontend.Dockerfile`, and `docker-compose.yml`.
- **Group 3 — Hardened GitHub Actions CI Workflow**: Author `.github/workflows/ci.yml` (`permissions: contents: read`, `backend-quality` + evals, `frontend-quality` + build, `docker-verify`).
- **Group 4 — Dual AWS Deployment Templates & Handover Runbook**: Author `infra/aws/app-runner/*`, `infra/aws/ecs-fargate/*`, and `infra/aws/RUNBOOK.md` upholding strict IAM least privilege, zero public DB/backend SG exposure, `AWS WAFv2` rate-based & managed rules, and `AWS Secrets Manager` references.
- **Group 5 — Manifest Static/Security Validation Suite & Full Regression**: Add explicit `pyyaml` dev dependency (`pyproject.toml` + `uv.lock`), implement `backend/tests/unit/test_infra_manifests.py`, and execute all automated tiers (unit, integration, manifest security checks, golden evals, backend & frontend regressions, lint/format/type/build, and local ASGI smoke).

---

## 8. Risks & Trade-offs

| Risk / Trade-off | Impact | Mitigation |
|:---|:---|:---|
| Local Windows environment lacks Docker CLI (`docker` not installed locally) | Cannot execute live `docker compose up --build` locally during automated validation | Mitigated via (a) comprehensive offline static/schema verification in `test_infra_manifests.py`, (b) `docker-verify` job in `.github/workflows/ci.yml` executing real `docker compose config` and both Dockerfile builds on Linux runners, and (c) exact Tier 6 manual checklist for the human on a Docker-enabled host. |
| Redis `WATCH`/`MULTI` contention under extreme burst concurrency for one IP | Occasional `WatchError` retries under simultaneous parallel bursts from the same IP | Use bounded retries (`max_retries=5`) with unique per-request ZSET members; if retries exhaust or Redis errors, fall back cleanly to the in-memory limiter (`INV-08`) so requests are never dropped with HTTP 500. |
| Misconfigured `TRUSTED_PROXY_CIDRS` or `TRUST_PROXY_HEADERS` behind ALB / App Runner | Either spoofable `X-Forwarded-For` headers or all users collapsed onto one proxy IP bucket | Keep loopback-only defaults locally (`127.0.0.1/32`, `::1/128`, `TRUST_PROXY_HEADERS=false`), wire explicit VPC CIDR parameters and `TRUST_PROXY_HEADERS=true` inside AWS templates, and highlight proxy-trust verification in `RUNBOOK.md`. |
| Sensitive Area blast radius (`infra/aws/**`, `.github/workflows/**`) | Overly permissive IAM policies, open security groups, or leaked workflow secrets | Enforce automated assertions in `test_infra_manifests.py` blocking wildcard Secrets Manager ARNs, `0.0.0.0/0` backend/DB/Redis ingress, and broad GitHub token permissions, plus mandatory 4-lens deep review before Gate 2. |
| `next.config.ts` `output: "standalone"` interaction with existing Windows webpack canonicalization | Potential regression in `npm run build` on Windows | Run full `npm --prefix frontend run build`, `lint`, `typecheck`, and `test` immediately after updating `next.config.ts` in Group 2. |

---

## 9. Open Questions

None — all five design branches were resolved with the human during the `/grill-me` interview (`D1`–`D5`).
