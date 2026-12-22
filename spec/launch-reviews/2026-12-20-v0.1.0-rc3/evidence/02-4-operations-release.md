# Stage 2 Evidence — Lens 2.4: Operations & Release (`review-checklists.md §4`)

- **Date**: 2026-12-22
- **Release Candidate / Branch / HEAD**: `v0.1.0-rc3` · `launch-fix/v0.1.0-rc3` @ `a4fb906`
- **Launch Scope & Tier**: Closed beta (`EG`/`SA`/`AE`, invite-only, `<= 200` testers, `$5/day` spend cap, `99.5%` avail `min 1`) · **Standard tier** (`CONV §6` Zero-Deferral Floor = `/livez` vs `/readyz`, failing CI gate, basic backup & rollback, spend/secret/grounding blockers; multi-region HA / DB migration / public sale-peak = Public-tier)
- **Execution Mode**: 100% offline/static inspection + in-memory Python/ASGI probes (`_env_file=None`, mocked `httpx.MockTransport`, `$0.00` Live Test Wallet spend, zero `.env` secrets read, strictly read-only on repo code/infra/tests)
- **Overall Lens 2.4 Verdict**: ❌ **Fail** — **20 findings re-verified** (`1` Blocker, `15` Majors, `4` Minors):
  - **`18 Open`**, **`2 Partially Fixed`** (`F-74` — 1/5 fixed by Stage 1B `a18727a`; `F-83` — 1/5 fixed by `a18727a`), **`0 Invalid / Fully Fixed`**
  - **Zero-Deferral Floor**: **`11/20`** findings fall on the `CONV §6` Zero-Deferral Floor (`F-65`, `F-66`, `F-67`, `F-68`, `F-70`, `F-71`, `F-72`, `F-73`, `F-74`, `F-75`, `F-76`); **`9/20`** are non-floor (`5` observability Majors `F-77`–`F-80` + Beta CD `F-69`, and `4` Minors `F-81`–`F-84`)
  - **Sensitive Area `[A!]` Escalation Audit (`spec/sdd-profile.md:54-57`)**: **`19/20`** Lens 2.4 findings touch declared Sensitive Areas (`infra/aws/**`, `.github/workflows/**`, `frontend/src/lib/proxy.ts`). Compared to imported `v0.1.0-rc2` tags (`3` `[A!]`, `1` `[H]`, `16` `[A]`), **`16` findings are upgraded to `[A!]`** (whole or split); ONLY **`F-79`** is pure `[A]`!
  - **New Stage 1B→Stage 2 Gaps Discovered**:
    1. Stage 1B (`c08e4f6`) added `LLMCallUsage.reasoning_tokens`, yet **both** `LangfuseTracer._build_chat_batch` (`langfuse.py:196-202`) and `emit_chat_turn_completed_log` (`turn_logging.py:42-116`) drop `reasoning_tokens` (`HAS_REASONING_TOKENS: False`), missing `review-checklists.md §4.5` (`tokens (incl. reasoning)`). Captured under `F-79` / `F-80`.
    2. Because `F-66` remains open, **all 17** CloudWatch MetricFilters — including the **3 new Stage 1B spend-ledger & pricing filters/alarms** added in `a18727a` — fail `ResourceNotFoundException` on default deploy.
    3. **Stage 1B carry-forward doc drift** confirmed in `infra/aws/RUNBOOK.md` and `spec/sdd-profile.md` (see §3).

---

## 1. Operations & Release Checklist (`review-checklists.md §4`)

| # | Checklist Item | Verdict | Evidence on HEAD `a4fb906` & Findings |
|---:|:---|:---:|:---|
| 1 | CI runs lint, types, tests, evals on PRs; `main` protected | ⚠️ | `.github/workflows/ci.yml` runs lock/ruff/mypy/pytest/evals/eslint/tsc/vitest/build/compose-config/Docker builds with `permissions: contents: read` & 40-char SHA pins; Stage 1B `a18727a` hardened `.github/workflows/live-evals.yml` to fail loud on missing secrets & clamp `$2.00`. **Open**: `F-74` (`Partially Fixed`: missing container boot smoke probe, `cfn-lint`, active scheduled-failure alert, `main` push cancellation, redundant eval execution; cross-ref `F-28`/`F-29`). **`[H]`**: GitHub branch protection on `main` (`launch-review.md §6`). |
| 2 | Immutable image tags promoted once; rollback = redeploy previous tag | ❌ | Multi-stage non-root Dockerfiles keep `BACKEND_API_URL` runtime-resolved, **but**: **Blocker `F-65`** (App Runner first-deploy ECR deadlock, staging→prod ECR pull IAM block, zero ECR IaC in ECS CFN, `AllowedPattern` allows `:latest`); **Majors** `F-66` (broken §10 ECS rollback family name), `F-69` (no CD/ECR push workflow or manual `buildx` steps), `F-70` (invalid `rollback-stack`, incomplete rollback commands, `SaleMode=true` param reset, ECS `DesiredCount` snap-back); **Minors** `F-83` (build-time `NEXT_PUBLIC_CHAT_STREAMING`), `F-84` (unbounded tagged ECR retention). *(Cross-ref `F-02`, `F-26`, `F-56`.)* |
| 3 | Separate `/livez` vs `/readyz` probes; no secrets leaked | ❌ | Zero secret leaks in `/health` or `/api/health`, **but** verified offline on `a4fb906`: `GET /livez` = `404`, `GET /readyz` = `404`, `HEAD /health` = `405`; **Majors** `F-75` (conflated `/health` crash-loop trap, ignored open breakers & degraded rate limiter returning `200 ok`, unthrottled public `/api/health` bypassing WAF + backend limits), `F-76` (90s ALB failover + `300s` deregistration delay, ECS probe command drift & `15s` `StartPeriod`, Compose `pg_isready` missing `-h 127.0.0.1`); **Minor** `F-82` (`/` probe fragility, public stack/failover fingerprinting, 5s zero-margin timeout, missing `Cache-Control: no-store`, `HEAD 405`). *(Cross-ref `F-50`, `F-51`, `F-56`.)* |
| 4 | Runbook covers deploy, rollback, secret rotation, scaling, incident triage, on-call | ❌ | `infra/aws/RUNBOOK.md` still lacks secret rotation, incident first-steps playbooks (incl. `D22` Redis fail-closed spend cap), named on-call contact (`ops@example.com`), DB backup/restore, manual ECR push, safe rollback/param-file deploy, and Stage 1B doc sync (`DELETE /api/v1/session`, `TELEMETRY_HMAC_KEY`, `SERPER_COST_PER_CALL_USD=0.0010`, 3 new spend/pricing alarms, fail-loud `live-evals.yml`). **Majors**: `F-66`, `F-69`, `F-70`, `F-71`, `F-72`; **Minors**: `F-81`, `F-83`. *(Cross-ref `F-02`, `F-18`, `F-27`, `F-59`, `F-60`.)* |
| 5 | Traces include request ID, tier/model, cache hits, stage latencies, tokens (incl. reasoning), cost, degradation reason | ❌ | Stage 1B (`ccac775`, `9533820`) unified 32-hex keyed HMAC `session_hash` & PII masking across Langfuse and logs, **but** verified offline on `a4fb906`: **Majors** `F-78` (`breaker_states` omitted from Langfuse; zero transition/provider-error events), `F-79` (zero per-stage latency in `graph.py`/`turn_logging.py`; `0.00ms` `catalog_and_ranking` spans & overlapping LLM `endTime`; silent HTTP `207` drop; legacy `usage`; **`reasoning_tokens` dropped**), `F-80` (`llm_model`, `tokens_cached_in`, `tokens_reasoning`, `top_offers_count`, `action`, `intent` omitted from logs; Langfuse omits full `intent` constraints & retrieved offers). *(Cross-ref `F-46`, `F-49`.)* |
| 6 | Dashboard + alerts: latency, error/degraded rate, cache hit, spend vs cap, ledger health, provider health | ❌ | Stage 1B (`a18727a`) closed `F-09` spend-ledger & pricing alarms (`+3` MetricFilters/Alarms + Widget 11 = `17` filters, `10` alarms, `11` widgets), **but**: **Majors** `F-66` (`prod` vs `production` log-group `ResourceNotFoundException` blocks deploying **all 17** filters incl. Stage 1B alarms), `F-67` (7 original alarms & both rollback triggers stay `OK` on 100% HTTP `5xx`, 100% SSE crashes & 100% LLM/guardrail/deadline degradations; `MinTurnsForRatioAlarms=20` deadlocks 5m rollback alarm in beta), `F-77` (dead `Tier2CountFilter` vs `"rule_fallback"` + refusals counted as `"tier0"`), `F-78` (`/search` Serper breaker trips never fire alarm), `F-80` (no hit-vs-miss latency split, zero token filters, skewed Widget 5 denom); **Minor** `F-81` (duplicate logs, unencrypted SNS, single Y-axis). *(Cross-ref `F-20`, `F-49`, `F-54`, `F-59`, `F-62`, `F-63`.)* |
| 7 | DB backups enabled + restore tested (basic mandatory; migration/multi-node Public-tier) | ❌ | **Major `F-72`**: zero PostgreSQL backup policy (retention, PITR, encryption, `DeletionProtection`), zero RPO/RTO targets, zero RDS restore + secret-swap runbook, and zero tested restore drill (`[H]` required before beta go-live in Stage 4.3). *(Cross-ref `F-18`, `F-25`.)* |
| 8 | Separate staging & prod (keys, DBs, budgets) | ❌ | **Blocker `F-65`** (App Runner staging→prod ECR pull blocked); **Majors** `F-66` (`prod` vs `production`), `F-68` (prod manifests hardcode `auto` modes -> verified silent `SeedCatalogProvider` in prod), `F-73` (`MetricNamespace` defaults to `CommerceAI/Production` even for `staging`, un-namespaced Redis keys across 6 families, missing `environment`/`release` in Langfuse & logs, prod-only secrets docs); **Minor** `F-84` (regionless IAM `RoleName`s). *(Cross-ref `F-06`, `F-18`, `F-24`, `F-32`.)* |
| 9 | Staged load-test harness verified for target tier (beta 10–20 RPS vs public/sale peak) | ❌ | **Cross-ref Lens 2.3 `F-60`**: `backend/loadtest/locustfile.py:16,20` & `infra/aws/RUNBOOK.md:362-363` still ship broken CLI path (`--directory backend` + `-f backend/loadtest/locustfile.py`), mark SSE `event: error` as PASS (`locustfile.py:176-190`), omit `@events.quitting` P95 SLO assertions, and document only GA `120 req/s` with no Closed-Beta `10–20 RPS` staging harness profile/command. |

