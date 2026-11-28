# Validation Criteria: Feature 4.2 — Containers, CI Pipeline, Distributed Redis Rate Limiter & AWS Deployment

> Status: Validated

## 1. Success Definition

Feature 4.2 is completely validated when: (1) the hexagonal `RateLimiter` port and `RedisSlidingWindowRateLimiter` (`ZSET` `WATCH`/`MULTI`/`EXEC` + `30s` circuit-breaker in-memory fallback) pass deterministic offline unit and multi-instance FastAPI integration tests using `fakeredis`, proving shared cross-container RPM enforcement, accurate `Retry-After` headers, graceful Redis-outage fallback + recovery, and zero credential leaks (`INV-01`, `INV-02`, `INV-08`); (2) `frontend/next.config.ts` (`output: "standalone"`) compiles cleanly via `npm run build` with all `40` frontend tests and lint/typecheck green; (3) automated static/schema/security tests (`backend/tests/unit/test_infra_manifests.py`) verify every Dockerfile, `.dockerignore`, `docker-compose.yml`, `.github/workflows/ci.yml`, `infra/aws/app-runner/*`, `infra/aws/ecs-fargate/*`, and `infra/aws/RUNBOOK.md` artifact for valid syntax, non-root containers, least-privilege IAM/GitHub permissions, zero `0.0.0.0/0` private-tier ingress, `AWS WAFv2` rate/managed rules, and zero hardcoded secrets; and (4) full backend/frontend regressions, mandatory offline golden evals (`pytest tests/evals -v`), lockfile/lint/format/type checks, and a local ASGI smoke all pass cleanly.

## 2. Requirement Traceability

| Requirement | Checks |
|:---|:---|
| R1 | T1.1, T5.2 |
| R2 | T1.2, T2.1 |
| R3 | T1.3, T2.2, T3.1 |
| R4 | T2.1, T2.2, T2.3, T7.1 |
| R5 | T4.2, T5.5, T5.6 |
| R6 | T1.4, T3.3, T6.1 |
| R7 | T1.5, T6.1 |
| R8 | T1.6, T3.3 |
| R9 | T1.7, T3.3 |
| R10 | T1.8, T3.3 |
| R11 | T1.9, T6.1 |
| NFR1 | T1.3, T1.6, T1.7, T1.8, T3.2, T3.3 |
| NFR2 | T4.1, T4.2, TX.1 |
| NFR3 | T1.3, T2.2, T3.1 |
| NFR4 | T5.1, T5.2, T5.3, T5.4, T5.5, T5.6 |
| NFR5 | T2.3, T4.1, T4.2, TX.1 |

---

## 3. Verification Tiers

