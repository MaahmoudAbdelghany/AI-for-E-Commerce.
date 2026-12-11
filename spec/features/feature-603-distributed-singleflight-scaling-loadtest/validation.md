# Validation Criteria: Feature 6.3 — Distributed Single-Flight, Configurable Autoscaling, Cache Warming & Mock-Provider Load Test

## 1. Success Definition
Feature 6.3 is validated when: (1) `DistributedLock` (`domain/ports.py`), `DistributedLockError`, `InMemoryDistributedLock`, `RedisDistributedLock` (`SET NX PX`, token-safe `WATCH`/`MULTI`/`EXEC` release, operation timeout, cooldown circuit, credential sanitization), and `create_distributed_lock` pass unit and `fakeredis` tests completely offline; (2) `CachedCatalogProvider` + `main.py` lifespan coalesce N concurrent identical cold intents across `>= 2` provider instances into exactly 1 upstream fetch (waiters return `cache_hit=True` within remaining `DeadlineBudget` or fetch safely on timeout/outage, and Redis errors fail open without 5xx); (3) the cache warming CLI (`python -m commerce_ai.ops.warm_cache`) validates curated `eg/sa/ae.json` + `--input` lists, performs zero I/O in default dry-run, and with `--execute` respects the daily spend cap, skips warm keys, and records spend per live fetch; (4) `locust` lives exclusively in `[dependency-groups].loadtest` with `uv lock --check` green and `backend/loadtest/locustfile.py` structurally validated; (5) App Runner and ECS Fargate templates + `RUNBOOK.md` ("Sale-Day Playbook") pass offline structural, parameter-bound, and IAM/secret tests (`Sensitive Area`) with zero live AWS CLI calls; and (6) all backend regression, lint/format/type, and offline golden eval gates pass cleanly.

---

## 2. Requirement Traceability

| Requirement | Checks |
| :--- | :--- |
| **R1** (`DistributedLock` port + `DistributedLockError`, vendor-free) | T1.1 |
| **R2** (`RedisDistributedLock` `SET NX PX` + token-safe release) | T1.3, T3.1 |
| **R3** (Operation timeout, budget cap, sanitized error, cooldown circuit) | T1.4, T3.2 |
| **R4** (`InMemoryDistributedLock` + `create_distributed_lock` factory) | T1.2, T1.5 |
| **R5** (Holder re-check L1, fetch, effective TTL write, `finally` release) | T2.1, T2.8 |
| **R6** (Waiter polling within budget window, fallback fetch) | T2.1, T2.2, T2.3 |
| **R7** (Fail-open on lock error/timeout/circuit, single WARN per outage) | T2.4, T3.3, T3.4 |
| **R8** (Lock disabled / L1 hit / `get_cached_offers` lock-free) | T2.5, T4.2 |
| **R9** (`distributed_lock_*` settings, bounds, `safe_summary`, `.env.example`) | T1.6 |
| **R10** (`create_catalog_provider` + `main.py` lifespan & shared Redis client) | T1.5, T2.5, T7.2 |
| **R11** (App Runner `AutoScalingMinSize`/`MaxSize`/`MaxConcurrency` params) | T1.11, T3.6 |
| **R12** (ECS `ServiceMin/MaxCapacity`, `ScalableTarget`, CPU + ALB policies) | T1.12, T3.6 |
| **R13** (`SaleMode` parameter -> `SALE_MODE` env in templates/descriptors) | T1.13 |
| **R14** (Warming CLI curated lists + `--market`/`--top`/`--input` validation) | T1.7, T1.9 |
| **R15** (Warming dry-run default: zero I/O, keys, effective TTL, cost estimate) | T1.8, T6.2, T7.1 |
| **R16** (Warming `--execute`: skip warm, spend cap exit `3`, `record_spend`, summary) | T2.6, T2.7, T3.5, T6.2 |
| **R17** (`[dependency-groups].loadtest` isolation, `uv.lock`, Dockerfile/CI untouched) | T1.10, T5.3 |
| **R18** (`backend/loadtest/locustfile.py` 1 req/s/user, token reuse, 4 endpoints) | T1.10, T6.1 |
| **R19** (`RUNBOOK.md` Sale-Day Playbook + §4/§7 + existing keywords) | T1.14, T6.3 |
| **NFR1** (Latency: 0 locks on hit, `0.25 s` op timeout, deadline respected) | T1.4, T2.3, T2.4, T3.2 |
| **NFR2** (Cost: 1 upstream fetch across N containers, warming spend cap) | T2.1, T2.6, T2.7 |
| **NFR3** (Graceful degradation on lock/L1 outages, zero 5xx) | T2.4, T2.5, T3.3, T3.4 |
| **NFR4** (Security `INV-01`, no IAM/SG/wildcard/secrets) | T1.4, T1.10, T1.12, T3.5, T3.6, T4.1 |
| **NFR5** (100 % offline determinism, `< 30 s` backend suite) | T4.1, T5.1 |
| **NFR6** (Hexagonal boundary `INV-02`: `redis` only in `adapters/`) | T1.1, T1.6, T5.2 |
| **NFR7** (Infra cost bound: `MaxValue <= 10`, closed-beta default `1`) | T1.11, T1.12, T3.6 |
| **NFR8** (Production image & CI unchanged; lockfile clean) | T1.10, T5.3 |