---

## 2. Offline Verification Evidence on HEAD `a4fb906`

Deterministic in-memory Python probe executed on HEAD `a4fb906` (`_env_file=None`, `httpx.ASGITransport` & `httpx.MockTransport`, zero live network calls, `$0.00` spent):

```text
F68_AUTO_PROD: SeedCatalogProvider NoneType NoOpTracer
F75_HEALTH_WITH_OPEN_BREAKERS: 200 {'status': 'ok', 'app_env': 'development', 'catalog_mode': 'seed', 'llm_mode': 'fake', 'cache_backend': 'memory', 'session_backend': 'sqlite', 'version': '0.1.0'} CC: None
F75_PROBES: {'HEAD_/health': 405, 'GET_/livez': 404, 'GET_/readyz': 404}
F73_LF_ENV: False False
F78_LF_BREAKERS: False
F79_LF_SPAN_ZERO: True GEN_SAME_END: True USAGE_KEYS: ['cached_input_tokens', 'input', 'output', 'total', 'unit'] HAS_USAGE_DETAILS: False HAS_REASONING_TOKENS: False
F80_LF_INTENT_KEYS: ['intent_query', 'used_rule_intent_fallback']
```

Log noise (`F-81`) simultaneously confirmed in stdout from the same probe:
- `commerce_ai.http` emitted `INFO` (`http_request_completed`) for every `GET /health`, `HEAD /health`, `GET /livez`, `GET /readyz`;
- `httpx` emitted `INFO` (`HTTP Request: POST https://cloud.langfuse.com/api/public/ingestion "HTTP/1.1 207 Multi-Status"`) with zero `WARNING` logged despite the `207` response carrying `"errors": [{"id": "e1", "status": 400, "message": "bad"}]` (`F-79`).

---

## 3. Stage 1B Carry-Forward Doc Sync Audit (`infra/aws/RUNBOOK.md` & `spec/sdd-profile.md`)

Stage 1B landed 8 commits (`4cbd1b6..9533820`, incl. `a18727a` on AWS CFN & `live-evals.yml`), leaving concrete operational doc drift across both files:

| File & Exact Line(s) | Current Stale Text on `a4fb906` | Required Sync (Stage 1B Landed Reality) |
|:---|:---|:---|
| `infra/aws/RUNBOOK.md:42-50` | Lists only 7 Secrets Manager entries; omits `SESSION_SIGNING_SECRET` (`F-02`) and `TELEMETRY_HMAC_KEY` (`ccac775`) | Add mandatory `SESSION_SIGNING_SECRET` (`>= 32B` in staging/prod) and optional dedicated `TELEMETRY_HMAC_KEY` (notes domain-separated fallback derivation from `SESSION_SIGNING_SECRET`) |
| `infra/aws/RUNBOOK.md:284-293` | Documents `"10 Dashboard Widgets"` and `"7 Configured Alarms"` | Update to **11+ Dashboard Widgets** (adding Widget 11 `Spend-Ledger & Pricing Health`) and include the **3 Stage 1B alarms** (`SpendLedgerUnavailableAlarm`, `SpendRecordFailedAlarm`, `PricingFallbackUsedAlarm`, `>= 1` in `300s` -> `AlertTopic`) + triage playbooks (`F-71`) |
| `infra/aws/RUNBOOK.md:309-313` | Claims `"if all required secrets are absent, the workflow exits green with a ::notice:: annotation"` | Sync with `a18727a`: `live-evals.yml` **fails loud (`exit 1`)** if `SERPER_API_KEY`, `GEMINI_API_KEY`, or `GROQ_API_KEY` is missing on scheduled runs; document `allow_missing_fallback`, `allow_subset` (`4–20` vs default `18–20`), `max_cost_usd` clamped `<= 2.00`, `EXPLAIN_MODE=template`, `SERPER_COST_PER_CALL_USD=0.0010` |
| `infra/aws/RUNBOOK.md:191-215,317-328,341` | Omits `DELETE /api/v1/session`, `SerperCostPerCallUsd=0.0010` CFN parameter, and `SERPER_NUM_RESULTS` | Document `DELETE /api/v1/session` (authenticated session erasure + BFF reset forwarding), `SerperCostPerCallUsd` (`0.0010` Starter default), and `SERPER_NUM_RESULTS` (`10` after Stage 2 Wave 1 `F-57` fix) |
| `spec/sdd-profile.md:19` | Marks `docker compose up --build` as `(unverified — Docker CLI absent locally)` | Update to reflect Docker `29.10.2` + Compose `v5.8.1` verified locally in Stage 0 & `docker compose config --quiet` PASS in Stage 1A |
| `spec/sdd-profile.md:26` | Claims `live-evals.yml` `"skips cleanly when provider secrets are absent"` | Sync with `a18727a` fail-loud scheduled gate, `18–20` floor (or `4–20` `allow_subset`), `$2.00` ceiling, `EXPLAIN_MODE=template`, `SERPER_COST_PER_CALL_USD=0.0010` |
| `spec/sdd-profile.md:57` | Sensitive Areas list omits `backend/src/commerce_ai/domain/telemetry.py` and `DELETE /api/v1/session` | Add `backend/src/commerce_ai/domain/telemetry.py` (keyed HMAC session pseudonymizer) under active security boundaries |
| `spec/sdd-profile.md:92` | `sdd-operate` telemetry lists only `chat_turn_completed`, `spend_recorded`, `feedback_recorded` | Add `spend_ledger_unavailable`, `spend_record_failed`, `pricing_fallback_used`, `DELETE /api/v1/session`, `TELEMETRY_HMAC_KEY`, and `SERPER_COST_PER_CALL_USD=0.0010` / `SERPER_NUM_RESULTS` |

*(Also cross-ref `01b-mini-guard.md §4.3` / Lens 2.3 `F-59`: `backend/src/commerce_ai/ops/warm_cache.py:412` still records flat `serper_cost_per_call_usd` instead of `result.billable_credits * serper_cost_per_call_usd`.)*

---

## 4. Sensitive Area `[A!]` Audit Summary (`spec/sdd-profile.md:54-57`)

Declared Sensitive Areas intersecting Lens 2.4:
1. **`infra/aws/**`** (Cloud IAM, deployment secrets, CloudFormation templates, ECS/App Runner service descriptors, `infra/aws/RUNBOOK.md`)
2. **`.github/workflows/**`** (CI/CD and live-eval pipelines)
3. **`frontend/src/lib/proxy.ts`** (BFF proxy & cookie boundary)

