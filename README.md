# AI for E-Commerce

**AI for E-Commerce** is an API-first, Arabic-first (`RTL`) and English regional shopping advisor and deterministic value-comparison engine covering **Egypt (`EG`, `EGP`)**, **Saudi Arabia (`SA`, `SAR`)**, and the **United Arab Emirates (`AE`, `AED`)** across **Noon** and **Amazon**.

Instead of relying on an LLM to do price math or sift through noisy listings, the system pairs a bounded `LangGraph` conversational agent with a deterministic Python **Top-3 Value Scoring Engine** (normalized price + Bayesian confidence-adjusted rating + two-stage bilingual anti-accessory and price-outlier filtering). Every product title, price, currency, rating, review count, store attribution, and outbound purchase URL is strictly grounded in verified `CatalogProvider` data—with **zero fabricated offers** (`INV-05`) and **zero storefront scraping** (`INV-06`).

---

## Project Status

- **Implementation:** Roadmap **Phases 1–6 (15 features)** are implemented and merged on `main` (see [`spec/roadmap.md`](spec/roadmap.md) and [`CHANGELOG.md`](CHANGELOG.md)).
- **Release Stage:** Release candidate **`v0.1.0-rc2`** is currently undergoing **pre-launch closed-beta review** and has **not yet been publicly released**.
- **Verification Scope:** The offline automated quality, unit/integration, frontend, and golden Arabic/English evaluation suites pass offline without external API keys. Live cloud provider tuning, AWS provisioning, legal/privacy notices, and operator launch sign-off are actively tracked as part of the closed-beta review.

---

## Architecture at a Glance

```mermaid
flowchart TD
    Browser["Shopper Browser (Arabic RTL / English LTR)"] --> BFF["Next.js 15 BFF (RTL UI + HttpOnly Per-Market Session Proxy)"]
    BFF -->|"Same-origin /api/v1/* and /api/health"| API["FastAPI Gateway (/api/v1/chat, /chat/stream SSE, /search, /feedback, /markets, /health)"]

    subgraph Core["Hexagonal Python Core (commerce_ai)"]
        API --> Guard["Input Guardrails, Signed Sessions, Quotas and Spend Cap"]
        Guard --> Agent["Bounded LangGraph Agent (max 2 LLM calls/turn, Tier-0 Router, 3s Deadline)"]
        Agent --> Ranker["Deterministic Top-3 Value Scorer and Anti-Accessory Filter"]
    end

    subgraph Adapters["Pluggable Infrastructure Adapters"]
        Agent --> LLM["ModelRouterLLMClient (Gemini 2.5 Flash primary + Groq fallback / FakeLLMClient)"]
        Agent --> Cache["L1/L2 Cache (Redis 7 / InMemoryTTLCache + Distributed Single-Flight Lock)"]
        Cache --> Catalog["CatalogProvider (SeedCatalogProvider offline / SerperShoppingProvider live)"]
        Agent --> Sessions["SessionRepository (PostgreSQL 16 / SQLite + In-Memory Fallback)"]
        Core --> Obs["Observability (Langfuse Traces and Cost + structlog JSON + CloudWatch)"]
    end
```

### Key Architectural Properties