### Tier 1: Unit Verification
- [x] **T1.1** — Hexagonal port & factory resolution: `SlidingWindowRateLimiter` and `RedisSlidingWindowRateLimiter` both satisfy `isinstance(..., RateLimiter)`, `create_rate_limiter()` selects Redis when reachable and falls back to memory when `redis_url` is unset or unreachable, and `domain/`/`agent/` contain zero `redis` imports (`backend/tests/unit/test_distributed_rate_limit.py`).
- [x] **T1.2** — Atomic Redis `ZSET` sliding window: two independent `RedisSlidingWindowRateLimiter` instances sharing one `FakeRedis` store enforce a combined `limit_rpm` ceiling, compute accurate `retry_after_seconds` (`>= 1`), allow traffic again after the window advances, and honor `limit_rpm == 0` disabled mode (`backend/tests/unit/test_distributed_rate_limit.py`).
- [x] **T1.3** — Circuit-breaker fallback, recovery & secret scrubbing: simulated `RedisError`/`TimeoutError` trips the configured cooldown (default `30s`), routes subsequent checks directly to in-memory `SlidingWindowRateLimiter` without touching Redis during cooldown, automatically resumes Redis once cooldown elapses, and scrubs Redis URL passwords in warning logs (`backend/tests/unit/test_distributed_rate_limit.py`).
- [x] **T1.4** — Dockerfiles & `.dockerignore` static hardening: verify `infra/docker/backend.Dockerfile`, `infra/docker/frontend.Dockerfile`, and `.dockerignore` exist, use multi-stage builds, set non-root `USER` in the final stage, define `HEALTHCHECK` (`/health` backend & `/` frontend liveness), run uvicorn with `--no-proxy-headers`, use locked installs (`uv sync --frozen`, `npm ci`), avoid build-time `NEXT_PUBLIC_API_BASE_URL` hardcoding, and exclude `.env`/`.git`/`*.db`/`*.pem`/`*.key` (`backend/tests/unit/test_infra_manifests.py`).
- [x] **T1.5** — `docker-compose.yml` schema & parity check: parse with `PyYAML`, verify `postgres`, `redis`, `backend`, and `frontend` services, healthchecks, `condition: service_healthy` dependencies, `REDIS_URL=redis://redis:6379/0`, `DATABASE_URL` pointing to `postgres`, `BACKEND_API_URL=http://backend:8000`, `TRUST_PROXY_HEADERS=false`, `auto` modes, and zero real API keys (`backend/tests/unit/test_infra_manifests.py`).
- [x] **T1.6** — `.github/workflows/ci.yml` security & gate check: parse with `PyYAML`, verify `push`/`pull_request` triggers, top-level `permissions: contents: read`, `concurrency`, `backend-quality` (lock check, `ruff`, `mypy src`, `pytest`, `pytest tests/evals`), `frontend-quality` (`npm ci`, `lint`, `typecheck`, `test`, `build`), and `docker-verify` (`docker compose config` + both Dockerfile builds) (`backend/tests/unit/test_infra_manifests.py`).
- [x] **T1.7** — AWS App Runner (`eu-central-1`) templates check: parse `infra/aws/app-runner/cloudformation-apprunner.yaml`, `apprunner-backend.yaml`, and `apprunner-frontend.yaml`, verifying ECR repos, least-privilege IAM roles (no wildcard `*` Secrets Manager ARN), VPC Connector, `/health` & `/api/health` checks, and `Secrets Manager` references (`backend/tests/unit/test_infra_manifests.py`).
- [x] **T1.8** — AWS ECS Fargate + ALB + WAFv2 (`me-central-1`) templates check: parse `infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml`, `task-definition-backend.json`, and `task-definition-frontend.json`, verifying private backend/DB/Redis Security Groups (no `0.0.0.0/0` ingress), least-privilege IAM `ExecutionRole`/`TaskRole`, `AWS::WAFv2::WebACL` with `300` rate-based rule scoped to `/api/v1/` + `AWSManagedRulesCommonRuleSet` + `AWSManagedRulesKnownBadInputsRuleSet`, `valueFrom` Secrets Manager ARNs, non-root execution, `TRUST_PROXY_HEADERS=true` on frontend, and `TRUSTED_PROXY_CIDRS` on backend (`backend/tests/unit/test_infra_manifests.py`).
- [x] **T1.9** — Operator runbook completeness check: verify `infra/aws/RUNBOOK.md` documents local Compose smoke, `AWS Secrets Manager` setup (names only), GitHub OIDC role setup, App Runner (`eu-central-1`), ECS Fargate + WAF (`me-central-1`), proxy trust alignment, rollback, cost monitoring, and on-premise portability (`backend/tests/unit/test_infra_manifests.py`).