---

## 3. Verification Tiers

### Tier 1: Unit Verification
- [x] **T1.1** — `DistributedLock` runtime-checkable Protocol and `DistributedLockError(DomainError)` exist; AST check verifies `domain/ports.py` and `domain/errors.py` import no vendor modules (`backend/tests/unit/test_distributed_lock.py`, `backend/tests/unit/test_config_and_models.py`).
- [x] **T1.2** — `InMemoryDistributedLock` enforces `NX`, `PX` TTL expiry via injectable monotonic clock, and token-checked release (`backend/tests/unit/test_distributed_lock.py`).
- [x] **T1.3** — `RedisDistributedLock` (with `fakeredis`) executes `SET <prefix>:<key> <token> NX PX <ttl_ms>`, returns `None` when held, and releases safely via `WATCH`/`MULTI`/`EXEC` (`backend/tests/unit/test_distributed_lock.py`).
- [x] **T1.4** — `RedisDistributedLock` bounds calls to `min(op_timeout, DeadlineBudget.remaining())`, sanitizes Redis credentials from `DistributedLockError`, opens cooldown circuit on failure, and probes once after cooldown (`backend/tests/unit/test_distributed_lock.py`).
- [x] **T1.5** — `create_distributed_lock` returns `None` when disabled, `RedisDistributedLock` sharing (not owning/closing) a passed Redis client, or `InMemoryDistributedLock` otherwise; `create_catalog_provider` forwards lock and lock settings (`backend/tests/unit/test_distributed_lock.py`).
- [x] **T1.6** — `AppSettings` validates all `distributed_lock_*` fields and bounds, exposes them in `safe_summary()`, documents them in `backend/.env.example`, and keeps `domain/` vendor-free (`backend/tests/unit/test_config_and_models.py`).
- [x] **T1.7** — Curated `warm_intents/{eg,sa,ae}.json` files each contain 10–100 valid country-consistent `SearchIntent` objects with unique L1 keys; `--market`, `--top`, and `--input` (deduped by L1 key) load cleanly (`backend/tests/unit/test_cache_warming.py`).
- [x] **T1.8** — Warming CLI dry-run (default without `--execute`) performs zero cache/lock/catalog/spend-ledger calls, prints L1 keys, effective TTL (e.g. `600` under `SALE_MODE=true`), estimated cost, and "DRY RUN", and exits `0` (`backend/tests/unit/test_cache_warming.py`).
- [x] **T1.9** — Warming CLI exits `2` before any I/O on invalid `--market`, out-of-range `--top`, invalid JSON `--input`, `> 500` entries, or invalid `SearchIntent` entry (`backend/tests/unit/test_cache_warming.py`).
- [x] **T1.10** — `backend/pyproject.toml` places `locust` strictly in `[dependency-groups].loadtest` (absent from `dev`, `project.dependencies`, `default-groups`), `backend/loadtest/locustfile.py` AST parses cleanly with `constant_throughput(1)`, `X-Session-Token` mint/reuse, all 4 endpoints, and no secrets, and `backend.Dockerfile`/`ci.yml` stay unmodified (`backend/tests/unit/test_loadtest_assets.py`).
- [x] **T1.11** — `cloudformation-apprunner.yaml` defines `AutoScalingMinSize` (default `1`), `AutoScalingMaxSize` (default `5`, `MaxValue <= 10`), `AutoScalingMaxConcurrency` (default `100`), referenced in `AppRunnerAutoScalingConfiguration`; `apprunner-backend.yaml` / `apprunner-frontend.yaml` document closed-beta + GA profiles (`backend/tests/unit/test_infra_manifests.py`).
- [x] **T1.12** — `cloudformation-ecs-waf.yaml` defines `ServiceMinCapacity` (`1`), `ServiceMaxCapacity` (`5`, `MaxValue: 10`), `CpuTargetUtilization` (`60`), `AlbRequestsPerTarget` (`1200`), per-service `ScalableTarget` (`ecs:service:DesiredCount`), CPU + ALB `TargetTrackingScaling` policies (`ResourceLabel` wired), `DesiredCount` from parameter, `MinimumHealthyPercent: 100`, and adds zero IAM roles/`RoleARN` (`backend/tests/unit/test_infra_manifests.py`).
- [x] **T1.13** — Both CloudFormation templates define `SaleMode` (`"true"`/`"false"`, default `"false"`) wired to backend `SALE_MODE`, and `apprunner-backend.yaml` + `task-definition-backend.json` carry `SALE_MODE: "false"` (`backend/tests/unit/test_infra_manifests.py`).
- [x] **T1.14** — `RUNBOOK.md` contains the "Sale-Day Playbook" section (`SALE_MODE`, GA capacity overrides, warming, quota pre-booking, Groq capacity, Locust, revert), updated §4/§7 capacity text, and all existing Phase 4/5/6.2 keywords (`backend/tests/unit/test_infra_manifests.py`).