| Exec Category | Count | Finding IDs |
|:---|---:|:---|
| **Already `[A!]` in `v0.1.0-rc2`** | **3** | `F-65`, `F-68`, `F-75` |
| **Upgraded `[A]` → `[A!]` (full fix in Sensitive Areas)** | **7** | `F-66`, `F-69`, `F-70`, `F-74`, `F-76`, `F-82`, `F-84` |
| **Upgraded `[A]` → `[A]` (backend/code) + `[A!]` (CFN/runbook)** | **7** | `F-67`, `F-73`, `F-77`, `F-78`, `F-80`, `F-81`, `F-83` |
| **Upgraded → `[A!]` (infra/runbook) + `[H]` (human ops)** | **2** | `F-71` (`[H]` real on-call contact), `F-72` (`[H]` RDS backups + Stage 4.3 restore drill) |
| **Pure `[A]` (zero Sensitive Areas touched)** | **1** | `F-79` |
| **Total Re-Verified** | **20** | **`19/20` require `[A!]` human approval on Sensitive Area diffs** |

---

## 5. Finding-by-Finding Re-Verification on HEAD `a4fb906` (`F-65`–`F-84`)

### Blocker (`1`)

#### `F-65` — App Runner ECR First-Deploy Deadlock, Blocked Staging→Prod Promotion, Missing ECS ECR IaC & Mutable `:latest` Pattern
- **Status on `a4fb906`**: **`Open`** *(lines shifted +10 after `a18727a`)*
- **Updated `file:line`**:
  - `infra/aws/app-runner/cloudformation-apprunner.yaml:41-49,138-166,189-198,312-323,395-406`
  - `infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml:51-59,154-789` (0 `AWS::ECR::Repository` resources)
  - `infra/aws/RUNBOOK.md:116,135,145-146,157-189,220,300`
- **Zero-Deferral Floor?**: **YES** (Blocker; deploy & immutable rollback impossible on Topology A; missing `IMMUTABLE` ECR IaC on Topology B).
- **Exec**: **`[A!]`** (`infra/aws/**`, IAM `AppRunnerEcrAccessRole`).
- **Concrete Minimal Fix**: Extract shared env-agnostic ECR repositories (`${ProjectName}-backend`, `${ProjectName}-frontend` with `ImageTagMutability: IMMUTABLE`, `ScanOnPush: true`, `AES256`, lifecycle rules) into `infra/aws/shared/cloudformation-ecr.yaml`. Remove inline ECR repos from `cloudformation-apprunner.yaml` and grant `AppRunnerEcrAccessRole` pull access to the shared repo ARNs (parameterized or derived via `!Sub "arn:${AWS::Partition}:ecr:${AWS::Region}:${AWS::AccountId}:repository/${ProjectName}-backend"`). Tighten `BackendImageUri`/`FrontendImageUri` `AllowedPattern` in both templates to reject `:latest` (`^[0-9]{12}\.dkr\.ecr\.[a-z0-9-]+\.amazonaws\.com/[a-z0-9._/-]+(@sha256:[0-9a-f]{64}|:[0-9a-f]{7,40})$`). Update `RUNBOOK.md §4` to deploy shared ECR first, push once, and promote digest staging→prod.
- **Exact Files Touched**: `infra/aws/shared/cloudformation-ecr.yaml` *(new)*, `infra/aws/app-runner/cloudformation-apprunner.yaml`, `infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml`, `infra/aws/RUNBOOK.md`, `backend/tests/unit/test_infra_manifests.py`.

---

### Majors (`15`)

#### `F-66` — Cross-Stack `Environment` (`prod` vs `production`) & Log Group Mismatch + Broken §10 Rollback Command
- **Status on `a4fb906`**: **`Open`** *(now blocks deploying **all 17** CloudWatch MetricFilters, including the 3 new Stage 1B spend-ledger & pricing alarms landed in `a18727a`!)*
- **Updated `file:line`**:
  - `infra/aws/observability/cloudformation-observability.yaml:13-23`
  - `infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml:20-26,310-314,507,766-789`
  - `infra/aws/app-runner/cloudformation-apprunner.yaml:19-25,315,436-459`
  - `infra/aws/RUNBOOK.md:231,247,271-283,304`
- **Zero-Deferral Floor?**: **YES** (Blocks deploying Stage 1B spend-ledger alarms and breaks emergency ECS rollback command in `RUNBOOK.md:304`).
- **Exec**: **`[A!]`** *(upgraded from `[A]` — touches `infra/aws/**`)*.
- **Concrete Minimal Fix**: Standardize `Environment` in `cloudformation-observability.yaml` to `AllowedValues: [staging, production]` (`Default: production`) and `BackendLogGroupName` default to `/ecs/commerce-ai-production-backend`. Export `BackendLogGroupName` in `cloudformation-ecs-waf.yaml` and `BackendApplicationLogGroupName` (`!Sub "/aws/apprunner/${ProjectName}-${Environment}-backend/${BackendAppRunnerService.ServiceId}/application"`) in `cloudformation-apprunner.yaml`. Fix `RUNBOOK.md:274-280,304` to use `production` and `commerce-ai-production-backend:<PREVIOUS_REVISION>`. Add cross-template unit test assertions.
- **Exact Files Touched**: `infra/aws/observability/cloudformation-observability.yaml`, `infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml`, `infra/aws/app-runner/cloudformation-apprunner.yaml`, `infra/aws/RUNBOOK.md`, `backend/tests/unit/test_observability_manifests.py`, `backend/tests/unit/test_infra_manifests.py`.

#### `F-67` — Blind CloudWatch Degradation & Rollback Alarms (HTTP `5xx`, SSE Crashes, LLM/Guardrail/Deadline Degradations & Beta Volume-Guard Deadlock)
- **Status on `a4fb906`**: **`Open`** *(all 7 original alarms & both rollback triggers still stay `OK` under 100% `5xx`/SSE/LLM outage)*
- **Updated `file:line`**:
  - `infra/aws/observability/cloudformation-observability.yaml:34-38,96-106,298-360,476-528`
  - `backend/src/commerce_ai/api/turn_logging.py:92-94` (`degraded=normalized_status == "degraded"`)
  - `backend/src/commerce_ai/agent/graph.py:727-736,803-829,886-888,979-1007,1044-1050`
  - `backend/src/commerce_ai/api/errors.py:167-186`
  - `backend/src/commerce_ai/api/sse.py:144-156`
  - `backend/src/commerce_ai/api/middleware.py:126-145`
- **Zero-Deferral Floor?**: **YES** (HTTP 500 outage visibility & rollback triggers deadlocked at beta volume).
- **Exec**: **`[A]` (backend) + `[A!]` (CFN)** *(upgraded from `[A]` — touches `infra/aws/observability/cloudformation-observability.yaml`)*.
- **Concrete Minimal Fix**: In `turn_logging.py:93`, compute `degraded=(normalized_status == "degraded" or degraded_reason is not None)`. In `sse.py:144-156`, emit structured `structlog` event `chat_stream_error` (`request_id`, `error_type`, scrubbed `reason`). In `cloudformation-observability.yaml`, add `Http5xxCountFilter` (`$.event = "http_request_completed" && $.status_code >= 500`), `ChatStreamErrorFilter` (`$.event = "chat_stream_error"`), `RollbackTriggerErrorsAlarm` (`Http5xxCount + ChatStreamErrorCount >= 3` in `300s` -> `AlertTopic`), and split `MinTurnsFor5mRollbackAlarm` (`Default: 5`) from `MinTurnsForRatioAlarms` (`20`) for `RollbackTriggerDegradedAlarm`.
- **Exact Files Touched**: `backend/src/commerce_ai/api/turn_logging.py`, `backend/src/commerce_ai/api/sse.py`, `infra/aws/observability/cloudformation-observability.yaml`, `backend/tests/unit/test_feedback_and_turn_log.py`, `backend/tests/unit/test_observability_manifests.py`, `backend/tests/integration/test_chat_stream_endpoint.py`.

#### `F-68` — AWS Production Manifests Hardcode `CATALOG_MODE=auto`, `LLM_MODE=auto`, `OBSERVABILITY_MODE=auto`
- **Status on `a4fb906`**: **`Open`** *(re-verified offline on `a4fb906`: `F68_AUTO_PROD: SeedCatalogProvider NoneType NoOpTracer`)*
- **Updated `file:line`**:
  - `infra/aws/app-runner/cloudformation-apprunner.yaml:327-334`
  - `infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml:535-542`
  - `infra/aws/app-runner/apprunner-backend.yaml:47-49`
  - `infra/aws/ecs-fargate/task-definition-backend.json:57-67`
  - `backend/src/commerce_ai/adapters/catalog/factory.py:24,49-61`
  - `backend/src/commerce_ai/adapters/llm/factory.py:138-145`
  - `backend/src/commerce_ai/adapters/observability/factory.py:32-38`
  - `backend/src/commerce_ai/config/settings.py:570-600`
