# Requirements: Feature 4.2 — Containers, CI Pipeline, Distributed Redis Rate Limiter & AWS Deployment

> Decisions and behaviours, not implementation micro-details. Every requirement must be testable and map to at least one check in [`validation.md`](validation.md).

## 1. Functional Requirements

| ID | Requirement | Validated by (`validation.md` check) |
|:---|:---|:---|
| R1 | The backend domain layer (`domain/ports.py`) must expose an abstract `@runtime_checkable` `RateLimiter` protocol (`check`, `limit_rpm`, `aclose`), and all Redis-specific rate-limiter code must live exclusively under `adapters/ratelimit/` (`INV-02`). | T1.1, T5.2 |
| R2 | `RedisSlidingWindowRateLimiter` must enforce an atomic per-client sliding-window RPM limit across multiple backend instances sharing the same Redis store using `ZSET` `WATCH`/`MULTI`/`EXEC` transactions with automatic key expiration (`PEXPIRE`), returning `(True, 0)` under the limit and `(False, retry_after_seconds)` (bounded `>= 1`) when exceeded. | T1.2, T2.1 |
| R3 | When Redis is unreachable at startup or fails/times out during a request, the rate limiter must open a bounded circuit-breaker cooldown (`rate_limit_redis_cooldown_seconds`, default `30.0s`), delegate seamlessly to an in-memory `SlidingWindowRateLimiter`, log a credential-scrubbed warning, and automatically retry Redis after cooldown expiration (`INV-08`). | T1.3, T2.2, T3.1 |
| R4 | `SlidingWindowRateLimitMiddleware` and FastAPI `_lifespan` (`main.py`) must use the configured distributed rate limiter on `/api/v1/chat` and `/api/v1/search` (bypassing `OPTIONS` and `/health`), return the existing `429 ErrorResponse` envelope with `Retry-After` and `X-Request-ID`, emit a structured startup log describing the active rate-limiter backend, and close owned Redis connections cleanly on shutdown while keeping `HealthResponse` schema 100% unchanged. | T2.1, T2.2, T2.3, T7.1 |
| R5 | `frontend/next.config.ts` must enable `output: "standalone"` while preserving existing security headers (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Content-Security-Policy`), `poweredByHeader: false`, and Windows build compatibility so the frontend compiles cleanly for container deployment without baking `BACKEND_API_URL` at build time. | T4.2, T5.5, T5.6 |
| R6 | Multi-stage Dockerfiles (`infra/docker/backend.Dockerfile`, `infra/docker/frontend.Dockerfile`) and root `.dockerignore` must package both services using non-root runtime users, locked dependencies, explicit `HEALTHCHECK` probes (`/health` for backend, `/` liveness for frontend avoiding cascading restarts on backend outage per `INV-08`), `--no-proxy-headers` on uvicorn, and zero embedded `.env` or secret files. | T1.4, T3.3, T6.1 |
| R7 | Root `docker-compose.yml` must orchestrate `postgres:16-alpine`, `redis:7-alpine`, `backend`, and `frontend` with healthchecks, `condition: service_healthy` startup ordering, persistent Postgres volume, `REDIS_URL` & `DATABASE_URL` wiring, runtime `BACKEND_API_URL=http://backend:8000`, and zero-key offline demo parity out of the box (`auto` modes with optional `.env` overrides). | T1.5, T6.1 |
| R8 | `.github/workflows/ci.yml` must run on `push` (`main`, `phase/**`) and `pull_request` (`main`) with top-level `permissions: contents: read`, executing: (a) backend lockfile check, `ruff check`, `ruff format --check`, `mypy src`, `pytest -v`, and mandatory `pytest tests/evals -v`; (b) frontend `npm ci`, `lint`, `typecheck`, `test`, and `build`; and (c) offline `docker compose config` and both Dockerfile builds (`docker-verify`). | T1.6, T3.3 |
| R9 | `infra/aws/app-runner/` must provide declarative `eu-central-1` App Runner templates (`cloudformation-apprunner.yaml`, `apprunner-backend.yaml`, `apprunner-frontend.yaml`) defining ECR repositories, least-privilege IAM `AccessRole` and `InstanceRole`, VPC Connector (with Route 53 DNS port 53 egress), private backend `VpcIngressConnection`, bounded `AutoScalingConfiguration`, `/health` & `/` liveness checks, and `AWS Secrets Manager` runtime secret injection. | T1.7, T3.3 |
| R10 | `infra/aws/ecs-fargate/` must provide declarative `me-central-1` ECS Fargate templates (`cloudformation-ecs-waf.yaml`, `task-definition-backend.json`, `task-definition-frontend.json`) defining least-privilege split `ExecutionRole` (dedicated secretless `FrontendTaskExecutionRole`) & `TaskRole`, private backend/DB/Redis security groups (no `0.0.0.0/0` ingress), ALB + target groups (`/health` & `/` liveness), `AWS::WAFv2::WebACL` with a `300 req / 5 min` per-IP rate-based rule scoped to `/api/v1/` (with `URL_DECODE` + `NORMALIZE_PATH` + `LOWERCASE` transformations) plus AWS Managed Rules (`CommonRuleSet`, `KnownBadInputsRuleSet`), `Secrets Manager` `valueFrom` ARNs, non-root hardened containers, and aligned proxy-trust settings (`TRUST_PROXY_HEADERS=true`, `TRUSTED_PROXY_CIDRS`). | T1.8, T3.3 |
| R11 | `infra/aws/RUNBOOK.md` must document exact operator steps for local Docker Compose verification, `AWS Secrets Manager` provisioning (secret names only, zero values), GitHub Actions OIDC IAM setup for ECR, deploying both AWS topologies (`eu-central-1` App Runner and `me-central-1` ECS Fargate + WAF), proxy-trust verification, rollback, cost monitoring, and on-premise container portability. | T1.9, T6.1 |

---

## 2. Non-Functional Requirements

| ID | Requirement | Validated by |
|:---|:---|:---|
| NFR1 | **Zero Hardcoded Secrets & Least Privilege (`INV-01`)**: No API keys, DB passwords, Redis passwords, or AWS credentials may appear in code, Dockerfiles, Compose files, CI workflows, AWS templates, logs, or error messages. Redis connection passwords must be redacted in diagnostics (`***`), IAM policies must scope `secretsmanager:GetSecretValue` to specific ARNs (never `*`), and CI must enforce `permissions: contents: read`. | T1.3, T1.6, T1.7, T1.8, T3.2, T3.3 |
| NFR2 | **100% Offline Deterministic Verification (`INV-07`)**: All backend unit, integration, manifest-validation, golden-evaluation (`pytest tests/evals`), and frontend test/build suites must pass completely offline without Docker daemon, AWS credentials, or paid API keys. | T4.1, T4.2, TX.1 |
| NFR3 | **Graceful Degradation & Low Overhead (`INV-08`)**: Redis rate-limiter initialization and runtime calls must enforce bounded socket timeouts (`<= 1.0s`), never raise unhandled HTTP `500` errors on Redis outages or `WatchError` contention, and avoid per-request timeout stalls via the circuit-breaker cooldown (`30s` default). | T1.3, T2.2, T3.1 |
| NFR4 | **Strict Static Quality & Lockfile Reproducibility**: Backend `uv lock --check`, `ruff check .`, `ruff format --check .`, and `mypy src` (`strict = true`) plus frontend `eslint`, `tsc --noEmit`, and `next build` must all pass with zero errors. | T5.1, T5.2, T5.3, T5.4, T5.5, T5.6 |
| NFR5 | **Zero Regression on MVP Quality & Contracts**: Existing Phase 1–4.1 backend tests (`178+`), Phase 3 frontend tests (`40`), and golden Arabic/English eval gates (`>= 90%` pass, `0%` hallucination, `<= 2` LLM calls, `<= $0.002` unit cost) must remain 100% green with zero breaking REST schema changes. | T2.3, T4.1, T4.2, TX.1 |

---

## 3. Constraints (must NOT do / change)

- **C1**: Must uphold `spec/tech.md` invariants `INV-01` through `INV-09` without exception.
- **C2**: Must NOT change public REST response schemas (`ChatResponse`, `SearchResponse`, `MarketsResponse`, `HealthResponse`, `ErrorResponse`) or modify `frontend/src/**` UI/contract files.
- **C3**: Must NOT introduce `lupa`, `terraform`, or heavy third-party cloud SDKs (`boto3`) into backend runtime dependencies.
- **C4**: Must NOT add Alembic migrations or create/modify `backend/migrations/**`.
- **C5**: Must NOT create an unconfigured live AWS deploy workflow that requires repository secrets to pass CI.
- **C6**: Must NOT modify `.agents/skills/**`, `spec/sdd-profile.md`, or `CHANGELOG.md` during implementation.

---

## 4. Dependencies & Assumptions

- **Depends on**:
  - Features `1.1`–`4.1` (all implemented and committed on `phase/4-llmops-evals-and-aws-deployment`).
  - Existing backend dependencies (`redis>=5.0,<8.0`, `fakeredis>=2.25,<3.0`, `structlog`) plus explicit `pyyaml` in `[dependency-groups] dev`.
  - Existing Next.js runtime proxy (`frontend/src/lib/proxy.ts` reading `BACKEND_API_URL` and `TRUST_PROXY_HEADERS` at request time).
  - Environment variable names only (never values): `REDIS_URL`, `DATABASE_URL`, `RATE_LIMIT_RPM`, `RATE_LIMIT_KEY_PREFIX`, `RATE_LIMIT_REDIS_COOLDOWN_SECONDS`, `TRUSTED_PROXY_CIDRS`, `BACKEND_API_URL`, `TRUST_PROXY_HEADERS`, `CORS_ALLOWED_ORIGINS`, `CATALOG_MODE`, `LLM_MODE`, `OBSERVABILITY_MODE`, plus optional provider secrets via `.env` / `AWS Secrets Manager`.
- **Assumptions** *(confirmed during `/grill-me` interview)*:
  - The current Windows development workstation does not have a local `docker` CLI/daemon installed; live container build & startup validation is executed automatically in GitHub Actions (`docker-verify`) and via the human's manual Docker verification checklist (`T6.1`) on a Docker-enabled host.
  - Production operators provision real `AWS Secrets Manager` secrets and ECR repositories/OIDC roles following `infra/aws/RUNBOOK.md` prior to launching CloudFormation stacks.