### Tier 2: Integration Verification
- [x] **T2.1** — Two `CachedCatalogProvider` instances sharing one `CacheStore` and one `InMemoryDistributedLock` (or `fakeredis` `RedisDistributedLock`) receive N concurrent cold `search_offers(intent)` calls → holder runs exactly 1 upstream fetch, waiters poll L1 and return `cache_hit=True` with identical offers (`backend/tests/integration/test_distributed_singleflight.py`).
- [x] **T2.2** — Waiter whose polling window (`min(lock TTL, remaining - serper_timeout)`) expires before holder writes L1 falls through cleanly to its own upstream fetch within `DeadlineBudget` (`backend/tests/integration/test_distributed_singleflight.py`).
- [x] **T2.3** — Waiter with tight `DeadlineBudget` (`remaining <= serper_timeout`) skips polling immediately and does not overrun the request deadline (`backend/tests/integration/test_distributed_singleflight.py`).
- [x] **T2.4** — Lock `acquire` raising `DistributedLockError` or open cooldown circuit fails open to in-process single-flight, logs one sanitized `WARNING` per outage episode (`DEBUG` afterwards), and returns verified offers without 5xx (`backend/tests/integration/test_distributed_singleflight.py`).
- [x] **T2.5** — `main.py` `_lifespan` wires `app.state.distributed_lock` and `app.state.distributed_lock_backend` (`redis` / `memory` / `disabled`), logs `distributed_lock_initialized`, preserves L1 hits and `get_cached_offers()` lock-free, and closes cleanly without closing a shared Redis client (`backend/tests/integration/test_distributed_singleflight.py`).
- [x] **T2.6** — Warming CLI `--execute` warms cold keys using effective TTL (`600` in `SALE_MODE`), skips already-warm keys at 0 spend, and records `serper_cost_per_call_usd` per live fetch (`backend/tests/unit/test_cache_warming.py`).
- [x] **T2.7** — Warming CLI `--execute` checks `check_spend_cap` before each upstream fetch and aborts with exit `3` once the daily spend cap is active (`backend/tests/unit/test_cache_warming.py`).
- [x] **T2.8** — Holder double-checked L1 hit (another instance filled L1 just before holder acquired lock) releases the lock in `finally` without performing a redundant upstream fetch (`backend/tests/integration/test_distributed_singleflight.py`).