### Tier 2: Integration Verification
- [x] **T2.1** — Multi-instance FastAPI distributed rate limiting: spin up two independent `create_app()` instances backed by one shared `FakeRedis` client (`rate_limit_rpm=3`), send requests alternating across both instances to `POST /api/v1/search` and `POST /api/v1/chat` from the same client IP, and verify the 4th combined request returns HTTP `429` with valid `ErrorResponse` (`error_code="rate_limit_exceeded"`, `retriable=True`), `Retry-After >= 1`, and `X-Request-ID`, while `GET /health` and `OPTIONS` remain unthrottled (`backend/tests/integration/test_distributed_rate_limit_middleware.py`).
- [x] **T2.2** — FastAPI lifespan Redis fallback & structured logging: launch `create_app()` with an unreachable `REDIS_URL` and with a mid-flight failing Redis client; verify startup emits `rate_limiter_initialized` JSON log, requests succeed under limit and enforce `429` via in-memory fallback without HTTP `500`, and shutdown closes owned clients cleanly (`backend/tests/integration/test_distributed_rate_limit_middleware.py`).
- [x] **T2.3** — Public REST schema invariance check: verify `GET /health` returns the exact Phase 2/3 `HealthResponse` keys (`status`, `app_env`, `catalog_mode`, `llm_mode`, `cache_backend`, `session_backend`, `version`) with zero added/removed fields (`backend/tests/integration/test_distributed_rate_limit_middleware.py`).

### Tier 3: Error & Edge-Case Verification
- [x] **T3.1** — Contention & boundary resilience: simulate `WatchError` retry exhaustion, malformed `redis_url`, invalid `rate_limit_redis_cooldown_seconds <= 0`, and empty `rate_limit_key_prefix`; verify validation rejects bad config cleanly and runtime `WatchError` exhaustion degrades to in-memory limiting without raising HTTP `500` (`backend/tests/unit/test_distributed_rate_limit.py`).
- [x] **T3.2** — Credential non-leakage on Redis rate-limiter errors (`INV-01`): verify `redis://default:super-secret-pass@redis.internal:6379/0` failures scrub `super-secret-pass` from all exception wrappers, structured logs, and `AppSettings.safe_summary()` (`backend/tests/unit/test_distributed_rate_limit.py`).
- [x] **T3.3** — Secret & insecure-policy scanner across all new infra/CI files: scan `infra/**`, `docker-compose.yml`, `.github/workflows/ci.yml`, and `backend/.env.example` for leaked API key prefixes (`AIza`, `sk-`, `gsk_`, `pk-lf-`, `sk-lf-`, `AKIA`), wildcard IAM Secrets Manager resources, `permissions: write-all`, or public `0.0.0.0/0` DB/Redis/backend security group rules (`backend/tests/unit/test_infra_manifests.py`).

### Tier 4: Regression Checks
- [x] **T4.1** — Full offline backend test suite passes with zero regressions: `uv run --directory backend pytest -v` (all Phase 1–4.1 tests + new Feature 4.2 unit/integration/manifest tests green, `@pytest.mark.live` deselected).
- [x] **T4.2** — Full offline frontend test suite passes with zero regressions after enabling `output: "standalone"`: `npm --prefix frontend test` (`40 passed (40)`).

### Tier 5: Build, Lint & Type Checks
- [x] **T5.1** — `uv lock --directory backend --check` exits `0`.
- [x] **T5.2** — `uv run --directory backend mypy src` exits `0` (`strict = true`, zero errors).
- [x] **T5.3** — `uv run --directory backend ruff check .` exits `0`.
- [x] **T5.4** — `uv run --directory backend ruff format --check .` exits `0`.
- [x] **T5.5** — `npm --prefix frontend run lint && npm --prefix frontend run typecheck` exits `0`.
- [x] **T5.6** — `npm --prefix frontend run build` exits `0` and emits `.next/standalone/server.js`.