- **Zero-Deferral Floor?**: **YES** (`INV-05` AI Grounding Floor — blank secret silently serves fake seed prices with `HTTP 200` in prod).
- **Exec**: **`[A!]`** (`infra/aws/**` + production boot validation in `settings.py`).
- **Concrete Minimal Fix**: Parameterize `CatalogMode` (`Default: serper`), `LlmMode` (`Default: live`), and `ObservabilityMode` (`Default: langfuse`) in both CFN templates (update `apprunner-backend.yaml` & `task-definition-backend.json`). In `settings.py:_validate_production_secrets`, reject `catalog_mode in {"auto", "seed"}` and `llm_mode in {"auto", "fake"}` when `app_env == "production"` so misconfigured secrets fail fast at boot.
- **Exact Files Touched**: `infra/aws/app-runner/cloudformation-apprunner.yaml`, `infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml`, `infra/aws/app-runner/apprunner-backend.yaml`, `infra/aws/ecs-fargate/task-definition-backend.json`, `backend/src/commerce_ai/config/settings.py`, `backend/tests/unit/test_config_and_models.py`, `backend/tests/unit/test_infra_manifests.py`.

#### `F-69` — No CD / ECR Image-Publish Workflow & Missing Manual Multi-Arch ECR Build/Push Procedure
- **Status on `a4fb906`**: **`Open`** (only `ci.yml` and `live-evals.yml` exist under `.github/workflows/`).
- **Updated `file:line`**:
  - `.github/workflows/` (no `release.yml`)
  - `infra/aws/RUNBOOK.md:68-110`
- **Zero-Deferral Floor?**: **No** (for Closed Beta, exact manual `linux/amd64` ECR push/digest commands in `RUNBOOK.md` are required for Stage 4.3 rehearsal; gated `workflow_dispatch` `release.yml` closes both Beta & GA cleanly).
- **Exec**: **`[A!]`** *(upgraded from `[A]` — touches `.github/workflows/**` & `infra/aws/RUNBOOK.md`)*.
- **Concrete Minimal Fix**: Add copy-pasteable `aws ecr get-login-password`, `docker buildx build --platform linux/amd64`, immutable `<GIT_SHA>` push, and `aws ecr describe-images` digest-capture commands to `RUNBOOK.md §3`; add a manual `workflow_dispatch`-only `.github/workflows/release.yml` (40-char SHA-pinned, `permissions: {contents: read, id-token: write}`, `persist-credentials: false`, OIDC role, `linux/amd64`, outputs immutable `@sha256` digests).
- **Exact Files Touched**: `infra/aws/RUNBOOK.md`, `.github/workflows/release.yml` *(new)*, `backend/tests/unit/test_infra_manifests.py`.

#### `F-70` — Unsafe/Broken Rollback & Redeploy Mechanics (`rollback-stack`, Silent Param Reset on `SaleMode=true`, ECS `DesiredCount` Snap-Back)
- **Status on `a4fb906`**: **`Open`** *(ECS lines shifted +10 after `a18727a`)*
- **Updated `file:line`**:
  - `infra/aws/RUNBOOK.md:218-235,297-305,343-352,366-369`
  - `infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml:653,676,694-765`
- **Zero-Deferral Floor?**: **YES** (`CONV §6` basic rollback Floor — `rollback-stack` fails on `UPDATE_COMPLETE`, incomplete rollbacks, and silent parameter resets break safe deploy/rollback).
- **Exec**: **`[A!]`** *(upgraded from `[A]` — touches `infra/aws/**`)*.
- **Concrete Minimal Fix**: Omit `DesiredCount` on `BackendService` & `FrontendService` in `cloudformation-ecs-waf.yaml` (AWS-recommended pattern so Application Auto Scaling owns live count and CFN updates never snap scaled-out tasks back to `1`/`2`). Add versioned parameter file templates (`params-staging.example.json`, `params-production.example.json`). Rewrite `RUNBOOK.md §6`, `§10`, `§13` to replace invalid `rollback-stack` with parameter-file redeploy of previous immutable digest, document complete backend+frontend rollback + `aws ecs wait services-stable` + `/readyz` & `/api/health` verification, and use full parameter files for `SaleMode=true`.
- **Exact Files Touched**: `infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml`, `infra/aws/RUNBOOK.md`, `infra/aws/app-runner/params-staging.example.json` *(new)*, `infra/aws/ecs-fargate/params-staging.example.json` *(new)*, `backend/tests/unit/test_infra_manifests.py`.

#### `F-71` — Critical Runbook Omissions: Secret Rotation, Incident Playbooks, On-Call Ownership, Unexported `BackendSecurityGroupId` & Stage 1B Sync
- **Status on `a4fb906`**: **`Open`** *(plus Stage 1B carry-forward `RUNBOOK.md` sync items in §3)*
- **Updated `file:line`**:
  - `infra/aws/RUNBOOK.md:1-401` (`:42-50`, `:282`, `:284-294`, `:309-313`, `:383`)
  - `infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml:766-789`
- **Zero-Deferral Floor?**: **YES** (Secret rotation `INV-01` + `D22` spend-ledger outage triage + on-call ownership).
- **Exec**: **`[A!]` (CFN & `RUNBOOK.md`) + `[H]` (real on-call contact replacing `ops@example.com`)** *(upgraded from `[A]`)*.
- **Concrete Minimal Fix**: Export `BackendSecurityGroupId` in `cloudformation-ecs-waf.yaml:766-789`. Add to `RUNBOOK.md`: (1) full Secret Rotation procedure for all secrets (`DATABASE_URL`, `REDIS_URL`, `SERPER_API_KEY`, `GEMINI_API_KEY`, `GROQ_API_KEY`, `LANGFUSE_*`, `SESSION_SIGNING_SECRET`, optional `TELEMETRY_HMAC_KEY`) including mandatory ECS `--force-new-deployment` / App Runner `start-deployment`; (2) 6 Incident First-Steps playbooks (Gemini, Serper, PG, **Redis / `SpendLedgerUnavailableAlarm` / `SpendRecordFailedAlarm` (`D22`)**, `PricingFallbackUsedAlarm`, WAF spike); (3) On-Call/Escalation/SLA table (`[H]` real contact); (4) all Stage 1B carry-forward sync updates from §3.
- **Exact Files Touched**: `infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml`, `infra/aws/RUNBOOK.md`, `backend/tests/unit/test_infra_manifests.py`, `backend/tests/unit/test_observability_manifests.py`.

#### `F-72` — No PostgreSQL Backup Policy, RPO/RTO Targets, Restore Procedure, or Tested Restore Drill (`[H]`)
- **Status on `a4fb906`**: **`Open`**
- **Updated `file:line`**:
  - `infra/aws/RUNBOOK.md` (zero backup/restore section)
  - `infra/aws/**` (RDS provisioned outside CFN)
  - `backend/src/commerce_ai/adapters/session/sqlalchemy_repo.py:98-107`
- **Zero-Deferral Floor?**: **YES** (`CONV §6` basic backup & rollback Floor — basic RDS backup policy + 1 tested restore drill mandatory; DB migration / multi-node failover is Public-tier).
- **Exec**: **`[A!]` (`infra/aws/RUNBOOK.md` backup/restore runbook) + `[H]` (AWS RDS automated backups & 1 tested Stage 4.3 restore drill)** *(upgraded runbook half to `[A!]`)*.
- **Concrete Minimal Fix**: Add explicit PostgreSQL backup/restore section in `RUNBOOK.md` (Beta RPO `<= 5 min` PITR, `7d` encrypted snapshots, `DeletionProtection=true`, RTO `<= 30 min`; GA `35d` + Multi-AZ), step-by-step RDS PITR restore -> `DATABASE_URL` secret update -> redeploy -> `/readyz` verify, plus Redis loss / spend-ledger reset guidance. Execute and log 1 staging restore drill in Stage 4.3 (`[H]`).
- **Exact Files Touched**: `infra/aws/RUNBOOK.md` (`[A!]`); Stage 4.3 evidence in `evidence/04-staging.md` (`[H]`).