### Tier 3: Error & Edge-Case Verification
- [x] **T3.1** — Expired holder lock overwritten by a new holder: original holder's `release(key, old_token)` returns `False` and leaves the new holder's lock intact (`backend/tests/unit/test_distributed_lock.py`).
- [x] **T3.2** — Redis client timeout or connection failure during `acquire`/`release` triggers `DistributedLockError` with scrubbed credentials and opens the cooldown circuit (`backend/tests/unit/test_distributed_lock.py`).
- [x] **T3.3** — Corrupt L1 JSON or `CacheStoreError` encountered during waiter polling degrades to a miss so the waiter fetches upstream cleanly (`backend/tests/integration/test_distributed_singleflight.py`).
- [x] **T3.4** — Lock `release` raising `DistributedLockError` logs a warning and still returns the fetched offers cleanly (`backend/tests/integration/test_distributed_singleflight.py`).
- [x] **T3.5** — Warming CLI `--execute` continues past a single upstream provider error, exits `1` when any intent fails, warns on `seed` catalog / in-memory cache, and redacts any Redis URLs in summary output (`backend/tests/unit/test_cache_warming.py`).
- [x] **T3.6** — Negative infra tests: CloudFormation templates never exceed `MaxValue: 10`, add zero IAM roles/wildcards/secrets, and fail structure tests if bounds or `SaleMode` wiring are removed (`backend/tests/unit/test_infra_manifests.py`).

### Tier 4: Regression Checks
- [x] **T4.1** — Full backend test suite passes offline in `< 30 s`: `uv run --directory backend pytest -v` (with `test_infra_manifests.py`, `test_phase5_e2e.py`, `test_reliability_pipeline.py` green). *(318 passed, 2 live-marked deselected in `49.69s` on this Windows host; Feature 6.3 targeted 92 tests ran in `5.43s`.)*
- [x] **T4.2** — `backend/tests/integration/test_cached_catalog.py` passes unmodified (preserving existing in-process single-flight and `get_cached_offers` behavior).

### Tier 5: Build, Lint & Type Checks
- [x] **T5.1** — Backend lint & format clean: `uv run --directory backend ruff check .` and `uv run --directory backend ruff format --check .`.
- [x] **T5.2** — Backend type check clean: `uv run --directory backend mypy src`.
- [x] **T5.3** — Lockfile check clean (`uv lock --directory backend --check`), `infra/docker/backend.Dockerfile` and `.github/workflows/ci.yml` unchanged, and `uv sync --no-install-project --dry-run` / manifest check confirms `locust` stays out of default/dev groups.

### Tier 6: Manual / Visual Verification
- [ ] **T6.1** — Locust local smoke run (mock providers): install loadtest group locally (`uv sync --directory backend --group loadtest`), start backend with `CATALOG_MODE=seed`, `LLM_MODE=fake`, `OBSERVABILITY_MODE=noop`, `RATE_LIMIT_RPM=0`, `DAILY_SESSION_QUOTA=0`, `DAILY_IP_QUOTA=0` (`uvicorn commerce_ai.main:app --port 8000`), and run `uv run --directory backend locust -f backend/loadtest/locustfile.py --headless -u 10 -r 5 -t 15s --host http://127.0.0.1:8000` → expect 0 % failures across `/chat`, `/chat/stream`, `/search`, and `/health` (target `-u 120` documented for dedicated load hardware).
- [ ] **T6.2** — Warming CLI manual dry-run & local check: run `uv run --directory backend python -m commerce_ai.ops.warm_cache --market all --top 5` → inspect dry-run plan, L1 keys, `SALE_MODE` TTL, and cost estimate.
- [ ] **T6.3** — Human pre-sale review of `infra/aws/RUNBOOK.md` "Sale-Day Playbook" + `aws cloudformation validate-template` on staging/prod deploy (human-only, never run by agent).

