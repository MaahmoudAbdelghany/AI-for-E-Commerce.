# AI for E-Commerce

**AI for E-Commerce** is an API-first, Arabic-first (`RTL`) and English regional shopping advisor and deterministic value-comparison engine covering **Egypt (`EG`, `EGP`)**, **Saudi Arabia (`SA`, `SAR`)**, and the **United Arab Emirates (`AE`, `AED`)** across **Noon** and **Amazon**.

Instead of relying on an LLM to do price math or sift through noisy listings, the system pairs a bounded `LangGraph` conversational agent with a deterministic Python **Top-3 Value Scoring Engine** (normalized price + Bayesian confidence-adjusted rating + two-stage bilingual anti-accessory and price-outlier filtering). Every product title, price, currency, rating, review count, store attribution, and outbound purchase URL is strictly grounded in verified `CatalogProvider` data—with **zero fabricated offers** (`INV-05`) and **zero storefront scraping** (`INV-06`).

---

## Project Status

- **Implementation:** Roadmap **Phases 1–6 (15 features)** are implemented and merged on `main` (see [`spec/roadmap.md`](spec/roadmap.md) and [`CHANGELOG.md`](CHANGELOG.md)).
- **Release Stage:** Release candidate **`v0.1.0-rc3`** is an **invite-only closed-beta** candidate (`EG` / `SA` / `AE`, `<= 200` invited testers, `$5.00/day` default spend cap) undergoing pre-launch readiness verification and has **not yet been publicly released**.
- **Verification Scope:** The offline automated quality, security/CVE, unit/integration, frontend, container, and golden Arabic/English evaluation suites pass 100% offline without external API keys. Three non-floor GA-scale Minors are tracked explicitly in [`spec/deferrals.md`](spec/deferrals.md) (`3/10` within Standard cap; `F-58` is scoped as `N/A — Closed Beta §0; GA launch gate`). External provider billing caps, monitored support/on-call inbox configuration, AWS staging rehearsal, and regional legal counsel review (for public launch) remain operator `[H]` sign-off gates.

---

## Architecture at a Glance

```mermaid
flowchart TD
    Browser["Shopper Browser (Arabic RTL / English LTR)"] --> BFF["Next.js 15 BFF (RTL UI, Beta Invite Gate & HttpOnly Per-Market Session Proxy)"]
    BFF -->|"Same-origin /api/v1/*, /api/livez & /api/health"| API["FastAPI Gateway (/chat, /chat/stream SSE, /search, /feedback, DELETE /session, /markets, /livez, /readyz)"]

    subgraph Core["Hexagonal Python Core (commerce_ai)"]
        API --> Guard["Input Guardrails, Signed Sessions, Keyed-HMAC Privacy, Quotas & Fail-Closed Spend Cap"]
        Guard --> Agent["Bounded LangGraph Agent (max 2 LLM calls/turn, Tier-0 Router, 3s Deadline)"]
        Agent --> Ranker["Deterministic Top-3 Value Scorer and Anti-Accessory Filter"]
    end

    subgraph Adapters["Pluggable Infrastructure Adapters"]
        Agent --> LLM["ModelRouterLLMClient (Groq gpt-oss-20b primary + Gemini 2.5 Flash Lite fallback / FakeLLMClient)"]
        Agent --> Cache["L1/L2 Cache (Redis 7 / InMemoryTTLCache + Distributed Single-Flight Lock)"]
        Cache --> Catalog["CatalogProvider (SeedCatalogProvider offline / SerperShoppingProvider num=10 live)"]
        Agent --> Sessions["SessionRepository (PostgreSQL 16 / SQLite + In-Memory Fallback)"]
        Core --> Obs["Observability (Async Langfuse Traces & Cost + structlog JSON + CloudWatch)"]
    end
```

### Key Architectural Properties