#### `F-73` — Incomplete Staging vs Production Separation (`MetricNamespace` Default Collision, Un-Namespaced Redis Keys, Missing Env/Release Tags & Prod-Only Docs)
- **Status on `a4fb906`**: **`Open`** *(verified offline: `F73_LF_ENV: False False`; lines shifted in `settings.py`, `langfuse.py`, `turn_logging.py`)*
- **Updated `file:line`**:
  - `infra/aws/observability/cloudformation-observability.yaml:24-28`
  - `infra/aws/app-runner/cloudformation-apprunner.yaml:335-338`
  - `infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml:543-546`
  - `backend/src/commerce_ai/config/settings.py:368,376,385,397,407`
  - `backend/src/commerce_ai/adapters/catalog/cached_provider.py:37-39`
  - `backend/src/commerce_ai/agent/response_cache.py:107`
  - `backend/src/commerce_ai/adapters/observability/langfuse.py:124-174,244-275`
  - `backend/src/commerce_ai/adapters/observability/logging.py:181-230`
  - `backend/src/commerce_ai/api/turn_logging.py:42-116`
  - `infra/aws/RUNBOOK.md:42-51,297-300`
- **Zero-Deferral Floor?**: **YES** (Staging colliding with `CommerceAI/Production` alarms or shared Redis spend/quota keys corrupts production spend-cap enforcement & rollback signals).
- **Exec**: **`[A]` (backend) + `[A!]` (CFN & `RUNBOOK.md`)** *(upgraded from `[A]` — touches `infra/aws/**`)*.
- **Concrete Minimal Fix**: Derive env-scoped `MetricNamespace` (`CommerceAI/Staging` vs `CommerceAI/Production` via `Mappings`/`Condition`) in `cloudformation-observability.yaml`; pass `${ProjectName}:${Environment}:*` prefixes for all Redis key families (`rl`, `quota`, `spend`, `feedback`, `lock:catalog`, plus `CACHE_KEY_PREFIX`) in both compute CFN templates; add `app_release: str = "0.1.0"` & `cache_key_prefix` in `settings.py` (prefixing L1/L2 cache keys when set); emit `environment=app_env` & `release=app_release` in `LangfuseTracer` and `structlog`; document staging vs prod isolation checklist (`commerce-ai/staging/*`, separate DB/Redis/keys/budgets) in `RUNBOOK.md`.
- **Exact Files Touched**: `infra/aws/observability/cloudformation-observability.yaml`, `infra/aws/app-runner/cloudformation-apprunner.yaml`, `infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml`, `infra/aws/RUNBOOK.md`, `backend/src/commerce_ai/config/settings.py`, `backend/src/commerce_ai/adapters/catalog/cached_provider.py`, `backend/src/commerce_ai/agent/response_cache.py`, `backend/src/commerce_ai/adapters/observability/langfuse.py`, `backend/src/commerce_ai/adapters/observability/logging.py`, `backend/src/commerce_ai/api/turn_logging.py`, tests.

#### `F-74` — CI & Weekly Live-Eval Operational Blind Spots
- **Status on `a4fb906`**: **`Partially Fixed`**
  - ✅ **Fixed in Stage 1B (`a18727a`)**: `.github/workflows/live-evals.yml:43-90` now **fails loud (`::error::` + `exit 1`)** if `SERPER_API_KEY`, `GEMINI_API_KEY`, or `GROQ_API_KEY` is missing on scheduled runs (and `persist-credentials: false` added at `:95-96`).
  - ❌ **Remaining Open (4/5 sub-items)**:
    1. `.github/workflows/ci.yml:100-117` (`docker-verify`): never boots containers or probes `/livez`/`/readyz` & `/api/health`;
    2. `.github/workflows/ci.yml`: zero `cfn-lint` validation of `infra/aws/**/*.yaml`;
    3. `.github/workflows/live-evals.yml:221-243`: zero active failure notification step (optional webhook/SNS or scheduled-failure alert) on `< 90%` failures;
    4. `.github/workflows/ci.yml:15-17`: `cancel-in-progress: true` cancels `main` pushes; `:58,61` + `backend/pyproject.toml:41-44` runs `tests/evals` twice redundantly *(plus cross-ref `F-28`: `ci.yml` still lacks `timeout-minutes` and `persist-credentials: false`)*.
- **Updated `file:line`**:
  - `.github/workflows/ci.yml:15-17,20,34,58,61,63,73,100-117`
  - `.github/workflows/live-evals.yml:221-243`
  - `backend/pyproject.toml:41-44`
- **Zero-Deferral Floor?**: **YES** (CI gate integrity — unbooted containers & unvalidated CFN templates pass CI green).
- **Exec**: **`[A!]`** *(upgraded from `[A]` — touches `.github/workflows/**`)*.
- **Concrete Minimal Fix**: In `ci.yml`: set `cancel-in-progress: ${{ github.ref != 'refs/heads/main' }}`, add `timeout-minutes` & `persist-credentials: false` to all 3 jobs, scope line 58 to `pytest -m "not live and not evals" -v`, add a `cfn-lint infra/aws/**/*.yaml` step, and in `docker-verify` run `docker compose up -d`, poll `http://127.0.0.1:8000/livez`, `/readyz`, and `http://127.0.0.1:3000/api/health`, then `docker compose down -v` under `if: always()`. In `live-evals.yml`: add an optional scheduled-failure alert step (`if: failure() && github.event_name == 'schedule'`) notifying via optional webhook/SNS secret without escalating `GITHUB_TOKEN` permissions.
- **Exact Files Touched**: `.github/workflows/ci.yml`, `.github/workflows/live-evals.yml`, `backend/tests/unit/test_infra_manifests.py`, `backend/tests/unit/test_observability_manifests.py`.

#### `F-75` — No `/livez` vs `/readyz` Probe Separation (Crash-Loop Trap), Ignored Runtime Health Signals & Unthrottled Public `/api/health` Amplification
- **Status on `a4fb906`**: **`Open`** *(verified offline on `a4fb906`: `GET /livez`=`404`, `GET /readyz`=`404`, `GET /health`=`200 ok` with open breakers & degraded rate limiter; line numbers shifted after `ccac775`/`9533820`)*
- **Updated `file:line`**:
  - `backend/src/commerce_ai/api/routes.py:944-974`
  - `backend/src/commerce_ai/api/middleware.py:25-27,284-286`
  - `frontend/src/app/api/health/route.ts:5-9`
  - `frontend/src/lib/proxy.ts:535-545,775-794`
  - `infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml:403,436-461,577,716-765`
  - `infra/aws/app-runner/cloudformation-apprunner.yaml:372,424`
  - `infra/docker/backend.Dockerfile:42-43`, `docker-compose.yml:61-72`
- **Zero-Deferral Floor?**: **YES** (`review-checklists.md §0` explicitly lists **"Separate `/livez` vs `/readyz`"** on the Zero-Deferral Floor!).
- **Exec**: **`[A!]`** (`frontend/src/lib/proxy.ts` + `infra/aws/**` CFN/WAF/manifests + API health endpoints).
- **Concrete Minimal Fix**:
  1. Add `GET/HEAD /livez` (pure process/event-loop `200`, zero external I/O) and `GET/HEAD /readyz` (short-TTL ~3–5s cached check of PG, Redis cache, `rate_limiter.is_degraded`, `daily_quota_store.is_degraded`, `spend_ledger` fail-closed state, and `circuit_breakers.snapshot()`; returns `503` when hard dependencies/startup are unready, `200` when ready) while upgrading `/health` to reflect those signals honestly without crashing.
  2. Wire Docker/ECS container/App Runner liveness strictly to `/livez` (preserving `INV-08` — Redis/PG outages never crash-loop containers!); wire Compose `depends_on` / rollout verification to `/readyz` (and decide explicitly in the `[A!]` bundle whether ECS ALB `BackendTargetGroup` uses `/livez` so global Redis degradation stays routable in degraded mode per `INV-08` while `/readyz` gates rollout/alarms, OR `/readyz` returning `503` only on local pool failure).
  3. Add 5-second in-memory response caching + single-flight coalescing inside `frontend/src/lib/proxy.ts:proxyHealthRequest` AND expand AWS WAFv2 rate-limit `ScopeDownStatement` (`cloudformation-ecs-waf.yaml:447-461`) from `/api/v1/` to `/api/` to protect `/api/health`.