### Tier 6: Manual / Visual Verification (Human Execution on Docker-Enabled Host / AWS Account)
- [ ] **T6.1** — *(Human manual check — left unchecked because local Windows workstation has no Docker CLI)*: On a host with Docker Engine + Compose v2:
  1. Run `docker compose config --quiet` (expect exit `0`).
  2. Run `docker compose up --build -d` (expect `postgres`, `redis`, `backend`, and `frontend` all report `healthy`).
  3. Open `http://localhost:3000` in a browser, verify RTL Arabic chat UI loads, send `"عايز سماعة بلوتوث أنكر من نون مصر"`, and verify Top-3 grounded cards render via `frontend -> http://backend:8000` with `cache_backend: "redis"` and `session_backend: "postgresql"` reported at `http://localhost:8000/health`.
  4. Run `docker compose down -v`.
  5. *(Optional AWS check)*: Validate CloudFormation templates with `aws cloudformation validate-template --template-body file://infra/aws/app-runner/cloudformation-apprunner.yaml` and `aws cloudformation validate-template --template-body file://infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml`.

### Tier 7: API / CLI / Application Checks
- [x] **T7.1** — Non-interactive local ASGI smoke (`CATALOG_MODE=seed`, `LLM_MODE=fake`, `OBSERVABILITY_MODE=noop`, `LOG_JSON=true`, `RATE_LIMIT_RPM=2`, temp `DATABASE_URL`): launch `uvicorn commerce_ai.main:app`, call `GET /health` (confirm unchanged schema), call `POST /api/v1/search` 3 times (confirm `200`, `200`, then `429` with `Retry-After` and `X-Request-ID`), and verify valid JSON structured logs on stdout including `rate_limiter_initialized` and zero leaked secrets.

### Extra Gates (Mandatory from Feature 4.1 onward per `spec/sdd-profile.md`)
- [x] **TX.1** — `uv run --directory backend pytest tests/evals -v` passes 100% offline across all golden scenarios (`>= 90%` pass rate, `0%` hallucination, `100%` anti-accessory & safety compliance, `<= 2` LLM calls, `<= $0.002` uncached unit cost).

---

## 4. Automated Execution Commands

```text
uv sync --directory backend --all-extras --dev
uv lock --directory backend --check
uv run --directory backend pytest tests/unit/test_distributed_rate_limit.py tests/integration/test_distributed_rate_limit_middleware.py tests/unit/test_infra_manifests.py -v
uv run --directory backend pytest tests/evals -v
uv run --directory backend pytest -v
uv run --directory backend ruff check .
uv run --directory backend ruff format --check .
uv run --directory backend mypy src
npm --prefix frontend run lint
npm --prefix frontend run typecheck
npm --prefix frontend test
npm --prefix frontend run build
```

*(Note: On Windows PowerShell with Restricted ExecutionPolicy, prepend `$env:LOCALAPPDATA\Programs\nodejs` to `$env:Path` and invoke `npm.cmd --prefix frontend ...`.)*

---

## 5. Execution Results (filled in execute mode)

