# Plan: Feature 6.3 — Distributed Single-Flight, Configurable Autoscaling, Cache Warming & Mock-Provider Load Test

- **Roadmap ID**: Feature 6.3
- **Folder**: `spec/features/feature-603-distributed-singleflight-scaling-loadtest/`
- **Phase branch**: `phase/6-performance-streaming-ops`
- **Phase overview (authoritative)**: [`spec/phases/phase-6-performance-streaming-ops/phase-overview.md`](../../phases/phase-6-performance-streaming-ops/phase-overview.md) — shared decisions `P1`–`P14` and the Cross-Feature Contract
- **Size**: Medium (4 execution groups: lock port + adapters, single-flight wiring, sale-day tooling, infra + runbook). Several modules, one new dev-only dependency group, no new invariant.
- **Status**: Spec ready
- **Depends on**: **Feature 6.1** (versioned L1 key incl. `catalog_version`, `effective_cache_ttl_seconds` helper / `SALE_MODE` TTL wired into the catalog factory, `POST /api/v1/chat/stream`), **Feature 6.2** (RUNBOOK structure: dashboard, alarms, rollback trigger sections; `test_infra_manifests.py` observability additions). Build order in the phase: 6.1 → 6.2 → 6.3.

> [!WARNING]
> **Sensitive Area (`spec/sdd-profile.md` → "Cloud IAM, deployment secrets, and CI/CD pipelines")**: this feature modifies `infra/aws/app-runner/*.yaml`, `infra/aws/ecs-fargate/*`, and `infra/aws/RUNBOOK.md`. Changes are limited to autoscaling parameters/resources, a `SaleMode` parameter, and documentation. **No new IAM roles, no IAM policy edits, no security-group edits, no secret changes, no `.github/workflows/**` changes.** Everything is verified structurally offline in `backend/tests/unit/test_infra_manifests.py`; **no `aws` CLI call or deploy is executed by the agent** (`P13`, `D23`). Flag at STOP 2 and in `launch-review`.

---

## 1. Objective & Why

Close gap **`G11`** ([`spec/system-design.md`](../../system-design.md) §3.9, decision `D12`) so the closed beta (and later GA) survives a sale-day spike of ≈ 120 req/s (`D3`) without a thundering herd on Serper, without surprise compute or search bills, and with an operator playbook ([`spec/mission.md`](../../mission.md) §4: P95 ≤ 3.0 s miss / ≤ 300 ms hit, unit cost ≤ \$0.002; [`spec/roadmap.md`](../../roadmap.md) → Phase 6 → Feature 6.3):

1. **Distributed single-flight** — today `CachedCatalogProvider` coalesces identical cold misses only *inside one container*. With N containers, a hot intent at the moment its L1 entry expires triggers up to N Serper calls. A Redis lock (`SET NX PX=3000`) per L1 key makes it **one** call across all containers, while failing open on any Redis problem (`P9`, `D22` spirit).
2. **Configurable autoscaling** — min/max/concurrency become template parameters: closed-beta default `min 1` (99.5 %), GA profile `min 2 / max 10` Multi-AZ (99.9 %), ECS target tracking on CPU 60 % + ALB requests per target (`P10`, `D16`).
3. **Pre-sale L1 cache warming** — a safe-by-default CLI that pre-fetches curated top-N intents per market into L1 using the effective `SALE_MODE` TTL and the daily spend cap (`P12`).
4. **Local mock-provider load test** — `Locust` in a separate `loadtest` uv group with a `locustfile.py` targeting 120 req/s against the backend running with seed catalog + fake LLM (`P11`); plus a **sale-day playbook** in the RUNBOOK.

---

## 2. Scope