- **Exact Files Touched**: `backend/src/commerce_ai/api/routes.py`, `backend/src/commerce_ai/api/schemas.py`, `backend/src/commerce_ai/api/middleware.py`, `frontend/src/app/api/health/route.ts`, `frontend/src/lib/proxy.ts`, `infra/docker/backend.Dockerfile`, `docker-compose.yml`, `infra/aws/app-runner/cloudformation-apprunner.yaml`, `infra/aws/app-runner/apprunner-backend.yaml`, `infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml`, `infra/aws/ecs-fargate/task-definition-backend.json`, `infra/aws/RUNBOOK.md`, tests.

#### `F-76` — Probe Timing & Command Defects Across ECS, ALB & Compose (`300s` Deregistration Delay, `StartPeriod: 15s`, `pg_isready` Socket Race)
- **Status on `a4fb906`**: **`Open`** *(ECS CFN lines shifted +10 after `a18727a`)*
- **Updated `file:line`**:
  - `infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml:338-353,394-409,574-581,630-637`
  - `infra/aws/ecs-fargate/task-definition-backend.json:123-132`, `task-definition-frontend.json:65-74`
  - `infra/docker/backend.Dockerfile:42-43`
  - `docker-compose.yml:11-16,61-72`
  - `backend/src/commerce_ai/main.py:165-350`
- **Zero-Deferral Floor?**: **YES** (`300s` ALB deregistration delay stalls emergency rollbacks > 6 min and tight `StartPeriod: 15s` risks boot-kill loops on slow cold starts).
- **Exec**: **`[A!]`** *(upgraded from `[A]` — touches `infra/aws/**`)*.
- **Concrete Minimal Fix**: In `cloudformation-ecs-waf.yaml`: add `TargetGroupAttributes` `deregistration_delay.timeout_seconds: "30"` on both TGs, set `HealthCheckIntervalSeconds: 10`, `UnhealthyThresholdCount: 2`, add `HealthCheckGracePeriodSeconds: 45` on both ECS services (cross-ref `F-56`), sync ECS container `HealthCheck` commands (`assert resp.status == 200` on `/livez`, `AbortSignal.timeout(3000)` on frontend), and raise `StartPeriod` to `30` (plus `--start-period=30s` in `backend.Dockerfile` and `task-definition-*.json`). In `docker-compose.yml:12`: add `-h 127.0.0.1` to `pg_isready`.
- **Exact Files Touched**: `infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml`, `infra/aws/ecs-fargate/task-definition-backend.json`, `infra/aws/ecs-fargate/task-definition-frontend.json`, `infra/docker/backend.Dockerfile`, `docker-compose.yml`, `backend/tests/unit/test_infra_manifests.py`.

#### `F-77` — Dead CloudWatch `Tier2CountFilter` vs Emitted `"rule_fallback"` + Input-Guardrail Refusals Mislabeled `"tier0"`
- **Status on `a4fb906`**: **`Open`** *(lines shifted in `routes.py`, `intent.py`, `cloudformation-observability.yaml`)*
- **Updated `file:line`**:
  - `infra/aws/observability/cloudformation-observability.yaml:156-166,574-586`
  - `backend/src/commerce_ai/domain/models.py:667`
  - `backend/src/commerce_ai/agent/intent.py:192,208,242,300,340,354`
  - `backend/src/commerce_ai/api/routes.py:372-374`
  - `backend/src/commerce_ai/agent/graph.py:513-522`
  - `backend/tests/unit/test_observability_manifests.py:178,207`
- **Zero-Deferral Floor?**: **No** (Dashboard Widget 4 accuracy Major — blind to `"rule_fallback"` during LLM outages/spend-cap mode).
- **Exec**: **`[A]` (backend) + `[A!]` (CFN)** *(upgraded from `[A]` — touches `infra/aws/observability/cloudformation-observability.yaml`)*.
- **Concrete Minimal Fix**: Replace `Tier2CountFilter` (`$.tier = "tier2"`) with `RuleFallbackCountFilter` (`$.tier = "rule_fallback"` -> `RuleFallbackTurnCount`) and update Widget 4 in `cloudformation-observability.yaml`. Set `"tier_used": "guardrail"` in `graph.py:_node_guard` (`:513-522`) so refused turns do not inflate `Tier0TurnCount`.
- **Exact Files Touched**: `infra/aws/observability/cloudformation-observability.yaml`, `backend/src/commerce_ai/agent/graph.py`, `backend/src/commerce_ai/api/routes.py`, `backend/tests/unit/test_observability_manifests.py`, `backend/tests/unit/test_feedback_and_turn_log.py`.

#### `F-78` — Circuit Breaker & Provider Health Observability Blind Spots
- **Status on `a4fb906`**: **`Open`** *(verified offline: `F78_LF_BREAKERS: False`)*
- **Updated `file:line`**:
  - `backend/src/commerce_ai/domain/resilience.py:173-239`
  - `infra/aws/observability/cloudformation-observability.yaml:180-190,395-411,669-684`
  - `backend/src/commerce_ai/api/routes.py:371,553-702`
  - `backend/src/commerce_ai/api/errors.py:119-145`
  - `backend/src/commerce_ai/domain/models.py:577-609`
  - `backend/src/commerce_ai/adapters/observability/langfuse.py:124-174`