| Check | Result (✅ / ❌ / ⏭ N/A) | Evidence (command output summary, counts) |
|:---|:---|:---|
| T1.1 | ✅ | `uv run --directory backend pytest tests/unit/test_distributed_rate_limit.py -v`: `test_rate_limiter_port_factory_and_hexagonal_boundary` PASSED |
| T1.2 | ✅ | `tests/unit/test_distributed_rate_limit.py::test_atomic_redis_zset_sliding_window_shared_across_instances` PASSED |
| T1.3 | ✅ | `tests/unit/test_distributed_rate_limit.py::test_circuit_breaker_fallback_recovery_and_secret_scrubbing` PASSED |
| T1.4 | ✅ | `tests/unit/test_infra_manifests.py`: `test_t1_4_backend_dockerfile_hardening`, `test_t1_4_frontend_dockerfile_hardening`, `test_t1_4_dockerignore_excludes_secrets_and_dev_artifacts` — 3/3 PASSED |
| T1.5 | ✅ | `tests/unit/test_infra_manifests.py::test_t1_5_docker_compose_schema_and_parity` PASSED |
| T1.6 | ✅ | `tests/unit/test_infra_manifests.py::test_t1_6_github_actions_ci_security_and_gates` PASSED |
| T1.7 | ✅ | `tests/unit/test_infra_manifests.py::test_t1_7_aws_app_runner_templates` PASSED |
| T1.8 | ✅ | `tests/unit/test_infra_manifests.py`: `test_t1_8_aws_ecs_fargate_cloudformation_and_waf`, `test_t1_8_ecs_task_definitions_backend_and_frontend` — 2/2 PASSED |
| T1.9 | ✅ | `tests/unit/test_infra_manifests.py::test_t1_9_operator_runbook_completeness` PASSED |
| T2.1 | ✅ | `tests/integration/test_distributed_rate_limit_middleware.py::test_multi_instance_fastapi_distributed_rate_limiting` PASSED |
| T2.2 | ✅ | `tests/integration/test_distributed_rate_limit_middleware.py::test_lifespan_redis_fallback_midflight_outage_logging_and_shutdown` PASSED (both shared Redis pool & standalone owned client shutdown verified) |
| T2.3 | ✅ | `tests/integration/test_distributed_rate_limit_middleware.py::test_health_response_schema_invariance` PASSED |
| T3.1 | ✅ | `tests/unit/test_distributed_rate_limit.py::test_watch_error_contention_and_config_validation_boundaries` PASSED |
| T3.2 | ✅ | `tests/unit/test_distributed_rate_limit.py::test_credential_non_leakage_across_wrappers_logs_and_safe_summary` PASSED |
| T3.3 | ✅ | `tests/unit/test_infra_manifests.py`: `test_t3_3_zero_leaked_secrets_and_no_insecure_policies` + 12 artifact existence checks — 13/13 PASSED (30/30 targeted tests passed in `5.97s`) |
| T4.1 | ✅ | `uv run --directory backend pytest -v`: `208 passed, 2 deselected in 34.18s` (0 failures, `@pytest.mark.live` deselected) |
| T4.2 | ✅ | `npm.cmd --prefix frontend test`: `7 passed (7)` test files, `40 passed (40)` tests in `16.92s` |
| T5.1 | ✅ | `uv lock --directory backend --check`: exit `0` (`Resolved 71 packages in 2ms`) after syncing `pyyaml>=6.0,<7.0` |
| T5.2 | ✅ | `uv run --directory backend mypy src`: exit `0` (`Success: no issues found in 52 source files`) |
| T5.3 | ✅ | `uv run --directory backend ruff check .`: exit `0` (`All checks passed!`) |
| T5.4 | ✅ | `uv run --directory backend ruff format --check .`: exit `0` (`81 files already formatted`) |
| T5.5 | ✅ | `npm.cmd --prefix frontend run lint` (`eslint src tests`, exit `0`) & `npm.cmd --prefix frontend run typecheck` (`tsc --noEmit`, exit `0`) |
| T5.6 | ✅ | `npm.cmd --prefix frontend run build`: exit `0` (Next.js `15.5.29` compiled in `2.6s`; `frontend/.next/standalone/server.js` confirmed present) |
| T6.1 | ⏳ Manual | Left unchecked (`[ ]`) — requires Docker Engine + Compose v2 host / AWS CLI; checklist prepared above for human execution |
| T7.1 | ✅ | Non-interactive `uvicorn commerce_ai.main:app` ASGI smoke (`CATALOG_MODE=seed`, `LLM_MODE=fake`, `OBSERVABILITY_MODE=noop`, `LOG_JSON=true`, `RATE_LIMIT_RPM=2`, temp SQLite DB): `GET /health` `200` with unchanged 7-key schema; 3x `POST /api/v1/search` returned `[200, 200, 429]` (`error_code="rate_limit_exceeded"`, `Retry-After: 60`, `X-Request-ID` present); `13` valid JSON log lines on stdout including `rate_limiter_initialized` (`backend="memory"`, `limit_rpm=2`); zero leaked secrets |
| TX.1 | ✅ | `uv run --directory backend pytest tests/evals -v`: `1 passed, 1 deselected in 3.39s` (`test_golden_arabic_english_evaluation_gate` PASSED) |