- **Next.js 15 BFF Proxy & Closed-Beta Gate:** Serves the Arabic-first (`RTL`) / English (`LTR`) chat and side-by-side Top-3 comparison workspace with bilingual in-app Privacy, Terms, Cookie/`localStorage`, and Non-Affiliation disclosures, keeps backend HMAC-signed per-market (`EG`/`SA`/`AE`) session tokens inside an `HttpOnly; SameSite=Lax` cookie (`commerce_ai_sessions`), supports opt-in invite-code gating (`BETA_ACCESS_ENABLED`, `commerce_ai_beta_access`), and forwards unbuffered SSE streams on `/api/v1/chat/stream`.
- **Bounded LangGraph Workflow (`INV-04`):** Caps every turn at `<= 2` LLM calls (Call #1 structured intent + scope classification routed to `groq/openai/gpt-oss-20b` `0.85s` primary -> `gemini/gemini-2.5-flash-lite` `0.75s` fallback; Call #2 optional summary disabled by default via `EXPLAIN_MODE=template`), preceded by a `< 5 ms`, `0`-token Tier-0 deterministic router, protected by a `3.0 s` deadline budget and per-container circuit breakers (`Groq`, `Gemini`, `Serper` `2.2s` / `num=10`).
- **Deterministic Top-3 Value Scoring (`INV-03`):** Computes composite value scores in pure Python (`w_price = 0.55`, `w_rating = 0.45`, Bayesian prior `m = 25`, `C = 4.0`, conservative unrated prior `3.4`) after bilingual anti-accessory filtering (preserving bundled-in-box listings) and median price-floor/ceiling outlier rejection (`0.15x` / `3.0x`).
- **Strict Grounding, Safety & Privacy (`INV-05`, `INV-09`):** Input and output guardrails enforce a 6-rule Never-Say policy across `/chat`, `/chat/stream`, and `/search`, sanitize external offer titles and allowlist image CDNs, pseudonymize sessions and client IPs (IPv6 `/64`) via domain-separated keyed HMAC (`TELEMETRY_HMAC_KEY`), support explicit session erasure via `DELETE /api/v1/session`, and never accept or store payments, credit cards, passwords, or government IDs.

### FastAPI Endpoints

| Method | Path | Purpose |
|:---|:---|:---|
| `POST` | `/api/v1/chat` | Bounded conversational shopping turn returning Top-3 grounded offers and telemetry |
| `POST` | `/api/v1/chat/stream` | Progressive Server-Sent Events (`intent` -> `offers` -> `summary` -> `done`/`error`) |
| `POST` | `/api/v1/search` | Zero-LLM direct catalog search with input guardrails, deterministic Top-3 ranking, and optional session/feedback binding |
| `POST` | `/api/v1/feedback` | Session-bound 👍/👎 answer feedback (Chat & Direct Search) logged to Langfuse scores and `structlog` |
| `DELETE` | `/api/v1/session` | Authenticated, rate-limited server-side session erasure (`204 No Content`, `Cache-Control: no-store`) |
| `GET` | `/api/v1/markets` | Supported regional markets (`EG`, `SA`, `AE`), currencies, and store metadata |
| `GET` / `HEAD` | `/livez` | Pure process liveness probe (zero external I/O; prevents Redis/PG crash-loops per `INV-08`) |
| `GET` / `HEAD` | `/readyz` | Cached dependency readiness probe (PostgreSQL, Redis, fail-closed `SpendLedger`, breakers; `200`/`503`) |
| `GET` / `HEAD` | `/health` | Secret-free runtime diagnostics (internal metadata redacted at public `/api/health` in production) |

---

## Repository Structure

```text
.
├── backend/
│   ├── pyproject.toml                  # Python 3.11+ dependencies, ruff, mypy, pytest & loadtest group
│   ├── .env.example                    # Complete documented AppSettings & SCORING__* template (no secrets)
│   ├── loadtest/
│   │   └── locustfile.py               # Offline mock-provider Locust load test (beta 10-20 RPS / GA 120 RPS)
│   ├── src/commerce_ai/
│   │   ├── main.py                     # FastAPI app factory, lifespan wiring & middleware
│   │   ├── config/                     # pydantic-settings, market registry, scoring config
│   │   ├── domain/                     # Pure models, ports/protocols, ranking math, pricing, telemetry, resilience
│   │   ├── agent/                      # LangGraph workflow, Tier-0 router, prompts, guardrails, L2 cache
│   │   ├── adapters/                   # catalog, llm, cache, lock, session, quota, ratelimit, observability
│   │   ├── api/                        # /api/v1/* routes, SSE streaming, schemas, error handling
│   │   └── ops/                        # Pre-sale L1 cache warmer (commerce_ai.ops.warm_cache)
│   └── tests/
│       ├── unit/                       # Ranking math, guardrails, manifests, resilience, config
│       ├── integration/                # FastAPI endpoints, LangGraph flows, cache/session/quotas
│       └── evals/                      # Golden Arabic/English offline evals + opt-in live eval suite
├── frontend/
│   ├── package.json                    # Next.js 15, React 19, TypeScript 5.8, Tailwind CSS 4, Vitest
│   ├── .env.example                    # Documented frontend BFF, beta gate & support email variables
│   └── src/
│       ├── app/                        # App Router pages & /api/v1/[...path], /api/livez, /api/health, /api/beta-access
│       ├── components/                 # RTL shell, legal/beta disclosures, chat workspace, Top-3 OfferCard grid
│       ├── context/                    # Per-market client session state (24h localStorage TTL) & UI preferences
│       └── lib/                        # Typed API/SSE client, BFF proxy, beta-access, contracts, i18n, storage
├── infra/
│   ├── docker/                         # Non-root multi-stage backend.Dockerfile & frontend.Dockerfile
│   └── aws/
│       ├── shared/                     # Bootstrap env-agnostic IMMUTABLE ECR repositories (cloudformation-ecr.yaml)
│       ├── app-runner/                 # Topology A: AWS App Runner CloudFormation (split VPC + WAFv2)
│       ├── ecs-fargate/                # Topology B: AWS ECS Fargate + ALB + WAFv2 CFN & reference task defs
│       ├── observability/              # Zero-IAM CloudWatch dashboard, alarms, budgets & SNS CloudFormation
│       └── RUNBOOK.md                  # Operator handover, RDS/Redis security & backup, rotation & Sale-Day Playbook
├── spec/                               # Spec-Driven Development source of truth (+ spec/deferrals.md)
├── .github/workflows/
│   ├── ci.yml                          # Offline backend, frontend, SCA, cfn-lint, golden eval & container smoke gate
│   ├── live-evals.yml                  # Fail-loud weekly/manual Groq & Gemini live eval gate + failure issue alert
│   └── release.yml                     # OIDC linux/amd64 ECR image build & immutable @sha256 digest publisher
├── docker-compose.yml                  # Full local stack (PostgreSQL 16, Redis 7, backend, frontend)
└── CHANGELOG.md                        # Stakeholder & engineering release changelog
```

---

## Quick Start (Local Development)

### Prerequisites

- **Python `3.11+`** and **[`uv`](https://docs.astral.sh/uv/)** (`0.13+`)
- **Node.js `24+`** and **`npm`**
- **Optional:** Docker Desktop / Docker Engine with Compose v2 (for full PostgreSQL 16 + Redis 7 parity)

### 1. Backend Setup (100% Offline by Default)

Copy the environment template, install dependencies, and start the FastAPI server on port `8000`:

```bash
# macOS / Linux
cp backend/.env.example backend/.env
```

```powershell
# Windows PowerShell
Copy-Item backend\.env.example backend\.env
```

```bash
uv sync --directory backend --all-extras --dev
uv run --directory backend uvicorn commerce_ai.main:app --reload --port 8000
```

> [!NOTE]
> The backend runs **100% offline out of the box** without any external API keys. With `SERPER_API_KEY`, `GROQ_API_KEY`, and `GEMINI_API_KEY` left empty, `CATALOG_MODE=auto` resolves to `SeedCatalogProvider` (curated `EG`/`SA`/`AE` Noon & Amazon fixtures), `LLM_MODE=auto` uses rule-based intent parsing + bilingual templates (`EXPLAIN_MODE=template`), `BETA_ACCESS_ENABLED=false`, caching defaults to `InMemoryTTLCache`, and sessions persist in local SQLite (`commerce_ai.db`).

### 2. Frontend Setup

In a second terminal, copy the frontend environment template, install locked dependencies, and launch Next.js on `http://localhost:3000`:

```bash
# macOS / Linux
cp frontend/.env.example frontend/.env.local
```

```powershell
# Windows PowerShell
Copy-Item frontend\.env.example frontend\.env.local
```

```bash
npm --prefix frontend ci
npm --prefix frontend run dev
```

*(On Windows PowerShell with a restricted execution policy, invoke `npm.cmd` instead of `npm`.)*

Open **`http://localhost:3000`** to use the Arabic (`RTL`) / English (`LTR`) shopping interface.

### 3. Docker Compose (Full Local Stack)

To run the containerized `backend`, `frontend`, **PostgreSQL 16**, and **Redis 7** stack together (also zero-key offline by default):

```bash
docker compose up --build
```

- Frontend: `http://localhost:3000` (liveness: `http://localhost:3000/api/livez`; readiness proxy: `http://localhost:3000/api/health`)
- Backend: `http://localhost:8000` (liveness: `http://localhost:8000/livez`; readiness: `http://localhost:8000/readyz`)
- Clean teardown with volumes: `docker compose down -v`

---

## Important Configuration, Closed-Beta Access & Security Caveats

### Next.js BFF Proxy & `NEXT_PUBLIC_API_BASE_URL` Warning

> [!WARNING]
> **Leave `NEXT_PUBLIC_API_BASE_URL` unset in standard BFF deployments.**
>
> When `NEXT_PUBLIC_API_BASE_URL` is unset (the default in `frontend/.env.example`), the browser sends all requests to the same-origin Next.js proxy (`/api/v1/*`, `/api/beta-access`, `/api/livez`, `/api/health`), which forwards them server-side to `BACKEND_API_URL` and manages the `HttpOnly; SameSite=Lax` per-market signed-session cookie (`commerce_ai_sessions`) and closed-beta invite cookie (`commerce_ai_beta_access`).
>
> Setting `NEXT_PUBLIC_API_BASE_URL` directly to the FastAPI backend bypasses the Next.js proxy and `HttpOnly` cookie boundary—breaking signed sessions and beta-gate cookies (`HTTP 401`/`403`). Never expose secrets in `NEXT_PUBLIC_*` variables, and set `TRUST_PROXY_HEADERS=true` only when Next.js runs behind a trusted reverse proxy or ALB.

### Signing Secrets, Privacy Keys & Closed-Beta Invite Gate (`INV-01`)

- **`SESSION_SIGNING_SECRET`:** Required in **both `APP_ENV=staging` and `APP_ENV=production`** and must be **at least 32 UTF-8 bytes** (`AppSettings` raises a startup validation error if omitted or shorter than 32 bytes). An ephemeral per-process CSPRNG key is generated **only** in `APP_ENV=development`. Set optional `SESSION_SIGNING_PREVIOUS_SECRET` (`>= 32` bytes) for zero-downtime 24-hour key rotation.
- **`TELEMETRY_HMAC_KEY`:** Optional dedicated HMAC secret used to pseudonymize session IDs (`session_hash`) and client IPs (IPv6 `/64`) across CloudWatch logs, Langfuse traces, and Redis rate-limit/quota keys. When unset, the backend derives a domain-separated key from `SESSION_SIGNING_SECRET`.
- **`BETA_ACCESS_ENABLED` & `BETA_INVITE_CODES`:** Enables the invite-only closed-beta gate (`false` locally for offline testing; `true` in staging/prod closed-beta deployments). Invite codes must meet high-entropy requirements (`>= 16` chars) and are stored exclusively in server-side runtime secrets (never `NEXT_PUBLIC_*`).
- **Provider & Infrastructure Secrets:** Manage `SESSION_SIGNING_SECRET`, `SESSION_SIGNING_PREVIOUS_SECRET`, `TELEMETRY_HMAC_KEY`, `BETA_INVITE_CODES`, `GROQ_API_KEY`, `GEMINI_API_KEY`, `SERPER_API_KEY`, `DATABASE_URL` (`?ssl=require`), `REDIS_URL` (`rediss://`), and `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` via runtime environment variables or **AWS Secrets Manager**. Never commit `.env`, `.pem`, `.key`, `.p12`, `.pfx`, or `.aws/` files.

### Support, Privacy & Data-Rights Contact (`§5A`)

- In-app bilingual (`AR` RTL / `EN` LTR) legal disclosures in the footer and first-visit beta modal explain closed-beta scope, dynamic price snapshots, read-only AI advisory boundaries, non-affiliation with Noon/Amazon (zero affiliate links), strictly-necessary cookie and 24-hour `localStorage` usage, cross-border sub-processors (`Groq`, `Google Gemini`, `Serper.dev`, `Langfuse`, `AWS`), and immediate session erasure (`DELETE /api/v1/session` + all-markets reset).
- Configure `NEXT_PUBLIC_SUPPORT_EMAIL` in frontend deployment settings with a **real, actively monitored support and data-rights inbox** before inviting external closed-beta testers (never deploy placeholder `example.com` addresses).

### Offline vs Live Modes & Cost Controls

| Variable | Values / Default | Behavior |
|:---|:---|:---|
| `CATALOG_MODE` | `auto` *(dev default)* \| `seed` \| `serper` | `production` requires `serper` (`auto`/`seed` rejected at boot). `serper` uses `SERPER_NUM_RESULTS=10` (`1` credit = `$0.0010` on Starter). |
| `LLM_MODE` | `auto` *(dev default)* \| `fake` \| `live` | `production` requires `live` (`auto`/`fake` rejected at boot). Routes `groq/openai/gpt-oss-20b` (`0.85s`) primary -> `gemini/gemini-2.5-flash-lite` (`0.75s`) fallback. |
| `EXPLAIN_MODE` | `template` *(default)* \| `auto` \| `llm` | `template` generates grounded Arabic/English summaries at `0` LLM tokens; `auto`/`llm` enable optional Call #2 summaries. |
| `SALE_MODE` | `false` *(default)* \| `true` | Shortens L1/L2 catalog and response cache TTL from `1800 s` (30 min) to `600 s` (10 min) while displaying localized "last updated" timestamps on cards. |
| `DAILY_SPEND_CAP_USD` | `5.00` *(closed-beta default)* | Global UTC-daily USD cap covering combined LLM token + live Serper credit spend (`SPEND_CAP_ENABLED=true`). Breaches—or Redis outages (fail-closed latch)—switch traffic to zero-external-call cache-only degraded mode. |

See [`backend/.env.example`](backend/.env.example) and [`frontend/.env.example`](frontend/.env.example) for the complete synced variable list (including `SCORING__*` weights).

---

## Quality Gates, Testing & Evaluations

All standard backend, frontend, and golden evaluation checks run **100% offline** with zero paid API keys (`INV-07`).

### Backend Verification

```bash
uv lock --directory backend --check
uv run --directory backend ruff check .
uv run --directory backend ruff format --check .
uv run --directory backend mypy src
uv run --directory backend pytest -m "not live" --ignore=tests/evals -v
uv run --directory backend pytest tests/evals -v
```

### Frontend Verification

```bash
npm --prefix frontend audit --omit=dev
npm --prefix frontend run lint
npm --prefix frontend run typecheck
npm --prefix frontend test
npm --prefix frontend run build
```

### CI, Live Evaluations & ECR Release Workflows

- **Core Offline CI ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)):** Runs locked backend checks, single-pass golden Arabic/English evals, `pip-audit` (enforcing zero prod CVEs with documented `F-15` unpatched `orjson` exception), `cfn-lint` on `infra/aws/**/cloudformation-*.yaml`, frontend `npm audit --omit=dev` + lint/typecheck/tests/standalone build, `docker compose config`, Docker builds, and offline container boot smoke checks against `/livez`, `/readyz`, `/api/livez`, and `/api/health`.
- **Weekly Live Eval Gate ([`.github/workflows/live-evals.yml`](.github/workflows/live-evals.yml)):** Runs Monday `06:00 UTC` or on manual `workflow_dispatch` (`LIVE_EVAL_OPT_IN=1`, `SERPER_NUM_RESULTS=10`, `$0.0010`/credit, Groq-primary/Gemini-fallback routing, `max_cost_usd` hard-clamped `<= $2.00`, `>= 90%` pass threshold). Scheduled runs **fail loud (`exit 1`)** if `SERPER_API_KEY`, `GEMINI_API_KEY`, or `GROQ_API_KEY` is missing, and automatically open or update a labeled `live-eval-failure` GitHub Issue on scheduled failures.
- **OIDC ECR Release Publisher ([`.github/workflows/release.yml`](.github/workflows/release.yml)):** Manual (`workflow_dispatch` on `main`) and tag-triggered (`v*.*.*`) workflow gated behind the protected GitHub `release` environment (`environment: release`, job-scoped `id-token: write`) authenticating via AWS OIDC to build `linux/amd64` backend & frontend images, push immutable tags to shared bootstrap ECR repositories, and publish immutable `@sha256:` image digests in the workflow summary and artifact for build-once staging -> production promotion.