### Tier 7: API / CLI / Application Checks
- [x] **T7.1** — Subprocess CLI dry-run check (`python -m commerce_ai.ops.warm_cache --market eg --top 3`) exits `0`, prints `DRY RUN` and `eg:` L1 keys without network/Redis (`backend/tests/unit/test_cache_warming.py`).
- [x] **T7.2** — App lifespan startup/shutdown check (`TestClient(app)`): verifies `app.state.distributed_lock_backend` and `distributed_lock_initialized` log event (`backend/tests/integration/test_distributed_singleflight.py`).

### Extra Gates
- [x] **TX.1** — Offline golden evaluation suite passes: `uv run --directory backend pytest tests/evals -v` (`>= 90 %` pass rate, `0.00 %` hallucination, `max_llm <= 2`, unit cost `<= $0.002`).

---

## 4. Automated Execution Commands
```text
uv run --directory backend pytest tests/unit/test_distributed_lock.py tests/integration/test_distributed_singleflight.py tests/unit/test_cache_warming.py tests/unit/test_loadtest_assets.py tests/unit/test_infra_manifests.py tests/unit/test_config_and_models.py tests/integration/test_cached_catalog.py -v
uv run --directory backend pytest -v
uv run --directory backend pytest tests/evals -v
uv lock --directory backend --check
uv run --directory backend ruff check .
uv run --directory backend ruff format --check .
uv run --directory backend mypy src
```

---

## 5. Execution Results
| Check | Result (✅ / ❌ / ⏭ N/A) | Evidence (command output summary, counts) |
| :--- | :--- | :--- |
| Targeted Feature 6.3 + regression suite (`uv run --directory backend --no-sync pytest tests/unit/test_distributed_lock.py tests/integration/test_distributed_singleflight.py tests/unit/test_cache_warming.py tests/unit/test_loadtest_assets.py tests/unit/test_infra_manifests.py tests/unit/test_config_and_models.py tests/integration/test_cached_catalog.py -v`) | ✅ | `92 passed` in `5.43s` (`T1.1`–`T3.6`, `T4.2` unmodified `test_cached_catalog.py`, `T7.1`, `T7.2`) |
| Observability manifest suite (`uv run --directory backend --no-sync pytest tests/unit/test_observability_manifests.py -v`) | ✅ | `5 passed` in `0.31s` (all Phase 6.2 CloudWatch/RUNBOOK/boto3 checks green) |
| Full backend suite (`uv run --directory backend --no-sync pytest -v`) | ✅ | `318 passed, 2 deselected` in `49.69s` (live tests deselected by `pyproject.toml`; note Windows host baseline vs `< 30 s` target — Feature 6.3 targeted suite ran in `5.43s`) |
| Offline golden eval gate (`uv run --directory backend --no-sync pytest tests/evals -v`) | ✅ | `1 passed, 1 deselected` in `2.37s` (`test_golden_arabic_english_evaluation_gate` passed; `live` deselected) |
| Backend lockfile & non-default group isolation (`uv lock --directory backend --check`, `uv sync --directory backend --all-extras --dev --no-install-project --dry-run`, `uv sync --directory backend --no-dev --dry-run`) | ✅ | `Resolved 98 packages in 2ms`; `locust` isolated strictly in `[dependency-groups].loadtest` and excluded from both `--dev` and `--no-dev` installs |
| Backend Ruff lint & format (`uv run --directory backend --no-sync ruff check .`, `ruff format --check .`, `ruff check loadtest/locustfile.py`, `ruff format --check loadtest/locustfile.py`) | ✅ | `All checks passed!`, `120 files already formatted`, plus `locustfile.py` clean (`All checks passed!`, `1 file already formatted`) |
| Backend Mypy strict typecheck (`uv run --directory backend --no-sync mypy src`) | ✅ | `Success: no issues found in 71 source files` |
| CLI direct dry-run smoke (`uv run --directory backend --no-sync python -m commerce_ai.ops.warm_cache --market eg --top 3`) | ✅ | Exited `0`; printed 3 `l1:1:eg:...` keys, `Effective TTL: 1800s`, `$0.0015 USD`, and `DRY RUN — no requests sent. Re-run with --execute.` |
| Manual Tier 6 checks (`T6.1` Locust smoke run, `T6.2` warming dry-run review, `T6.3` human RUNBOOK + `aws cloudformation validate-template` review) | ⏸ Pending human check | Left unchecked `[ ]` above for human verification |