- **Zero-Deferral Floor?**: **No** (Major provider-health alerting gap — Serper breaker trips on `/api/v1/search` never trigger `CircuitBreakerOpenAlarm`).
- **Exec**: **`[A]` (backend) + `[A!]` (CFN)** *(upgraded from `[A]` — touches `infra/aws/observability/cloudformation-observability.yaml`)*.
- **Concrete Minimal Fix**: Emit structured `circuit_breaker_transition` log (`provider`, `from_state`, `to_state`) on transitions using pure stdlib `logging` (`extra={...}`, preserving `INV-02` via Stage 1B's `ExtraAdder()`); emit `direct_search_completed` in `routes.py:direct_search` (also closing `F-46`); include `breaker_states` on `TurnTraceRecord` & Langfuse metadata; switch `CircuitBreakerOpenFilter` in `cloudformation-observability.yaml` to `{ $.event = "circuit_breaker_transition" && $.to_state = "open" }` (plus optional per-provider count filters for `gemini`/`groq`/`serper`).
- **Exact Files Touched**: `backend/src/commerce_ai/domain/resilience.py`, `backend/src/commerce_ai/domain/models.py`, `backend/src/commerce_ai/agent/graph.py`, `backend/src/commerce_ai/adapters/observability/langfuse.py`, `backend/src/commerce_ai/api/routes.py`, `backend/src/commerce_ai/api/turn_logging.py`, `infra/aws/observability/cloudformation-observability.yaml`, tests.

#### `F-79` — Missing Per-Stage Latency, Fabricated `0ms` Langfuse Spans, Silent HTTP `207` Drop, Legacy `usage` & **Dropped `reasoning_tokens`**
- **Status on `a4fb906`**: **`Open`** *(re-verified offline on `a4fb906`: `F79_LF_SPAN_ZERO: True`, `GEN_SAME_END: True`, `HAS_USAGE_DETAILS: False`, and **NEW Stage 1B→2 gap `HAS_REASONING_TOKENS: False`**!)*
- **Updated `file:line`**:
  - `backend/src/commerce_ai/adapters/observability/langfuse.py:181-241,280-290,322-328`
  - `backend/src/commerce_ai/agent/graph.py:1148-1275`
  - `backend/src/commerce_ai/api/turn_logging.py:42-116`
  - `backend/src/commerce_ai/domain/models.py:553-609`
- **Zero-Deferral Floor?**: **No** (Major trace quality & Langfuse ingestion integrity; violates `review-checklists.md §4.5` stage latencies & reasoning tokens).
- **Exec**: **`[A]`** *(ONLY pure `[A]` finding in Lens 2.4 — zero Sensitive Areas touched!)*.
- **Concrete Minimal Fix**: Measure per-node durations (`stage_latencies_ms`) and UTC start/end timestamps in `graph.py:run_turn` and attach to `TurnTraceRecord` & `emit_chat_turn_completed_log`; compute real sequential `startTime`/`endTime` for LLM generations and `catalog_and_ranking` spans in `langfuse.py`; emit `usageDetails` including `cached_input` and `reasoning` (`call.reasoning_tokens`); propagate `tokens_reasoning` onto `ChatTurnResult` & `turn_logging.py`; parse HTTP `207 Multi-Status` JSON response in `_post_batch` (`langfuse.py:322-328`) and log scrubbed warnings for non-empty `errors`.
- **Exact Files Touched**: `backend/src/commerce_ai/domain/models.py`, `backend/src/commerce_ai/agent/graph.py`, `backend/src/commerce_ai/adapters/observability/langfuse.py`, `backend/src/commerce_ai/api/turn_logging.py`, `backend/tests/unit/test_observability.py`, `backend/tests/integration/test_observability_pipeline.py`.

#### `F-80` — §3.10 Dashboard & Trace Schema Gaps (Hit vs Miss Latency, Token/Per-Model Metrics, Widget 5 Denominator & Langfuse Intent/Offers)
- **Status on `a4fb906`**: **`Open`** *(verified offline: `F80_LF_INTENT_KEYS: ['intent_query', 'used_rule_intent_fallback']`; plus `tokens_reasoning` omitted from `turn_logging.py`)*
- **Updated `file:line`**:
  - `infra/aws/observability/cloudformation-observability.yaml:85-94,108-131,522-566,588-626`
  - `backend/src/commerce_ai/api/turn_logging.py:42-128`
  - `backend/src/commerce_ai/adapters/observability/langfuse.py:146-174`
  - `infra/aws/RUNBOOK.md:321`
- **Zero-Deferral Floor?**: **No** (Major dashboard/SLO observability gap — cannot distinguish `<= 300ms` cache-hit SLO from `<= 3.0s` cache-miss SLO on CloudWatch Dashboard).
- **Exec**: **`[A]` (backend) + `[A!]` (CFN)** *(upgraded from `[A]` — touches `infra/aws/observability/cloudformation-observability.yaml`)*.
- **Concrete Minimal Fix**: Emit `llm_model`, `tokens_cached_in`, `tokens_reasoning`, `top_offers_count`, `action` on `chat_turn_completed` and `llm_model` on `spend_recorded`; attach sanitized `intent` constraints & compact top-offer summaries to Langfuse metadata (`langfuse.py:146-174`); in `cloudformation-observability.yaml`, add `CacheHitLatencyFilter` / `CacheMissLatencyFilter`, split L1 vs L2 curves in Widget 3, add `LlmTurnCountFilter` (`$.llm_calls >= 1`) as Widget 5's denominator, and add `TokensIn`/`TokensOut` filters + dashboard widget.
- **Exact Files Touched**: `backend/src/commerce_ai/api/turn_logging.py`, `backend/src/commerce_ai/api/routes.py`, `backend/src/commerce_ai/agent/graph.py`, `backend/src/commerce_ai/domain/models.py`, `backend/src/commerce_ai/adapters/observability/langfuse.py`, `infra/aws/observability/cloudformation-observability.yaml`, tests.

---

### Minors (`4`)

#### `F-81` — Duplicate Access/Probe/`httpx` Log Noise, Unsynced Sale-Day Obs Spend Cap, Unencrypted SNS & Single-Axis Mixed Widgets
- **Status on `a4fb906`**: **`Open`** *(confirmed live offline: `httpx` & `/health` emit `INFO`)*
- **Updated `file:line`**:
  - `infra/docker/backend.Dockerfile:45`
  - `backend/src/commerce_ai/api/middleware.py:138-145`
  - `backend/src/commerce_ai/adapters/observability/logging.py:264-269`
  - `infra/aws/observability/cloudformation-observability.yaml:51-60,606-626,686-703`
  - `infra/aws/RUNBOOK.md:341`
- **Zero-Deferral Floor?**: **No** *(Deferral-eligible non-floor Minor, though cheap to bundle into `OPS-C` / `OPS-D2`)*.
- **Exec**: **`[A]` (backend/Docker) + `[A!]` (CFN & `RUNBOOK.md`)** *(upgraded from `[A]`)*.
- **Concrete Minimal Fix**: Add `--no-access-log` to `backend.Dockerfile:45`; log `/health`/`/livez`/`/readyz` at `DEBUG` in `middleware.py:138-145`; quiet `httpx`/`httpcore` loggers to `WARNING` in `logging.py`; add optional `AlertTopicKmsKeyId` (`Condition`) & right Y-axis for `%` curves in Widgets 6 & 10; note syncing `DailySpendCapUsd` in `RUNBOOK.md:341`.
- **Exact Files Touched**: `infra/docker/backend.Dockerfile`, `backend/src/commerce_ai/api/middleware.py`, `backend/src/commerce_ai/adapters/observability/logging.py`, `infra/aws/observability/cloudformation-observability.yaml`, `infra/aws/RUNBOOK.md`.

#### `F-82` — Health Probe Polish (`/` vs `/api/livez`, Public Stack Fingerprinting, `5000ms` Timeout Margin, `Cache-Control: no-store`, `HEAD 405`)
- **Status on `a4fb906`**: **`Open`** *(verified offline: `CC: None`, `HEAD /health`=`405`, internal backends exposed)*
- **Updated `file:line`**:
  - `infra/docker/frontend.Dockerfile:54`, `docker-compose.yml:93`
  - `infra/aws/app-runner/cloudformation-apprunner.yaml:424`
  - `infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml:347,633`
  - `frontend/src/app/api/health/route.ts:1-25`, `frontend/src/lib/proxy.ts:15,677-680,775-794`
  - `frontend/src/components/shell/HealthBadge.tsx:36`
  - `backend/src/commerce_ai/api/routes.py:944-974`
- **Zero-Deferral Floor?**: **No** *(Non-floor Minor; trivial to fold directly into `F-75` in Cluster `OPS-B`!)*.
- **Exec**: **`[A!]`** *(upgraded from `[A]` — touches `frontend/src/lib/proxy.ts` & `infra/aws/**`)*.
- **Concrete Minimal Fix**: Add `GET/HEAD /api/livez` in Next.js and point frontend probes there; lower `HEALTH_TIMEOUT_MS` from `5_000` to `3_500`; redact internal `app_env`/`catalog_mode`/`llm_mode`/`cache_backend`/`session_backend` from public `/api/health` in `NODE_ENV=production` (updating `HealthBadge.tsx:36` tooltip safely); add `Cache-Control: no-store`, `HEAD` support, and `settings.app_release` on backend health endpoints.
- **Exact Files Touched**: `frontend/src/app/api/livez/route.ts` *(new)*, `frontend/src/app/api/health/route.ts`, `frontend/src/lib/proxy.ts`, `frontend/src/components/shell/HealthBadge.tsx`, `backend/src/commerce_ai/api/routes.py`, `infra/docker/frontend.Dockerfile`, `docker-compose.yml`, `infra/aws/app-runner/cloudformation-apprunner.yaml`, `infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml`.

#### `F-83` — Omitted Operational CFN Vars, `observability/factory.py` Cost Param, False `vLLM`/`Ollama` Claim & Build-Time SSE Flag
- **Status on `a4fb906`**: **`Partially Fixed`**
  - ✅ **Fixed in Stage 1B (`a18727a`)**: `EXPLAIN_MODE: template` added to `cloudformation-apprunner.yaml:331-332` and `cloudformation-ecs-waf.yaml:539-540` (hardcoded; still absent from `apprunner-backend.yaml` & `task-definition-backend.json`).
  - ❌ **Remaining Open (4/5 sub-items)**: (1) Both CFN templates omit `LLM_PRIMARY_MODEL`, `LLM_FALLBACK_MODEL`, `LANGFUSE_HOST`, `SERPER_NUM_RESULTS` parameters; (2) `observability/factory.py:42-49` omits `serper_cost_per_call_usd=settings.serper_cost_per_call_usd`; (3) `RUNBOOK.md:256` falsely claims `vLLM`/`Ollama` works without code edits (`llm/factory.py:15` allows only `gemini`/`groq`/`openai` with no `base_url`) and `:189` recommends registering placeholder `task-definition-*.json` directly; (4) `NEXT_PUBLIC_CHAT_STREAMING` is build-time inlined (`frontend/src/lib/api.ts:232-234`, `frontend.Dockerfile:22-28`).
- **Updated `file:line`**:
  - `infra/aws/app-runner/cloudformation-apprunner.yaml:324-351`, `apprunner-backend.yaml:43-55`
  - `infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml:532-559`, `task-definition-backend.json:50-85`
  - `infra/aws/RUNBOOK.md:189,256`
  - `backend/src/commerce_ai/adapters/llm/factory.py:15,52-81`
  - `backend/src/commerce_ai/adapters/observability/factory.py:42-49`
  - `frontend/src/lib/api.ts:232-234`, `infra/docker/frontend.Dockerfile:22-28`
- **Zero-Deferral Floor?**: **No** *(Non-floor Minor; note CFN `LlmPrimaryModel`/`LlmFallbackModel` parameterization directly supports Wave 1 `F-97` routing changes; sub-item #4 runtime SSE kill switch is a clean `spec/deferrals.md` candidate if human approves)*.
- **Exec**: **`[A]` (backend/FE) + `[A!]` (CFN & `RUNBOOK.md`)** *(upgraded from `[A]`)*.
- **Concrete Minimal Fix**: Parameterize `LlmPrimaryModel`, `LlmFallbackModel`, `LangfuseHost`, `SerperNumResults`, `ExplainMode` in both CFN templates (syncing `apprunner-backend.yaml` & `task-definition-backend.json`); pass `serper_cost_per_call_usd=settings.serper_cost_per_call_usd` in `observability/factory.py:42-49`; correct `RUNBOOK.md:189,256`. *(Runtime SSE kill switch: optional or human-approved deferral to `spec/deferrals.md`.)*
- **Exact Files Touched**: `infra/aws/app-runner/cloudformation-apprunner.yaml`, `apprunner-backend.yaml`, `infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml`, `task-definition-backend.json`, `infra/aws/RUNBOOK.md`, `backend/src/commerce_ai/adapters/observability/factory.py`.

#### `F-84` — Regionless Global IAM `RoleName`s & Unbounded Tagged ECR Image Retention
- **Status on `a4fb906`**: **`Open`** *(lines shifted +10 after `a18727a`)*
- **Updated `file:line`**:
  - `infra/aws/app-runner/cloudformation-apprunner.yaml:147-151,162-166,171,203,232`
  - `infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml:241,272,286,298`
- **Zero-Deferral Floor?**: **No** *(Non-floor Minor; multi-region DR is Public-tier per `CONV §6`, but fixing both items takes 5 lines inside `F-65`'s `OPS-A` pass; also deferral-eligible if human prefers untouched IAM names)*.
- **Exec**: **`[A!]`** *(upgraded from `[A]` — touches `infra/aws/**` IAM & ECR policies)*.
- **Concrete Minimal Fix**: Append `-${AWS::Region}` to all 7 explicit IAM `RoleName`s (syncing `apprunner-*.yaml` & `task-definition-*.json` examples) and add a priority-2 ECR lifecycle rule expiring tagged images beyond the 20 most recent inside `infra/aws/shared/cloudformation-ecr.yaml` (`F-65`).
- **Exact Files Touched**: `infra/aws/shared/cloudformation-ecr.yaml`, `infra/aws/app-runner/cloudformation-apprunner.yaml`, `infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml`, `backend/tests/unit/test_infra_manifests.py`.

---

## 6. Recommended Root-Cause Clusters & Execution Waves (`<= 10` per Wave)

Designed for **strict file-ownership disjointness** (zero parallel merge conflicts on CFN/runbook files) and **minimum `[A!]` approval bundles** (**4 clean `[A!]` bundles** + **1 pure `[A]` bundle**):

| Cluster | Wave | Exec | Findings Covered (`<= 10`) | Strictly Owned Files | Cross-Lens Coordination (Single-Pass CFN/Docs) |
|:---|:---:|:---:|:---|:---|:---|
| **`OPS-B`** | **Wave 1/2** | **`[A!]`** | `F-75` (M, app/BFF), `F-82` (m, app/BFF) — **2** | `backend/src/commerce_ai/api/{routes,schemas,middleware}.py`, `frontend/src/app/api/{health,livez}/route.ts`, `frontend/src/lib/proxy.ts`, `frontend/src/components/shell/HealthBadge.tsx` + tests | Lands `/livez` & `/readyz` before `OPS-A` wires Docker/CFN probes; coordinate `proxy.ts` with Lens 2.1 `F-07`/`F-10` & Lens 2.3 `F-55`. |
| **`OPS-A`** | **Wave 1/2** | **`[A!]`** | `F-65` (B), `F-68` (M), `F-76` (M), `F-84` (m) + compute-CFN halves of `F-66`, `F-70`, `F-71`, `F-73`, `F-75`, `F-82`, `F-83` — **6 primary** | `infra/aws/shared/cloudformation-ecr.yaml` *(new)*, `infra/aws/app-runner/*`, `infra/aws/ecs-fargate/*`, `infra/docker/{backend,frontend}.Dockerfile`, `docker-compose.yml`, `backend/src/commerce_ai/config/settings.py` + manifest/config tests | **Single unified compute-CFN `[A!]` pass** — coordinate with Lens 2.1 `F-02` (`SESSION_SIGNING_SECRET`), `F-19`, `F-24` & Lens 2.3 `F-56` so each compute CFN file is edited & approved **once**. |
| **`OPS-C1`** | **Wave 2** | **`[A]`** | `F-79` (M, full) + backend halves of `F-67`, `F-73`, `F-77`, `F-78`, `F-80`, `F-81`, `F-83` — **8** | `backend/src/commerce_ai/domain/{resilience,models}.py`, `agent/{graph,response_cache}.py`, `adapters/catalog/cached_provider.py`, `adapters/observability/{langfuse,logging,factory}.py`, `api/{turn_logging,sse}.py` + tests | Pure `[A]` (zero Sensitive Areas); coordinate `langfuse.py` with Lens 2.3 `F-49` (async queue) & Lens 2.2 `F-46`. |
| **`OPS-C2`** | **Wave 2** | **`[A!]`** | `F-66` (M, obs), `F-67` (M, CFN), `F-73` (M, obs), `F-77` (M, CFN), `F-78` (M, CFN), `F-80` (M, CFN), `F-81` (m, CFN) — **7** | `infra/aws/observability/cloudformation-observability.yaml`, `backend/tests/unit/test_observability_manifests.py` | **Single unified observability-CFN `[A!]` pass** — coordinate with Lens 2.3 `F-62` (Widget 6 24× fix). |
| **`OPS-D1`** | **Wave 2** | **`[A!]`** | `F-69` (M, CD), `F-74` (M, 4/5 open) — **2** | `.github/workflows/{ci,live-evals,release}.yml` + workflow tests | Coordinate with Lens 2.1 `F-28` (`timeout-minutes`, `persist-credentials: false`) & `F-29` (optional SCA job). |
| **`OPS-D2`** | **Wave 2** | **`[A!]` + `[H]`** | `F-69` (runbook), `F-70` (runbook/params), `F-71` (M + `[H]` on-call), `F-72` (M + `[H]` Stage 4.3 restore), Stage 1B doc sync (`RUNBOOK.md`, `sdd-profile.md`) — **4 + doc sync** | `infra/aws/RUNBOOK.md`, `infra/aws/*/params-*.example.json`, `spec/sdd-profile.md` | Coordinate with Lens 2.1 `F-18` (RDS/Redis security baseline), Lens 2.3 `F-60` (Closed-Beta `10–20 RPS` Locust profile) & Lens 2.5 `F-91`. |

### Optional Controlled Deferral Candidates (`spec/deferrals.md` — Non-Floor Minors Only, Requires Explicit Human Approval)
- **`F-83` (sub-item #4 only)**: Runtime SSE kill switch replacing build-time `NEXT_PUBLIC_CHAT_STREAMING` (fix CFN model params, `observability/factory.py`, and `RUNBOOK.md` in-stage).
- **`F-81`** *(optional)*: SNS KMS encryption & dual-axis Widget 6/10 polish (though trivial inside `OPS-C2`).
- **`F-84`** *(optional)*: Region-suffixed IAM `RoleName`s (Public-tier multi-region DR; trivial 5-line fix inside `OPS-A`).
- **Strictly Non-Deferrable (Floor / Majors)**: `F-65`–`F-80` and `F-82` (coupled with `F-75`).

### Verification Traps to Enforce in Stage 2 Wave Reviews
1. **`F-66` Cross-Template Drift**: Assert `cloudformation-observability.yaml` default `Environment` and `BackendLogGroupName` match `cloudformation-ecs-waf.yaml` `BackendLogGroup` verbatim in unit tests.
2. **`F-75` `INV-08` Crash-Loop Trap**: Never wire container restart liveness (`HEALTHCHECK` / ECS `HealthCheck` / App Runner) to `/readyz` returning `503` on Redis/PG outages — container liveness MUST stay on `/livez`.
3. **`F-78` `INV-02` Purity**: Keep `domain/resilience.py` free of vendor SDKs (`structlog` or `boto3`); emit transition events via stdlib `logging` `extra={...}` (captured by Stage 1B `ExtraAdder()`) or an injected callback.
4. **`F-68` Prod Validator vs Dev/Test Suite**: Reject `auto`/`seed`/`fake` strictly in `app_env == "production"` so offline `development` tests (`INV-07`) remain 100% green and `< 30 s`.
5. **`F-74` CI `docker-verify` Runtime**: Ensure `docker-verify` boots containers with offline `auto` defaults (zero external API keys) and always tears down volumes (`docker compose down -v`).