---

## Deployment & Operations

Full operator instructions—including RDS/ElastiCache TLS & backup/PITR drills, shared ECR bootstrap, manual `buildx` push, AWS Secrets Manager provisioning and zero-downtime secret rotation, incident first-steps playbooks, proxy-trust alignment, digest-pinned rollbacks, and the Sale-Day Playbook—live in **[`infra/aws/RUNBOOK.md`](infra/aws/RUNBOOK.md)**.

### AWS Deployment Topologies & Observability

- **Shared Bootstrap ECR:** [`infra/aws/shared/cloudformation-ecr.yaml`](infra/aws/shared/cloudformation-ecr.yaml) provisions env-agnostic `IMMUTABLE` backend & frontend ECR repositories with scan-on-push and lifecycle cleanup.
- **Topology A — AWS App Runner (`eu-central-1`):** [`infra/aws/app-runner/`](infra/aws/app-runner/) (`cloudformation-apprunner.yaml`) with split Frontend/Backend VPC Connectors, private `VpcIngressConnection`, Regional `AWS::WAFv2::WebACL`, explicit prod modes, and digest-only image URIs.
- **Topology B — AWS ECS Fargate + ALB + AWS WAFv2 (`me-central-1`):** [`infra/aws/ecs-fargate/`](infra/aws/ecs-fargate/) (`cloudformation-ecs-waf.yaml`) with private internal ALB, `AWS WAFv2` on `/api/`, read-only root filesystems, `DeploymentCircuitBreaker`, and service-linked autoscaling.
- **Observability Stack:** [`infra/aws/observability/cloudformation-observability.yaml`](infra/aws/observability/cloudformation-observability.yaml) deploys a zero-IAM CloudWatch operations dashboard and SNS alarms aligned to `Environment` (`staging`/`production`, namespace `CommerceAI/${Environment}`), covering latency P50/P95 (incl. cache hit vs miss), L1/L2 cache hit ratio, intent tier mix (`tier0`/`tier1`/`rule_fallback`/`guardrail`), rolling 24h spend vs cap, spend-ledger/pricing health (`spend_ledger_unavailable`, `spend_record_failed`, `pricing_fallback_used`), unhandled HTTP 5xx (`http_500_unhandled`), SSE stream crashes (`sse_stream_error`), circuit breaker transitions (`circuit_breaker_transition`), feedback ratios, rollback triggers, optional SNS KMS encryption, and optional monthly AWS Budgets alerts.