### In scope
- **`DistributedLock` port** (`domain/ports.py`) + **`DistributedLockError`** (`domain/errors.py`); vendor-free (`INV-02`).
- **Lock adapters** in a new `adapters/lock/` package: `RedisDistributedLock` (`SET NX PX`, unique owner token, safe compare-and-delete release, sanitized errors, short operation timeout, cooldown circuit), `InMemoryDistributedLock` (same semantics, injectable clock — used when Redis is not configured and to simulate several containers in tests), and `create_distributed_lock(...)` factory.
- **Wiring** into `adapters/catalog/cached_provider.py` (holder / waiter / fail-open flow), `adapters/catalog/factory.py` (optional `distributed_lock` argument), and `main.py` (`_lifespan` creates the lock from the shared Redis client of the upgraded cache store; `app.state.distributed_lock` + `app.state.distributed_lock_backend`; startup log event).
- **Settings** (`config/settings.py`, `backend/.env.example`, `safe_summary()`): `distributed_lock_*` fields (§5.2).
- **Autoscaling templates (Sensitive Area)**: App Runner `AutoScalingMinSize` / `AutoScalingMaxSize` / `AutoScalingMaxConcurrency` parameters; ECS `ServiceMinCapacity` / `ServiceMaxCapacity` / `CpuTargetUtilization` / `AlbRequestsPerTarget` parameters with `AWS::ApplicationAutoScaling::ScalableTarget` + two `TargetTrackingScaling` policies per service; `SaleMode` parameter → `SALE_MODE` env var on the backend; descriptor files document both capacity profiles.
- **Cache warming CLI**: `backend/src/commerce_ai/ops/warm_cache.py` (run as `python -m commerce_ai.ops.warm_cache`) + curated intent lists `backend/src/commerce_ai/ops/warm_intents/{eg,sa,ae}.json`.
- **Load test**: `loadtest` dependency group in `backend/pyproject.toml` (+ `backend/uv.lock` regenerated), `backend/loadtest/locustfile.py`.
- **RUNBOOK**: new "Sale-Day Playbook" section (after Feature 6.2's sections) + updated capacity statements in §4 / §7.
- **Tests**: new unit/integration tests and the infra structure-test updates listed in §6.

### Out of scope (explicit exclusions)
- **Feature 6.1 ownership**: `SALE_MODE` setting itself, `effective_cache_ttl_seconds`, `catalog_version` / versioned L1 key, `fetched_at`, L2 cache, SSE endpoint, prompt caching, standardized per-turn log fields. Feature 6.3 *consumes* these.
- **Feature 6.2 ownership**: feedback endpoint, CloudWatch dashboard/alarms/metric filters (`infra/aws/observability/**`), live-eval workflow, RUNBOOK sections for dashboard/alarms/rollback trigger/rollout.
- Real AWS deploy, `aws cloudformation validate-template`, live load testing on AWS, any paid provider call by the agent (`P13`, `D23`).
- Proving 120 req/s on the dev machine (documented target only, `P11`).
- Distributed circuit breakers (stay per-container, `D21`); message queues (`D12`); L2 warming (warming fills L1 only).
- `.github/workflows/**`, `infra/docker/backend.Dockerfile`, `frontend/**`, `backend/migrations/**`, IAM roles/policies, security groups, WAF rules.

---

## 3. Decisions

| # | Decision | Source | Rationale |
|:---|:---|:---|:---|
| **D1** | New `DistributedLock` port (`acquire(key, ttl_ms) -> token \| None`, `release(key, token) -> bool`, `aclose()`); backend failures surface as `DistributedLockError`. | `P9`, `INV-02` | Keeps `domain/` vendor-free; the caching decorator decides the fail-open policy. |
| **D2** | Redis adapter: `SET <prefix>:<L1 key> <token> NX PX 3000`; token = cryptographically random per acquisition; release = compare-and-delete implemented with `WATCH`/`MULTI`/`EXEC` (no Lua), so it runs identically on real Redis and `fakeredis` without `lupa`. | `P9`, `system-design.md` §3.9 (`D12`) + precedent in `adapters/ratelimit/redis_limiter.py` | One Serper call per hot key across containers; never deletes another owner's lock after expiry. |
| **D3** | The lock key is derived from **the exact L1 cache key string used by `CachedCatalogProvider`** (which Feature 6.1 versions with `catalog_version`), prefixed by `distributed_lock_key_prefix`. | `P3`, `P9`, Cross-Feature Contract | Lock scope always equals cache scope; a `catalog_version` bump also separates locks. |
| **D4** | **Holder** (lock acquired): re-check L1 (double-checked), fetch upstream, write L1 with the provider's TTL (= effective `SALE_MODE` TTL from Feature 6.1), release in `finally`. **Waiter** (lock held elsewhere): poll L1 every `distributed_lock_poll_interval_ms` within a window = `min(lock TTL, remaining DeadlineBudget − serper_timeout_seconds)` (lock TTL when no budget is bound); on hit return it as a cache hit; otherwise fetch upstream itself (no second lock attempt). | `P9` + agent default (reserve = catalog stage cap, see A6) | Waiters never burn the whole 3 s budget polling; a stuck/crashed holder costs at most one window. |
| **D5** | **Fail-open**: any lock error, operation timeout, or open lock-circuit → proceed with the existing in-process single-flight fetch; log **one** sanitized `WARNING` per outage episode (on circuit opening), `DEBUG` while the circuit stays open; never raise to the caller because of the lock. | `P9`, `D22` (quota fail-open precedent), `INV-08` | Availability over perfect de-duplication; a Redis outage must not blow the deadline or cause 5xx. |
| **D6** | Redis lock calls use a short operation timeout (`distributed_lock_operation_timeout_seconds`, default `0.25`, further capped by remaining budget) and a cooldown circuit (`distributed_lock_redis_cooldown_seconds`, default `30`) with a single half-open probe. | `D11` (3 s budget), rate-limiter / quota-store precedent | A dead Redis adds ≤ 0.25 s once per 30 s, not per request. |
| **D7** | Factory: `distributed_lock_enabled=False` → no lock (pure in-process behaviour, identical to today); shared Redis client available (cache store is `RedisCacheStore`) → `RedisDistributedLock` sharing that client (not owned, not closed by the lock); otherwise → `InMemoryDistributedLock`. Startup log `distributed_lock_initialized` with `backend` = `redis` \| `memory` \| `disabled`. | Agent default, `main.py` shared-client pattern | Reuses the one Redis connection pool; zero behaviour change when Redis is absent. |
| **D8** | Waiters served from L1 return `cache_hit=True` (no Serper cost recorded by the existing turn-cost path); only the holder (or a fall-through waiter fetch) reports `cache_hit=False`. | `INV-05`, Feature 5.1 spend ledger, `domain/pricing.py::calculate_turn_cost` | Spend accounting stays honest; sale-day spend reflects real Serper calls. |
| **D9** | App Runner: `AutoScalingMinSize` (default `1`), `AutoScalingMaxSize` (default `5`), `AutoScalingMaxConcurrency` (default `100`) parameters with hard bounds (`MaxValue` ≤ `10` for sizes). Closed-beta defaults = today's values; GA profile documented as `min 2 / max 10 / concurrency 80`. Multi-AZ is managed by App Runner. | `P10`, `D16`, `system-design.md` §3.9 | No behaviour change at default; one documented override set switches to GA. |
| **D10** | ECS: `ServiceMinCapacity` (default `1`), `ServiceMaxCapacity` (default `5`, `MaxValue` `10`), `CpuTargetUtilization` (default `60`), `AlbRequestsPerTarget` (default `1200` requests/min/target); per service (backend + frontend) one `ScalableTarget` (`ecs:service:DesiredCount`) and two target-tracking policies (`ECSServiceAverageCPUUtilization`, `ALBRequestCountPerTarget` on that service's target group). `DesiredCount` = `ServiceMinCapacity`; `MinimumHealthyPercent` raised to `100` so a 1-task service never drops to zero during deploys. Scaling uses the AWS **service-linked role** (no `RoleARN`, no new IAM role). GA = `min 2 / max 10` with private subnets in ≥ 2 AZs. | `P10`, `D16`, `system-design.md` §3.9 | Target tracking per spec; no IAM surface added in a Sensitive Area. |
| **D11** | `SaleMode` template parameter (`"true"`/`"false"`, default `"false"`) injected as `SALE_MODE` into the backend service in both topologies (plus the descriptor/task-definition files), so the sale-day playbook flips it with a parameter override + redeploy. | `P4` ("redeploy to change"), `P10` | Feature 6.1 owns the setting; 6.3 owns templates + playbook. |
| **D12** | Warming CLI lives in the package (`commerce_ai.ops.warm_cache`, data files in `commerce_ai/ops/warm_intents/`), not in `backend/scripts/`. `ops/` is a composition-root module (like `main.py`) and may import adapters. | Agent default (see A4) | Type-checked by `mypy src`, importable in tests, and runnable **inside the VPC from the production image** where private ElastiCache Redis is reachable. |
| **D13** | Warming is **dry-run by default** (zero network, zero Redis, zero ledger I/O; prints plan, keys, effective TTL, max estimated cost); real fetches require `--execute`; each upstream fetch is preceded by a spend-cap check (when `spend_cap_enabled`) and followed by `record_spend` for live fetches; already-warm keys are skipped at zero cost; sequential execution; input caps (`--top` ≤ 100 per market, `--input` ≤ 500 entries). | `P12`, `D17` | Safe by default; no surprise Serper bill. |
| **D14** | `Locust` in `[dependency-groups].loadtest` only (never in `dev`, never in `default-groups`); `uv.lock` regenerated; Dockerfile (`--no-dev`) and CI (`--dev`) unchanged so neither installs it. `backend/loadtest/locustfile.py` targets the **backend directly** (`--host http://127.0.0.1:8000` default). Verified by a short local smoke run only. | `P11`, `D23` | Python-native, zero production footprint. |
| **D15** | Load-test environment = seed catalog + fake LLM + noop observability + limits disabled for the run only (`CATALOG_MODE=seed`, `LLM_MODE=fake`, `OBSERVABILITY_MODE=noop`, `RATE_LIMIT_RPM=0`, `DAILY_SESSION_QUOTA=0`, `DAILY_IP_QUOTA=0`), documented in RUNBOOK + locustfile docstring. `0` disables these limits in the existing code. | `P11`, `P14`, existing `limit <= 0` semantics | A single-IP load generator would otherwise hit 60 RPM / 500 per-IP quotas immediately; production defaults untouched. |
| **D16** | Validation fully offline: `fakeredis`, injectable clocks/sleeps, structure tests for templates, `ast`/text checks for the locustfile; manual Tier-6 smoke run by the human. | `P13`, `INV-07` | Zero spend, deterministic evidence. |
| **D17** | Phase 5 contracts preserved: signed sessions, quotas, spend cap + cache-only mode (`get_cached_offers` path untouched by the lock), Tier-0, 3.0 s deadline, breakers; no public API change. | `P14` | No regressions to security/cost controls. |

---

## 4. Relevant Existing Architecture

- **`adapters/catalog/cached_provider.py`** — `CachedCatalogProvider(provider, cache, ttl_seconds)`: per-key `asyncio.Lock`, in-process `_in_flight` task map (single-flight), shielded wait bounded by the caller's `DeadlineBudget` (`get_current_deadline_budget()`), cache read/write errors degrade to bypass, `get_cached_offers()` for spend-cap cache-only mode. The distributed lock is added **inside the shared in-process fetch task**, so same-container callers still coalesce first and only one lock attempt per container per key happens.
- **`adapters/catalog/factory.py`** — `create_catalog_provider(settings, *, cache, http_client, circuit_breakers)` wraps the provider with `CachedCatalogProvider` when a cache is supplied (Feature 6.1 switches `ttl_seconds` to the effective `SALE_MODE` TTL; 6.3 adds `distributed_lock`).
- **`main.py`** — `_lifespan` upgrades the cache to `RedisCacheStore` when reachable and reuses `cache_store._client` for the rate limiter, quota store, and spend ledger. The lock follows the same shared-client pattern.
- **Redis adapter patterns** — `adapters/ratelimit/redis_limiter.py` and `adapters/quota/redis_store.py`: `WATCH`/`MULTI`/`EXEC` without Lua, `sanitize_redis_text` / `extract_secret_password` for credential-safe errors, cooldown circuit + half-open single probe, injectable clock.
- **`domain/resilience.py`** — `DeadlineBudget.remaining()`, `get_current_deadline_budget()` (ContextVar). No budget is bound outside request handling (e.g. warming CLI).
- **Spend accounting** — `domain/pricing.py::calculate_turn_cost(...)` charges Serper only when `catalog_source_mode == LIVE and not catalog_cache_hit`; `SpendLedger.check_spend_cap` / `record_spend` (Feature 5.1).
- **Limits** — `daily_session_quota`, `daily_ip_quota`, `rate_limit_rpm`: `0` disables (existing adapters return allowed when `limit <= 0`).
- **Infra** — `cloudformation-apprunner.yaml` (shared `AppRunnerAutoScalingConfiguration` MinSize 1 / MaxSize 5 / MaxConcurrency 100 for both services), `cloudformation-ecs-waf.yaml` (backend + frontend services `DesiredCount: 2`, no autoscaling), structure-tested in `test_infra_manifests.py` (which today asserts App Runner `MaxSize` is a literal int ≤ 5 — see A2).
- **Build/CI** — `infra/docker/backend.Dockerfile` installs `uv sync --frozen --no-dev`; `.github/workflows/ci.yml` runs `uv sync --frozen --all-extras --dev` and `uv lock --check`. Non-default dependency groups are installed by neither.

### Invariants respected (`spec/tech.md`)
- **`INV-01`**: no secrets in code, templates, curated lists, locustfile, logs; Redis errors sanitized; template secrets still via Secrets Manager ARNs.
- **`INV-02`**: `redis` imports only in `adapters/lock/`; `domain/ports.py` gains a pure Protocol; `agent/` untouched.
- **`INV-03`**: ranking untouched; warming fills the L1 catalog cache only.
- **`INV-04`**: no LLM call added (lock, warming, and load test add zero LLM calls; load test uses the fake LLM).
- **`INV-05`**: waiters return the exact offers written by the holder (same validation path as any L1 read); no fabricated data.
- **`INV-07`**: all new tests offline (`fakeredis`, fake providers, injectable clock/sleep); full suite stays < 30 s.
- **`INV-08`**: Redis outage → fail-open, never 5xx; waiter timeout → own fetch within budget.

---

## 5. Proposed Approach

### 5.1 Single-flight flow (per container, per L1 key)

```mermaid
flowchart TD
    Req["search_offers(intent)"] --> L1{"L1 hit?"}
    L1 -->|"yes"| Hit["return cached (cache_hit=True), no lock"]
    L1 -->|"no"| InProc{"in-process task for key?"}
    InProc -->|"yes"| Join["await shared task (bounded by DeadlineBudget)"]
    InProc -->|"no"| Task["create shared task"]
    Task --> Acq{"lock.acquire(prefix:L1key, PX=3000)"}
    Acq -->|"DistributedLockError / timeout / circuit open"| FailOpen["WARN once per outage, fetch upstream (in-process single-flight only)"]
    Acq -->|"token"| Recheck{"L1 hit now?"}
    Recheck -->|"yes"| RelHit["release(token), return cached"]
    Recheck -->|"no"| Fetch["fetch upstream (Serper breaker + retry), write L1 (effective TTL)"] --> Rel["release(token) in finally (compare-and-delete)"]
    Acq -->|"None (held by another container)"| Poll["poll L1 every 50 ms within min(lock TTL, remaining - serper stage cap)"]
    Poll -->|"hit"| PollHit["return cached (cache_hit=True)"]
    Poll -->|"window over / cache error"| Own["fetch upstream itself, write L1"]
```

### 5.2 Contracts

1. **Port (`domain/ports.py`)** — `@runtime_checkable class DistributedLock(Protocol)`:
   - `async def acquire(self, key: str, *, ttl_ms: int) -> str | None` — returns an opaque owner token when acquired, `None` when currently held by another owner; raises `DistributedLockError` on backend failure.
   - `async def release(self, key: str, token: str) -> bool` — deletes only if the stored token equals `token`; returns whether it deleted; raises `DistributedLockError` on backend failure.
   - `async def aclose(self) -> None`.
   - `DistributedLockError(DomainError)` in `domain/errors.py` (exported from `domain/__init__.py`).
2. **Settings (`config/settings.py`, all non-secret, in `safe_summary()` and `.env.example`)**:
   - `distributed_lock_enabled: bool = True`
   - `distributed_lock_ttl_ms: int = 3000` (bounds `500..10000`)
   - `distributed_lock_poll_interval_ms: int = 50` (bounds `10..500`)
   - `distributed_lock_operation_timeout_seconds: float = 0.25` (`> 0`, `≤ 1.0`)
   - `distributed_lock_redis_cooldown_seconds: float = 30.0` (`> 0`)
   - `distributed_lock_key_prefix: str = "commerce_ai:lock:catalog"` (non-empty, inline-comment stripping like other prefixes)
3. **Adapters (`adapters/lock/`)**:
   - `RedisDistributedLock(client=None, *, redis_url=None, key_prefix, operation_timeout_seconds, cooldown_seconds, clock=None)` — owns the client only when created from `redis_url`; errors wrapped as `DistributedLockError` with `sanitize_redis_text`; while the cooldown circuit is open, `acquire`/`release` raise `DistributedLockError` immediately without touching the client; one probe after cooldown; exposes `is_degraded`.
   - `InMemoryDistributedLock(*, clock=None)` — process-local `NX`/`PX` semantics with expiry by injectable monotonic clock; safe release by token.
   - `create_distributed_lock(settings, *, redis_client=None, clock=None) -> DistributedLock | None` (see `D7`).
4. **`CachedCatalogProvider`** gains optional keyword arguments: `distributed_lock: DistributedLock | None = None`, `lock_ttl_ms`, `lock_poll_interval_ms`, `lock_operation_timeout_seconds`, `lock_key_prefix`, `waiter_fetch_reserve_seconds` (factory passes `serper_timeout_seconds`), and injectable `sleep`/`clock` for deterministic tests. With `distributed_lock=None` behaviour is byte-for-byte today's. Public methods and the `CatalogProvider` / `CacheOnlyCatalogProvider` protocols are unchanged.
5. **`create_catalog_provider(..., distributed_lock: DistributedLock | None = None)`** passes the lock and the lock settings to `CachedCatalogProvider` (ignored when no cache is supplied).
6. **`main.py`** — in `_lifespan`, after the cache upgrade and before (re)creating the catalog provider: `create_distributed_lock(settings, redis_client=<shared client or None>)`; store `app.state.distributed_lock` and `app.state.distributed_lock_backend`; log `distributed_lock_initialized` (backend, ttl_ms, key_prefix); close it on shutdown only via its own `aclose()` (which never closes a shared client). `create_app()` (sync, in-memory cache) wires `InMemoryDistributedLock` or `None` per settings. Existing injected-adapter test paths (custom `catalog_provider`) are unaffected.

### 5.3 Autoscaling templates (Sensitive Area)

| Topology | Parameters (default → GA override) | Resources |
|:---|:---|:---|
| App Runner (`eu-central-1`) | `AutoScalingMinSize` `1 → 2`, `AutoScalingMaxSize` `5 → 10`, `AutoScalingMaxConcurrency` `100 → 80`, `SaleMode` `false` | Existing `AppRunnerAutoScalingConfiguration` uses `!Ref` for all three; backend env gets `SALE_MODE`; output description no longer hard-codes "MinSize 1, MaxSize 5". |
| ECS Fargate (`me-central-1`) | `ServiceMinCapacity` `1 → 2`, `ServiceMaxCapacity` `5 → 10`, `CpuTargetUtilization` `60`, `AlbRequestsPerTarget` `1200`, `SaleMode` `false` | Per service: `AWS::ApplicationAutoScaling::ScalableTarget` (`ServiceNamespace: ecs`, `ScalableDimension: ecs:service:DesiredCount`, `ResourceId` = `service/<cluster>/<service name>`), `TargetTrackingScaling` policy on `ECSServiceAverageCPUUtilization`, `TargetTrackingScaling` policy on `ALBRequestCountPerTarget` with `ResourceLabel` = `<LoadBalancerFullName>/<TargetGroupFullName>` of that service's ALB/TG; `DesiredCount: !Ref ServiceMinCapacity`; `MinimumHealthyPercent: 100`. No `RoleARN`. |
| Descriptors | `apprunner-backend.yaml` / `apprunner-frontend.yaml`: `autoScaling` keeps closed-beta values and gains a documented `profiles` block (closed-beta / ga); `SALE_MODE: "false"` in backend env. `task-definition-backend.json`: `SALE_MODE` env entry. | — |

### 5.4 Cache warming CLI

`uv run --directory backend python -m commerce_ai.ops.warm_cache [--market EG|SA|AE|all] [--top N] [--input FILE.json] [--execute]`

- Sources: curated `warm_intents/<market>.json` (top-N intents ordered by expected popularity; fields `query`, `language`, optional `store`) + optional `--input` JSON array of objects `{country, query, language?, store?}` (e.g. exported from logs). All entries validated through `SearchIntent`; duplicates (same L1 key) removed; any invalid entry → exit `2` before any I/O.
- **Dry-run (default)**: no settings-driven I/O at all; prints each intent's L1 key, the effective TTL that *would* be used (Feature 6.1 helper, e.g. `600 s` when `SALE_MODE=true`), the count, and the maximum estimated cost (`count × serper_cost_per_call_usd`), then `DRY RUN — no requests sent. Re-run with --execute.`; exit `0`.
- **`--execute`**: builds the real cache store (`create_cache_store`), distributed lock, catalog provider (`create_catalog_provider`, so the effective TTL and single-flight apply), and spend ledger (`create_spend_ledger`). For each intent sequentially: skip if already in L1 (`already_warm`); else, if `spend_cap_enabled`, check the cap → stop with exit `3` when active; fetch via the cached provider; if the result is a live upstream fetch, `record_spend(serper_cost_per_call_usd)`. Per-intent upstream error → recorded as `failed`, continue. Summary: warmed / already_warm / failed / skipped_by_cap, spend recorded, effective TTL, backend labels (redacted). Exit `0` all ok, `1` some failed, `3` stopped by spend cap. Warns when `catalog_mode` resolves to seed (no real effect) or the cache backend is in-memory (warming a throwaway process cache).
- Dependencies injectable (provider, cache, ledger, settings, output stream) so tests run offline.

### 5.5 Load test

- `backend/pyproject.toml`: `[dependency-groups] loadtest = ["locust>=2.x,<3.0"]` (exact lower bound chosen at lock time); `uv.lock` regenerated with `uv lock --directory backend`; `dev` and `default-groups` unchanged.
- `backend/loadtest/locustfile.py`: `HttpUser` with `constant_throughput(1)` so `-u 120` ≈ 120 req/s; `on_start` mints a session by calling `POST /api/v1/chat` without a token and stores the returned `X-Session-Token`; task mix ≈ 60 % `POST /api/v1/chat`, 20 % `POST /api/v1/chat/stream` (reads the SSE body until the `done`/`error` event), 15 % `POST /api/v1/search`, 5 % `GET /health`; payloads sampled from Arabic/English intents across `EG`/`SA`/`AE` (reusing the curated warm-intent lists); marks a request failed on non-2xx or missing `request_id`. Docstring holds the env vars (`D15`) and the smoke / target commands.

### 5.6 RUNBOOK — Sale-Day Playbook (new section after Feature 6.2's sections)

T-7 days: pre-book / raise Gemini + Serper quotas with the providers; verify Groq fallback capacity (RPM/TPM limits vs 120 req/s × Tier-1 share); review `DAILY_SPEND_CAP_USD` for the sale window. T-1 day: switch to the GA capacity profile (exact `--parameter-overrides` for both topologies), run the local Locust smoke + target run on adequate hardware and record results. T-30 min: deploy with `SaleMode=true` (10-min TTL). T-15 min: warm L1 (`--market all` dry-run → `--execute`), how to run it inside the VPC (ECS `run-task` command override with the backend image; App Runner via a VPC-attached admin host running the same image); re-warm cadence shorter than the effective TTL during the first hour. During: watch Feature 6.2 dashboard/alarms, `distributed_lock_initialized` / lock fail-open warnings. After: `SaleMode=false`, back to closed-beta/normal profile, restore spend cap. Rollback references Feature 6.2 / existing §6.

---

## 6. Expected Files / Areas Affected

| Path | Change | Purpose |
|:---|:---|:---|
| `backend/src/commerce_ai/domain/ports.py` | Modify | Add `DistributedLock` Protocol |
| `backend/src/commerce_ai/domain/errors.py` | Modify | Add `DistributedLockError(DomainError)` |
| `backend/src/commerce_ai/domain/__init__.py` | Modify | Export `DistributedLockError` |
| `backend/src/commerce_ai/config/settings.py` | Modify | `distributed_lock_*` settings + validation + `safe_summary()` |
| `backend/.env.example` | Modify | Document `DISTRIBUTED_LOCK_*` vars (no secrets) |
| `backend/src/commerce_ai/adapters/lock/__init__.py` | **Create** | Package exports |
| `backend/src/commerce_ai/adapters/lock/redis_lock.py` | **Create** | `RedisDistributedLock` (`SET NX PX`, safe release, cooldown circuit, sanitized errors) |
| `backend/src/commerce_ai/adapters/lock/memory.py` | **Create** | `InMemoryDistributedLock` (injectable clock) |
| `backend/src/commerce_ai/adapters/lock/factory.py` | **Create** | `create_distributed_lock(...)` |
| `backend/src/commerce_ai/adapters/catalog/cached_provider.py` | Modify | Holder / waiter / fail-open distributed single-flight |
| `backend/src/commerce_ai/adapters/catalog/factory.py` | Modify | Optional `distributed_lock` argument + lock settings pass-through |
| `backend/src/commerce_ai/main.py` | Modify | Create/wire lock in `create_app` / `_lifespan`, `app.state.distributed_lock(_backend)`, startup log, shutdown close |
| `backend/src/commerce_ai/ops/__init__.py` | **Create** | Ops tooling package |
| `backend/src/commerce_ai/ops/warm_cache.py` | **Create** | Cache warming CLI (`python -m commerce_ai.ops.warm_cache`) |
| `backend/src/commerce_ai/ops/warm_intents/eg.json` | **Create** | Curated EG top-N intents |
| `backend/src/commerce_ai/ops/warm_intents/sa.json` | **Create** | Curated SA top-N intents |
| `backend/src/commerce_ai/ops/warm_intents/ae.json` | **Create** | Curated AE top-N intents |
| `backend/loadtest/locustfile.py` | **Create** | Locust scenario (chat / stream / search / health, session token reuse) |
| `backend/pyproject.toml` | Modify | `[dependency-groups].loadtest` with `locust` |
| `backend/uv.lock` | Modify | Regenerated lockfile including the `loadtest` group |
| `infra/aws/app-runner/cloudformation-apprunner.yaml` | Modify *(Sensitive)* | Autoscaling + `SaleMode` parameters |
| `infra/aws/app-runner/apprunner-backend.yaml` | Modify *(Sensitive)* | Capacity profiles block + `SALE_MODE` |
| `infra/aws/app-runner/apprunner-frontend.yaml` | Modify *(Sensitive)* | Capacity profiles block |
| `infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml` | Modify *(Sensitive)* | Capacity params, ScalableTargets, CPU + ALB request policies, `SaleMode`, `MinimumHealthyPercent: 100` |
| `infra/aws/ecs-fargate/task-definition-backend.json` | Modify *(Sensitive)* | `SALE_MODE` env entry |
| `infra/aws/RUNBOOK.md` | Modify *(Sensitive)* | Sale-Day Playbook section; capacity text in §4/§7 parameterized |
| `backend/tests/unit/test_distributed_lock.py` | **Create** | Port conformance, in-memory + Redis (`fakeredis`) adapters, factory |
| `backend/tests/integration/test_distributed_singleflight.py` | **Create** | Cross-instance single-flight, waiter fallback, fail-open, app wiring |
| `backend/tests/unit/test_cache_warming.py` | **Create** | Curated lists, dry-run, input validation, execute, spend cap, CLI subprocess |
| `backend/tests/unit/test_loadtest_assets.py` | **Create** | `loadtest` group isolation, lockfile, Dockerfile/CI untouched, locustfile static checks |
| `backend/tests/unit/test_infra_manifests.py` | Modify | Replace literal `MaxSize <= 5` assertion with parameter-bound checks; new autoscaling/`SaleMode`/sale-day playbook structure tests + negative tests |
| `backend/tests/unit/test_config_and_models.py` | Modify | New settings defaults/bounds/`safe_summary`; `domain/ports.py` stays vendor-free |

**Explicitly unchanged** (regression-verified): `infra/docker/backend.Dockerfile`, `.github/workflows/**`, `frontend/**`, `backend/migrations/**`, `agent/**`, `api/**`, `backend/tests/integration/test_cached_catalog.py` (must stay green without edits).

---

## 7. Execution Groups

- **Group 1 — Lock port, adapters, factory & settings**: `DistributedLock` port + `DistributedLockError`; `adapters/lock/` (Redis, in-memory, factory); `distributed_lock_*` settings + `.env.example` + `safe_summary()`. **Done when** `tests/unit/test_distributed_lock.py` and the new `test_config_and_models.py` cases pass and `mypy src` is clean.
- **Group 2 — Distributed single-flight wiring**: `CachedCatalogProvider` holder/waiter/fail-open flow; `create_catalog_provider(..., distributed_lock=...)`; `main.py` lifespan wiring + log + shutdown. **Done when** `tests/integration/test_distributed_singleflight.py` passes and `test_cached_catalog.py`, `test_phase5_e2e.py`, `test_reliability_pipeline.py` stay green unmodified.
- **Group 3 — Sale-day tooling (warming + load test)**: `commerce_ai/ops/warm_cache.py` + curated lists; `loadtest` dependency group + `uv lock`; `backend/loadtest/locustfile.py`. **Done when** `tests/unit/test_cache_warming.py` and `tests/unit/test_loadtest_assets.py` pass and `uv lock --directory backend --check` is clean.
- **Group 4 — Autoscaling templates & sale-day playbook (Sensitive Area) + full gates**: App Runner / ECS template parameters and scaling resources, `SaleMode`, descriptors, RUNBOOK; `test_infra_manifests.py` updates. **Done when** `test_infra_manifests.py` passes and the full offline gate (§4 of `validation.md`) is green; Tier-6 instructions handed to the human.

---

## 8. Risks & Trade-offs

| Risk / Trade-off | Impact | Mitigation |
|:---|:---|:---|
| Redis slow/down adds latency to every cold miss | P95 > 3 s during an outage | 0.25 s operation timeout capped by remaining budget + 30 s cooldown circuit (one probe); fail-open (`D5`, `D6`); integration test T2.4 |
| Holder crashes or exceeds the 3 s lock TTL | Waiters wait a window, then fetch themselves (extra Serper calls) | Window bounded by `min(TTL, remaining − serper stage cap)`; compare-and-delete prevents deleting a newer owner's lock (T3.1) |
| Lock key drifts from the cache key (e.g. 6.1 changes the L1 key format) | Locks stop de-duplicating | Lock key derived from the exact L1 key string the provider reads/writes (`D3`); test asserts lock key = prefix + provider's L1 key |
| L1 is in-memory (no Redis): waiters in another process can never see the holder's write | Cross-container de-dup impossible | Factory never uses the Redis lock without a shared Redis cache (`D7`); in-memory lock is process-local and harmless |
| Template parameterization weakens the hard `MaxSize ≤ 5` cost guard | Accidental scale-out to 10 | Defaults unchanged (5), `MaxValue: 10` hard bound, spend cap still bounds LLM/Serper spend, AWS Budgets alerts (RUNBOOK §7); structure test asserts bounds (A2) |
| ECS default capacity drops from 2 to 1 task (`D16`) | Lower availability on ECS if redeployed with defaults | Documented as closed-beta 99.5 % profile; GA override restores `2..10`; `MinimumHealthyPercent: 100` avoids zero-task deploys (A1) |
| App Runner `AutoScalingConfiguration` property changes cause resource replacement | Brief config revision churn on deploy | Human-approved deploy only; noted in RUNBOOK |
| Warming keys don't match real user keys (users phrase intents differently) | Low warm hit ratio | Keys built through `SearchIntent.catalog_cache_key()` (Arabic folding); curated lists use normalized short queries; `--input` from real logs; hit ratio visible on the 6.2 dashboard |
| Warmed entries expire quickly in `SALE_MODE` (10 min) | Warm effect fades | Playbook: warm at T-15 min and re-run at a cadence shorter than the effective TTL during the first hour |
| `locust` transitive deps conflict with the main resolution in the single `uv.lock` | Lock update fails | Resolve at implementation; if a conflict appears, stop and report (tech-stack change via `sdd-replan`) |
| Dev laptop cannot reach 120 req/s | Target unproven locally | Documented target only (`P11`); smoke run verifies correctness; human runs target on adequate hardware (`D23`) |
| Shared files with 6.1/6.2 (`factory.py`, `main.py`, `settings.py`, `.env.example`, `RUNBOOK.md`, `test_infra_manifests.py`) | Merge friction | Sequential build order 6.1 → 6.2 → 6.3; 6.3 edits are additive |

---

## 9. Open Questions

None blocking. Assumptions below are recorded for explicit confirmation at STOP 1.

## Open Questions / Assumptions for STOP 1

1. **A1 — ECS default capacity 2 → 1**: `cloudformation-ecs-waf.yaml` currently hard-codes `DesiredCount: 2` for both services. Following `P10`/`D16` ("closed-beta default `min 1`"), the new `ServiceMinCapacity` default is `1` (GA override `2`). This lowers the ECS default footprint; `MinimumHealthyPercent` is raised to `100` to keep one healthy task during deploys. *Least-surprising choice taken: apply the human decision `D16` consistently to both topologies.*
2. **A2 — Existing infra test assertion changes**: `test_t1_7_aws_app_runner_templates` asserts `MaxSize` is a literal `int ≤ 5`. After parameterization it becomes a `!Ref`; the assertion is replaced by: parameter `Default ≤ 5` and `MaxValue ≤ 10` (GA ceiling). This intentionally loosens the absolute cap from 5 to "5 by default, 10 by explicit override".
3. **A3 — App Runner concurrency default**: kept at today's `100` (closed-beta default = no change); the GA profile documents `80` per `system-design.md` §3.9.
4. **A4 — Warming CLI location**: `commerce_ai.ops.warm_cache` (package module) instead of the suggested `backend/scripts/warm_cache.py`, so it is type-checked, unit-testable, and runnable from the production image inside the VPC (ElastiCache is private). It adds no runtime dependency and is never invoked by the API.
5. **A5 — Load-test target**: Locust targets the backend directly (`P11` / scope text) although the overview diagram draws `Locust → Proxy`; `--host` can point at the frontend for an end-to-end variant.
6. **A6 — Waiter poll window**: "poll within remaining budget, then fetch themselves" is interpreted as poll window = `min(lock TTL, remaining budget − serper_timeout_seconds)`, so a waiter keeps a viable window for its own fetch; when no budget is bound (warming CLI) the window is the lock TTL.
7. **A7 — Safe release without Lua**: compare-and-delete via `WATCH`/`MULTI`/`EXEC` (same precedent as the Redis rate limiter) so tests run on `fakeredis` without `lupa`.
8. **A8 — `SaleMode` template parameter** is added by 6.3 (templates + playbook), while the `sale_mode` setting itself is owned by Feature 6.1.
9. **A9 — Multi-AZ**: App Runner is Multi-AZ by design (no template knob); for ECS, GA Multi-AZ = `PrivateSubnetIds`/`PublicSubnetIds` spanning ≥ 2 AZs (documented in parameter descriptions + RUNBOOK; not enforceable in the template).
10. **A10 — Feature 6.1 interfaces consumed**: the effective-TTL helper (`effective_cache_ttl_seconds`) and the versioned L1 key are used as delivered by 6.1 (exact names taken from the 6.1 implementation); 6.3 does not re-implement TTL or key logic.
11. **A11 — Lockfile regeneration** needs one-time package-index access during implementation (not a paid call); all tests and gates remain offline.
12. **A12 — Frontend ECS service autoscaling**: the frontend service gets the same scalable target and policies as the backend (shared parameters), since both run behind ALBs and a fixed frontend would cap sale-day throughput; App Runner already shares one autoscaling configuration between both services.