- **Next.js 15 BFF Proxy:** Serves the Arabic-first (`RTL`) / English (`LTR`) chat and side-by-side Top-3 comparison workspace while keeping backend HMAC-signed per-market (`EG`/`SA`/`AE`) session tokens inside an `HttpOnly; SameSite=Lax` cookie (`commerce_ai_sessions`), with unbuffered SSE forwarding on `/api/v1/chat/stream`.
- **Bounded LangGraph Workflow (`INV-04`):** Caps every turn at `<= 2` LLM calls (Call #1 structured intent + scope classification; Call #2 optional summary, disabled by default via `EXPLAIN_MODE=template`), preceded by a `< 5 ms`, `0`-token Tier-0 deterministic router for greetings, scope redirects, and unambiguous session follow-ups, protected by a `3.0 s` deadline budget and per-container circuit breakers (`Gemini`, `Groq`, `Serper`).
- **Deterministic Top-3 Value Scoring (`INV-03`):** Computes composite value scores in pure Python (`w_price = 0.55`, `w_rating = 0.45`, Bayesian prior `m = 25`, `C = 4.0`, conservative unrated prior `3.4`) after bilingual anti-accessory filtering and median price-floor/ceiling outlier rejection (`0.15x` / `3.0x`).
- **Strict Grounding & Safety (`INV-05`, `INV-09`):** Post-LLM output guardrails enforce a 6-rule "Never Say" policy and validate generated prose against unverified URLs, ungrounded prices, and prompt/secret leakage. No payments, credit cards, passwords, or government IDs are accepted or stored.

### FastAPI Endpoints

| Method | Path | Purpose |
|:---|:---|:---|
| `POST` | `/api/v1/chat` | Bounded conversational shopping turn returning Top-3 grounded offers and telemetry |
| `POST` | `/api/v1/chat/stream` | Progressive Server-Sent Events (`intent` -> `offers` -> `summary` -> `done`/`error`) |
| `POST` | `/api/v1/search` | Zero-LLM direct catalog search and deterministic Top-3 ranking |
| `POST` | `/api/v1/feedback` | Session-bound 👍/👎 answer feedback logged to Langfuse scores and `structlog` |
| `GET` | `/api/v1/markets` | Supported regional markets (`EG`, `SA`, `AE`), currencies, and store metadata |
| `GET` | `/health` | Secret-free runtime and backend adapter health check |

---

## Repository Structure

```text
.
├── backend/
│   ├── pyproject.toml                  # Python 3.11+ dependencies, ruff, mypy, pytest & loadtest group
│   ├── .env.example                    # Documented backend environment variables (no secrets)
│   ├── loadtest/
│   │   └── locustfile.py               # Offline mock-provider Locust load test (120 req/s target)
│   ├── src/commerce_ai/
│   │   ├── main.py                     # FastAPI app factory, lifespan wiring & middleware
│   │   ├── config/                     # pydantic-settings, market registry, scoring config
│   │   ├── domain/                     # Pure models, ports/protocols, ranking math, pricing, resilience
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
│   ├── .env.example                    # Documented frontend BFF environment variables
│   └── src/
│       ├── app/                        # App Router pages & /api/v1/[...path], /api/health Route Handlers
│       ├── components/                 # RTL shell, chat workspace, Top-3 OfferCard grid, selectors
│       ├── context/                    # Per-market client session state & UI preferences
│       └── lib/                        # Typed API/SSE client, BFF proxy, contracts, i18n, storage
├── infra/
│   ├── docker/                         # Non-root multi-stage backend.Dockerfile & frontend.Dockerfile
│   └── aws/
│       ├── app-runner/                 # Topology A: AWS App Runner CloudFormation & service configs
│       ├── ecs-fargate/                # Topology B: AWS ECS Fargate + ALB + WAFv2 CFN & task defs
│       ├── observability/              # Zero-IAM CloudWatch dashboard, alarms & SNS CloudFormation
│       └── RUNBOOK.md                  # Operator handover, Secrets Manager, rollout & Sale-Day Playbook
├── spec/                               # Spec-Driven Development source of truth (mission, tech, HLD, roadmap)
├── .github/workflows/
│   ├── ci.yml                          # Offline backend, frontend, golden eval & container build gate
│   └── live-evals.yml                  # Opt-in weekly/manual Gemini & Groq live eval gate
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
> The backend runs **100% offline out of the box** without any external API keys. With `SERPER_API_KEY`, `GEMINI_API_KEY`, and `GROQ_API_KEY` left empty, `CATALOG_MODE=auto` resolves to `SeedCatalogProvider` (curated `EG`/`SA`/`AE` Noon & Amazon fixtures), `LLM_MODE=auto` uses rule-based intent parsing + bilingual templates (`EXPLAIN_MODE=template`), caching defaults to `InMemoryTTLCache`, and sessions persist in local SQLite (`commerce_ai.db`).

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

- Frontend: `http://localhost:3000` (end-to-end readiness check: `http://localhost:3000/api/health`)
- Backend: `http://localhost:8000` (health check: `http://localhost:8000/health`)
- Clean teardown with volumes: `docker compose down -v`

---

## Important Configuration & Security Caveats

### Next.js BFF Proxy & `NEXT_PUBLIC_API_BASE_URL` Warning

> [!WARNING]
> **Leave `NEXT_PUBLIC_API_BASE_URL` unset in standard BFF deployments.**
>
> When `NEXT_PUBLIC_API_BASE_URL` is unset (the default in `frontend/.env.example`), the browser sends all requests to the same-origin Next.js proxy (`/api/v1/*` and `/api/health`), which forwards them server-side to `BACKEND_API_URL` and transparently manages the `HttpOnly; SameSite=Lax` per-market signed-session cookie (`commerce_ai_sessions`) via `X-Session-Token`.
>
> Setting `NEXT_PUBLIC_API_BASE_URL` directly to the FastAPI backend bypasses the Next.js proxy and `HttpOnly` cookie boundary—breaking signed session persistence and causing authenticated endpoints such as **`POST /api/v1/feedback`** to fail with **`HTTP 401`**. Never expose secrets in `NEXT_PUBLIC_*` variables, and set `TRUST_PROXY_HEADERS=true` only when Next.js runs behind a trusted reverse proxy or ALB.

### Production Signing Secret & Secrets Management (`INV-01`)

- **`SESSION_SIGNING_SECRET`:** Required when `APP_ENV=production` and must be **at least 32 UTF-8 bytes** (`AppSettings` raises a startup validation error if omitted or shorter than 32 bytes). In `development` / `staging`, an ephemeral CSPRNG key is generated per process when unset.
- **Provider & Infrastructure Secrets:** Manage `SESSION_SIGNING_SECRET`, `GEMINI_API_KEY`, `GROQ_API_KEY`, `SERPER_API_KEY`, `DATABASE_URL`, `REDIS_URL`, and optional `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` via runtime environment variables or **AWS Secrets Manager**. Never commit `.env` files or embed secrets in Docker images or source code.

### Offline vs Live Modes & Cost Controls

| Variable | Values / Default | Behavior |
|:---|:---|:---|
| `CATALOG_MODE` | `auto` *(default)* \| `seed` \| `serper` | `auto` uses `SerperShoppingProvider` when `SERPER_API_KEY` is set and `SeedCatalogProvider` otherwise; `seed` forces offline fixtures; `serper` requires `SERPER_API_KEY` and fails explicitly if missing. |
| `LLM_MODE` | `auto` *(default)* \| `fake` \| `live` | `auto` routes to configured `Gemini` / `Groq` / `OpenAI` keys or falls back to rule-based parsing when unset; `fake` uses `FakeLLMClient` for deterministic tests; `live` requires a live LLM API key. |
| `EXPLAIN_MODE` | `template` *(default)* \| `auto` \| `llm` | `template` generates grounded Arabic/English summaries at `0` LLM tokens; `auto` invokes Call #2 LLM summaries on fresh non-cached searches; `llm` prefers LLM summaries when available. |
| `SALE_MODE` | `false` *(default)* \| `true` | Shortens L1/L2 catalog and response cache TTL from `CACHE_TTL_SECONDS` (`1800 s` / 30 min) to `SALE_MODE_CACHE_TTL_SECONDS` (`600 s` / 10 min) while displaying localized "last updated" timestamps on cards. |
| `DAILY_SPEND_CAP_USD` | `5.00` *(closed-beta default)* | Global UTC-daily USD cap covering combined LLM token + live Serper spend (`SPEND_CAP_ENABLED=true`). Exceeding the cap—or losing configured Redis connectivity (fail-closed)—switches traffic to zero-external-call cache-only degraded mode. Raise appropriately for GA or sale events. |

Additional abuse and budget safeguards enabled by default: per-IP sliding-window RPM limiting (`RATE_LIMIT_RPM=60`), daily session quota (`DAILY_SESSION_QUOTA=150`), daily IP quota (`DAILY_IP_QUOTA=500`), and `REQUEST_DEADLINE_SECONDS=3.0`. See [`backend/.env.example`](backend/.env.example) and [`frontend/.env.example`](frontend/.env.example) for the full variable list.

---

## Quality Gates, Testing & Evaluations

All standard backend, frontend, and golden evaluation checks run **100% offline** with zero paid API keys (`INV-07`).

### Backend Verification

```bash
uv lock --directory backend --check
uv run --directory backend ruff check .
uv run --directory backend ruff format --check .
uv run --directory backend mypy src
uv run --directory backend pytest -v
uv run --directory backend pytest tests/evals -v
```

### Frontend Verification

```bash
npm --prefix frontend run lint
npm --prefix frontend run typecheck
npm --prefix frontend test
npm --prefix frontend run build
```

### Live Evaluations (Opt-In Only)

Live external-provider tests are marked `@pytest.mark.live` and skipped by default (`addopts = ["-m", "not live"]` in [`backend/pyproject.toml`](backend/pyproject.toml)). They execute only when explicitly opted in (`LIVE_EVAL_OPT_IN=1`, `CATALOG_MODE=serper`, `LLM_MODE=live`, and valid `SERPER_API_KEY` plus `GEMINI_API_KEY` and/or `GROQ_API_KEY`):

- Automated schedule: [`.github/workflows/live-evals.yml`](.github/workflows/live-evals.yml) runs weekly (Monday `06:00 UTC`) or on manual `workflow_dispatch`, executes sequential Gemini and Groq passes capped at `<= 20` scenarios and a hard USD spend cap (`>= 90%` pass gate), and skips cleanly when repository secrets are absent.
- Core offline CI workflow: [`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs all backend quality checks, offline golden evals, frontend lint/typecheck/tests/standalone build, `docker compose config`, and both Docker image builds.

---

## Deployment & Operations

Full operator instructions—including `AWS Secrets Manager` provisioning, GitHub OIDC ECR publishing, proxy-trust alignment (`TRUSTED_PROXY_CIDRS` & `TRUST_PROXY_HEADERS`), rollback triggers, weekly thumbs-down review, and the Sale-Day Playbook—live in **[`infra/aws/RUNBOOK.md`](infra/aws/RUNBOOK.md)**.

### AWS Deployment Topologies

- **Topology A — AWS App Runner (`eu-central-1`):** [`infra/aws/app-runner/`](infra/aws/app-runner/) (`cloudformation-apprunner.yaml`, `apprunner-backend.yaml`, `apprunner-frontend.yaml`). Serverless container deployment with private `VpcIngressConnection` and configurable autoscaling (closed-beta default `1–5`, GA `2–10`).
- **Topology B — AWS ECS Fargate + ALB + AWS WAFv2 (`me-central-1`):** [`infra/aws/ecs-fargate/`](infra/aws/ecs-fargate/) (`cloudformation-ecs-waf.yaml`, `task-definition-backend.json`, `task-definition-frontend.json`). MENA low-latency VPC deployment with private internal ALB, `AWS WAFv2` edge rate limiting, read-only container root filesystems, and service-linked autoscaling.
- **On-Premise Portability:** Zero business logic depends on proprietary AWS SDKs (`INV-02`); the multi-stage images in [`infra/docker/`](infra/docker/) run unmodified on private Kubernetes or Docker/Podman hosts.

### Observability Stack

- [`infra/aws/observability/cloudformation-observability.yaml`](infra/aws/observability/cloudformation-observability.yaml) deploys a zero-IAM CloudWatch operations dashboard (10 widgets), 5 operational alarms, 2 post-deploy rollback-trigger alarms (`P95 > 4s` / `degraded rate > 10%`), and SNS alert routing alongside `Langfuse` traces and `structlog` JSON logs.

### Pre-Sale L1 Cache Warmer

Dry-run by default (zero network or Redis calls); pass `--execute` inside the VPC against live Redis to pre-warm curated `EG`/`SA`/`AE` intents while checking the daily spend cap before each live fetch:

```bash
# Dry-run preview (safe locally)
uv run --directory backend python -m commerce_ai.ops.warm_cache --market all --top 20

# Execute live warming (run inside VPC with private Redis access)
uv run --directory backend python -m commerce_ai.ops.warm_cache --market all --top 20 --execute
```

### Offline Mock-Provider Load Test (`Locust`)

[`backend/loadtest/locustfile.py`](backend/loadtest/locustfile.py) exercises chat, SSE streaming, and direct search against offline mock providers (`CATALOG_MODE=seed`, `LLM_MODE=fake`, `OBSERVABILITY_MODE=noop`, with local rate/quota limits disabled during testing—never in production):

```bash
uv sync --directory backend --group loadtest

# Local smoke run (with mock-provider backend running on http://127.0.0.1:8000)
uv run --directory backend locust -f loadtest/locustfile.py --headless -u 10 -r 5 -t 15s --host http://127.0.0.1:8000
```

*(See [`infra/aws/RUNBOOK.md`](infra/aws/RUNBOOK.md) Section 13 for the full `120 req/s` dedicated-hardware procedure.)*

---

## Documentation

| Document | Description |
|:---|:---|
| [`spec/mission.md`](spec/mission.md) | Product mission, target markets (`EG`/`SA`/`AE`), MVP scope, and success metrics |
| [`spec/architecture.md`](spec/architecture.md) | High-level architecture diagrams, deterministic Bayesian value formula, model routing, and ADRs |
| [`spec/tech.md`](spec/tech.md) | Technology stack, architectural invariants (`INV-01`–`INV-09`), and testing strategy |
| [`spec/roadmap.md`](spec/roadmap.md) | Implemented Phases 1–6 (15 features) and post-MVP expansion horizon |
| [`spec/sdd-profile.md`](spec/sdd-profile.md) | Verified repository commands, quality gates, sensitive areas, and launch-review profile |
| [`spec/system-design.md`](spec/system-design.md) | Production system design, quotas, caching layers, guardrails, and operational SLOs |
| [`CHANGELOG.md`](CHANGELOG.md) | Phase-by-phase stakeholder and security changelog |
| [`infra/aws/RUNBOOK.md`](infra/aws/RUNBOOK.md) | Local Docker verification, AWS deployment, observability, rollbacks, and Sale-Day Playbook |

---

## License

A repository `LICENSE` file has not been added yet (pending project owner license selection). All rights remain reserved by the repository owner until an explicit license file is published.