### Pre-Sale L1 Cache Warmer & Offline Mock-Provider Load Test

```bash
# Dry-run cache warming preview (zero network calls)
uv run --directory backend python -m commerce_ai.ops.warm_cache --market all --top 20

# Offline mock-provider Locust load test (Closed-Beta 10-20 RPS; see RUNBOOK.md §13 for GA 120 RPS)
uv sync --directory backend --group loadtest
uv run --directory backend locust -f loadtest/locustfile.py --headless -u 10 -r 5 -t 30s --host http://127.0.0.1:8000
```

---

## Documentation

| Document | Description |
|:---|:---|
| [`spec/mission.md`](spec/mission.md) | Product mission, target markets (`EG`/`SA`/`AE`), MVP scope, and success metrics |
| [`spec/architecture.md`](spec/architecture.md) | High-level architecture diagrams, deterministic Bayesian value formula, model routing, and ADRs |
| [`spec/tech.md`](spec/tech.md) | Technology stack, architectural invariants (`INV-01`–`INV-09`), and testing strategy |
| [`spec/roadmap.md`](spec/roadmap.md) | Implemented Phases 1–6 (15 features) and post-MVP expansion horizon |
| [`spec/sdd-profile.md`](spec/sdd-profile.md) | Verified repository commands, quality gates, sensitive areas, and launch-review profile |
| [`spec/system-design.md`](spec/system-design.md) | Production system design, quotas, caching layers, Never-Say Policy v1.0, and operational SLOs |
| [`spec/deferrals.md`](spec/deferrals.md) | Controlled deferral register (`3/10` human-approved non-floor GA Minors for Closed Beta) |
| [`CHANGELOG.md`](CHANGELOG.md) | Phase-by-phase and `v0.1.0-rc3` launch-review stakeholder & security changelog |
| [`infra/aws/RUNBOOK.md`](infra/aws/RUNBOOK.md) | Local Docker verification, RDS/Redis security & PITR backup, ECR/OIDC release, rotation, rollbacks, and Sale-Day Playbook |

---

## License

A repository `LICENSE` file has not been added yet (pending project owner license selection). All rights remain reserved by the repository owner until an explicit license file is published.
