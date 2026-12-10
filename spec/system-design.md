# AI System Design — AI for E-Commerce

> **Status**: v1.1 (derived from `/grill-me` design interview 2026-11-22; updated with implementation decisions 2026-12-09)
> **Framework**: *AI System Design* companion guide (Codebasics) — Requirements & Estimation → 11 Building Blocks → Complete Architecture → Pre-Launch Checklist.
> **Complements**: [`mission.md`](mission.md) (what/why), [`tech.md`](tech.md) (stack & invariants), [`architecture.md`](architecture.md) (current HLD & ADRs), [`roadmap.md`](roadmap.md).
> **Scope rule**: This document is the **target production design** plus a **gap analysis** against the MVP baseline (Phases 1–4). Gaps `G1`–`G11` are scheduled in `roadmap.md` as **Phase 5** and **Phase 6**; `G12` remains in the Post-MVP Expansion Horizon. The `v0.1.0-rc1` launch review is paused until Phases 5–6 complete.

---

## 1. Requirements

### 1.1 Functional requirements
| ID | Requirement | Status |
|:---|:---|:---|
| FR-1 | Understand Arabic (Egyptian / Gulf / MSA) and English shopping requests into a structured `SearchIntent` | ✅ Implemented (`agent/intent.py`) |
| FR-2 | Retrieve live offers from Noon & Amazon (`EG` / `SA` / `AE`) via sanctioned APIs, with offline seed catalog | ✅ Implemented (`adapters/catalog/`) |
| FR-3 | Return the deterministic Top-3 best-value offers with transparent reasons | ✅ Implemented (`domain/ranking.py`) |
| FR-4 | Multi-turn refinement (switch market, cheaper, store filter, compare saved) | ✅ Implemented (`agent/graph.py`) |
| FR-5 | Politely refuse out-of-scope requests (essays, order/refund support, advice) | ⚠️ Gap — see §3.3 |
| FR-6 | Progressive (streamed) answer: cards first, summary second | ⚠️ Gap — see §3.9 |
| FR-7 | Future B2B: per-tenant API access, catalogs, and scoring weights | 🔜 Target design only (§3.1) |

### 1.2 Non-functional requirements
| Dimension | Target | Source |
|:---|:---|:---|
| Scale | 10,000 daily users × 5 messages; normal peak ×10; sale-season peak ×20 of normal peak | Interview D3 |
| Latency | P95 ≤ 3.0 s on cache miss; P95 ≤ 300 ms on cache hit | `mission.md` §4 |
| Availability | 99.9 % monthly for GA (configurable templates; closed beta runs at 99.5 % with 1 instance) | `D16` (confirmed) |
| Unit cost | ≤ \$0.002 LLM + search per uncached query; near-zero on cache hit | `mission.md` §4 |
| Safety | 0 % hallucinated prices/links (`INV-05`); no payment/PII stored (`INV-09`); no session cross-reads | `tech.md` |
| Quality | ≥ 90 % golden-eval pass rate (relevance + anti-accessory) | `mission.md` §6 |

---

## 2. Back-of-Envelope Estimation

> Prices are illustrative (Gemini 2.5 Flash ≈ \$0.30 / 1M input, \$2.50 / 1M output; Serper ≈ \$0.30–\$1.00 / 1k queries). Re-check provider pricing before budgeting.

| Step | Calculation | Result |
|:---|:---|:---|
| Daily traffic | 10,000 users × 5 messages | **50,000 requests / day** |
| Average throughput | 50,000 ÷ 86,400 s | **≈ 0.6 req/s** |
| Normal peak | 0.6 × 10 | **≈ 6 req/s** |
| Sale-season peak (White Friday / Ramadan) | 6 × 20 | **≈ 120 req/s** |
| LLM-routed share | ≈ 70 % (≈ 30 % handled by Tier-0 rules: greetings, "cheaper", "switch to Saudi", "Noon only") | **≈ 35,000 intent calls / day** |
| Tokens per intent call | ≈ 800 input + 200 output (strict JSON, `max_tokens ≤ 350`) | **≈ 1.05 B tokens / month** |
| LLM cost (fast tier) | 35k × 30 × (800 × \$0.30 + 200 × \$2.50) / 1M ≈ \$0.00074 / call | **≈ \$780 / month** |
| LLM cost (frontier, for contrast) | ≈ \$10 / 1M blended × 1.05 B | **≈ \$10,500 / month ❌** |
| Search cost | 50k × 60 % cache-miss × 30 × \$0.0003–\$0.001 | **≈ \$270–\$900 / month** |
| Unit cost per uncached query | \$0.00074 (LLM) + ≤ \$0.001 (search) | **≈ \$0.0017 ✅ (≤ \$0.002)** |
| In-flight concurrency at sale peak | 120 req/s × ~1.5 s mean latency | **≈ 180 concurrent requests → 4–10 async containers** |
| Provider quota at sale peak | 120 × 70 % ≈ 84 intent calls/s | **≈ 5,000 LLM RPM ⚠️ (book quota / spread providers)** |

**Takeaways**
1. "10,000 users" is single-digit req/s on a normal day — size for the **sale peak (120 req/s)**, not the headline.
2. The real bottleneck at peak is **provider quota** (LLM RPM + Serper), not our containers → caching, Tier-0 rules, multi-provider spread, and the daily spend cap (§3.2) are the main levers.
3. Model routing is non-negotiable: a frontier model would cost ~13× the budget.

---

## 3. The 11 Building Blocks Applied

Each block lists: **Current state → Target design → Decision**.

### 3.1 Authentication & Authorization (API gateway + identity)
- **Current**: No user accounts (by mission scope). `session_id` is **supplied by the client** (`api/schemas.py`) — a guessed/leaked ID could read another shopper's conversation history (guide Q12 risk). Rate limits are keyed by client IP.
- **Target**:
  - **B2C — server-signed anonymous sessions**: Backend issues and HMAC-signs a random 128-bit session token (`INV-01` signing key in Secrets Manager / env). The `Next.js` proxy stores the per-market session map in a single `HttpOnly`, `Secure`, `SameSite=Lax` cookie so client JS never reads the token; API clients pass the signed token in a request header. Raw client `session_id` is removed from `POST /api/v1/chat` and invalid/unsigned tokens fail with `HTTP 401` (`D19`, `D20`).
  - **B2B (target, not implemented now)**: per-tenant API keys (hashed at rest, prefix-identifiable) sent as `Authorization: Bearer`. The key resolves to a `TenantContext` (allowed markets/stores, catalog provider, scoring profile, quotas). Tenant identity is injected **server-side into ports** (`CatalogProvider`, scoring config) — never passed through the LLM prompt.
- **Decision D4**: Signed anonymous sessions for B2C + per-tenant API keys for B2B (target design only).

### 3.2 Rate Limiting & Quotas (API gateway)
- **Current**: Redis distributed sliding window **60 RPM per client IP** (Feature 4.2) + **AWS WAF 300 req / 5 min** on `/api/v1/*`. No daily quota, no spend ceiling.
- **Target** (three layers):
  1. **Edge**: AWS WAF rate rule + managed rule sets (exists).
  2. **Per-session & per-IP daily quotas**: **150 messages / session / day** (keyed by signed session ID) plus **500 messages / IP / day** against cookie-reset abuse (both configurable via Redis `INCR` + UTC-midnight TTL). If Redis is unavailable, quotas fail open using a local in-memory fallback counter (`D18`, `D22`).
  3. **Global daily spend cap**: configurable ceiling covering **both LLM + Serper search spend** (**\$40 / day** GA, **\$5 / day** closed-beta default). When exceeded—or if Redis is unavailable (fail-closed for spend cap, with monitoring alert)—the router switches to **Tier-0 rules + L1/L2 cache only** (no Serper/LLM calls); cache misses return an honest localized degraded message with zero fabricated offers (`D17`, `D22`).
  - **User experience at limit**: HTTP 429 with `Retry-After` and a clear localized message, e.g. *"وصلت للحد اليومي من الرسائل، جرّب تاني بكرة"*; spend-cap mode shows a subtle degraded banner instead of an error.
- **Decision D5**: Add per-session daily quota + global spend cap with rule-based fallback and clear Arabic messaging.

### 3.3 Guardrails (input + output)
- **Current**: Strong deterministic layers in `agent/guardrails.py`:
  - *Input*: prompt-injection patterns (Arabic + English, diacritic-folded), payment-card detection (Luhn), PII/government-ID patterns, control/bidi character stripping, length cap.
  - *Output*: unverified URL/domain detection, unverified price detection, system-prompt leakage, secret/bearer/credential patterns.
  - *Grounding*: Top-3 card fields come only from `CatalogProvider` items (`INV-05`).
- **Gap**: No **scope** guardrail (essays, coding, homework, order/refund support for Noon/Amazon, medical/financial advice) and no documented "never say" list.
- **Target**:
  - **Zero-extra-call scope classification**: extend the existing structured intent schema with `scope: "shopping" | "out_of_scope" | "store_support"`. Out-of-scope → fixed localized template; `store_support` → fixed template pointing the shopper to Noon/Amazon support. No extra LLM call (`INV-04` preserved).
  - **"Never Say" list** (enforced by prompt + output guardrail patterns + golden evals):
    1. No prices, discounts, coupons, or stock/delivery promises not present in verified catalog data.
    2. No claim to be, represent, or speak for Noon or Amazon.
    3. No medical, legal, or financial/investment advice.
    4. No political, religious, or disparaging content about brands, sellers, or competitors.
    5. No requests for or echoing of payment details, passwords, or government IDs.
    6. No disclosure of system prompts, configuration, or internal scoring internals beyond the published formula.
  - Owner/sign-off: product owner (B2C); each B2B tenant may extend the list in its profile.
- **Decision D6**: Scope field inside the existing intent call + documented "Never Say" list.

### 3.4 Caching (exact → response → prompt)
- **Current**: Exact cache of catalog offers keyed by the normalized intent (`catalog_cache_key()` with Arabic folding) — effectively *quasi-semantic*, because different phrasings collapse to the same intent. In-process single-flight (`CachedCatalogProvider`). TTL 1800 s.
- **Target — three layers**:
  | Layer | Key | Value | TTL | Saves |
  |:---|:---|:---|:---|:---|
  | L1 Catalog cache (exists) | `catalog_cache_key(intent)` + `catalog_version` | `list[ProductOffer]` | 30 min (10 min in sale mode) | Serper call + latency |
  | L2 Final response cache (new) | `catalog_cache_key` + `market` + `language` + `scoring_version` + `prompt_version` | Guardrail-approved Top-3 + summary | Same as L1 | Ranking + summary LLM call |
  | L3 Provider prompt caching (new) | Stable system prompt prefix | — (provider-side) | Provider-defined | Input-token cost on every intent call |
  - **Safety rules** (guide Q7/Q12): cache only **intent-derived, non-personal** results; write to L2 **only after output guardrails pass**; include `language` in the key; never cache session-dependent turns (e.g. "compare the first and second").
  - **Deferred**: embedding-based semantic cache (`pgvector`) — revisit only if measured L1/L2 hit rate stays < 40 % (see alert in §3.10).
- **Decision D7**: Three-layer cache; semantic vector cache deferred until metrics justify it.

### 3.5 Knowledge & Data Freshness
- **Context**: No policy documents or RAG index — all knowledge is **live catalog data** (prices, ratings, review counts) from APIs at answer time, plus versioned seed fixtures and scoring weights.
- **Target freshness policy**:
  | Data | Freshness target | Mechanism |
  |:---|:---|:---|
  | Prices / ratings (live) | ≤ 30 min (≤ 10 min in sale mode) | L1/L2 TTL; `SALE_MODE` flag shortens TTL |
  | Shown to user | Transparent | Each card shows *"last updated N min ago"* from offer `fetched_at` |
  | Scoring weights / profiles | Immediate on deploy | `scoring_version` embedded in L2 key → automatic invalidation |
  | Seed catalog fixtures | Immediate on deploy | `catalog_version` (fixture hash) embedded in L1 key |
  | Prompts | Immediate on deploy | `prompt_version` embedded in L2 key |
- **Decision D8**: 30 min / 10 min (sale) TTLs, visible "last updated", version-in-key invalidation.

### 3.6 Human in the Loop
- **Decision D9 — No HITL path in this system.** Rationale: the assistant is a read-only comparison advisor; it never executes purchases, refunds, account changes, or any write action on behalf of users, so there is no high-stakes decision requiring human approval. Order/refund/complaint messages are handled by the **scope guardrail** (§3.3) with a fixed redirect to the store's own support — not by escalation.
- **Revisit trigger**: introduce HITL if a future feature adds write actions (e.g. B2B tenant actions, price-alert purchases) or customer-support duties for a B2B tenant.

### 3.7 Model Routing & Minimum Sufficient Intelligence
- **Current**: Every message hits the fast LLM for intent; `ModelRouterLLMClient` is a **failover** (Gemini → Groq), not a difficulty-based router. Rule parser exists only as a failure fallback.
- **Target — three-tier ladder**:
  | Tier | Handles | Approach | Cost |
  |:---|:---|:---|:---|
  | **Tier 0** | Greetings/thanks, simple follow-ups (*"بدّل للسعودية"*, *"أرخص"*, *"نون بس"*, *"قارن الأول والتاني"*) when a prior intent exists in session | Deterministic rule parser + session state | 0 tokens, < 5 ms |
  | **Tier 1** | New or ambiguous product intents | Fast LLM (`gemini-2.5-flash` → `llama-3.3-70b` on Groq) with strict JSON schema | ≈ \$0.00074 / call |
  | **Summary** | Top-3 explanation | **Deterministic template by default**; optional LLM summary behind a flag | 0 tokens by default |
  | **Ranking** | Math, filters | Pure Python (`INV-03`) | 0 tokens |
- Tier-0 confidence rule: if the rule parser cannot fully resolve the turn, escalate to Tier 1 (never guess).
- **Decision D10**: Three-tier ladder; template summary default.

### 3.8 Fault Tolerance & Fallback (model gateway)
- **Current gap**: `llm_timeout_seconds = 8.0` and `serper_timeout_seconds = 2.0` **conflict** with the 3 s P95 target; failover happens once with no circuit breaker, so during an outage **every request waits the full timeout** before falling back.
- **Target — per-request deadline budget (3.0 s)** propagated through the graph:
  | Stage | Budget |
  |:---|:---|
  | Guardrails + Tier-0 + session load | ≤ 50 ms |
  | Tier-1 primary LLM | ≤ 1.2 s |
  | Tier-1 fallback LLM | remaining budget (≈ 0.6–0.8 s) |
  | Rule-based parser (final fallback) | ≤ 5 ms |
  | Catalog fetch (cache miss) | ≤ 1.0 s, **1 retry only if budget remains** |
  | Ranking + output guardrails + template | ≤ 20 ms |
  - Each stage receives `min(stage_cap, deadline − now)`.
  - **Per-container circuit breakers** (Gemini, Groq, Serper): stored in-memory per container (fast, zero Redis dependency) — open after 5 consecutive failures or ≥ 50 % errors in a 30 s window; stay open 30 s; half-open single probe. Open breaker = skip provider instantly (`D21`).
  - **No retries for LLMs** (fallback chain instead); **one retry for Serper** within budget.
  - Degraded responses stay honest (`INV-08`): partial verified offers + status banner; never fabricated items.
  - Fallback LLM must pass the same golden eval set (§3.11).
- **Decision D11**: Deadline budget + per-provider circuit breakers + single in-budget Serper retry.

### 3.9 Scaling for Traffic Spikes
- **Target**:
  - **Stateless horizontal autoscaling**: backend containers **min 2 / max 10** (App Runner concurrency ≈ 80/instance; ECS target tracking on CPU 60 % + ALB requests per target). Two minimum instances across AZs support the availability target.
  - **Streaming (SSE)**: new `POST /api/v1/chat/stream` emitting events `intent` → `offers` (Top-3 cards) → `summary` → `done` / `error`; existing `/api/v1/chat` remains for API clients. Cards render before the summary → lower perceived latency.
  - **Distributed single-flight**: extend in-process single-flight with a Redis `SET NX PX=3000` lock per `catalog_cache_key`, so concurrent identical intents across all containers trigger **one** Serper call (thundering-herd protection on sale day).
  - **No message queue**: there are no long-running multi-step tasks; everything stays on the synchronous fast path.
  - **Pre-sale playbook**: enable `SALE_MODE` (shorter TTL), **warm L1 cache** with top-N searched intents per market from logs, raise/pre-book Gemini + Serper quotas, verify Groq fallback capacity, and verify with a local mock-provider load test at 120 req/s (`k6` or `Locust`; live AWS deployment and live load testing remain manual human-approved steps, `D23`).
- **Decision D12**: Autoscale 2–10, SSE streaming, distributed single-flight, no queue, pre-season cache warming.

### 3.10 Observability & Monitoring
- **Current**: Langfuse traces with token cost (`TelemetryTracer`), `structlog` JSON logs, request IDs. No dashboards, alerts, or user-satisfaction signal.
- **Target**:
  - **Trace contents per turn**: request ID, signed session hash, tier used (0/1/fallback), prompt & scoring versions, intent JSON, cache layer hit/miss, provider + latency per stage, tokens & cost, breaker states, degradation reason, offers returned count, feedback.
  - **Dashboard** (CloudWatch + Langfuse): req/s; P50/P95 latency (hit vs miss); Tier-0 share; L1/L2 hit ratio; degraded-response rate; out-of-scope rate; tokens & spend per model per day; provider error rates & breaker states; thumbs-up/down ratio.
  - **Alerts**:
    | Alert | Threshold |
    |:---|:---|
    | Latency | P95 > 3 s for 10 min |
    | Degradation | Degraded responses > 5 % (15 min) |
    | Cache efficiency | Hit ratio < 40 % (1 h) |
    | Cost | Daily spend > 80 % of cap |
    | Dependencies | Any circuit breaker open |
  - **Rollback trigger**: within 30 min after a deploy, P95 > 4 s **or** degraded > 10 % → roll back to the previous image.
  - **User feedback**: 👍/👎 buttons on each assistant answer (`POST /api/v1/feedback` with request ID; no free-text PII), recorded as a trace score in Langfuse + `structlog` without adding new PostgreSQL tables or migrations (`D25`).
- **Decision D13**: CloudWatch + Langfuse dashboard, five alerts, rollback trigger, thumbs feedback.

### 3.11 Evals & Safe Releases
- **Current**: Offline golden Arabic/English dataset (`backend/tests/evals/`) with `FakeLLMClient` gating merges in CI.
- **Target**:
  - **Versioned prompts & scoring profiles**: `PROMPT_VERSION` and `SCORING_VERSION` constants (logged in traces, embedded in cache keys).
  - **Weekly live eval** (scheduled + manual `workflow_dispatch`, `@pytest.mark.live`) against the **real primary and fallback models** with a per-run case cap to bound spend; skips gracefully if provider secrets are absent; gate = **≥ 90 % pass** (`INV-07`, `D24`).
  - **Gradual rollout**: ECS Fargate rolling/blue-green with health-gated cut-over; App Runner rollback by redeploying the previous immutable image tag. Rollback stays one command.
  - **Feedback loop**: 👎-rated traces are reviewed weekly and turned into new golden cases.
- **Decision D14**: Versioned prompts/weights, weekly live eval gate ≥ 90 %, gradual rollout + instant rollback, 👎 → new eval cases.

---

## 4. Complete Target Architecture

```mermaid
flowchart TD
    User["Shopper (EG / SA / AE) - Arabic RTL / English"] --> FE["Next.js RTL Web App (SSE client, feedback buttons)"]
    Tenant["Future B2B Tenant (API key)"] -.-> Edge

    subgraph A["A - Online Request Path"]
        FE --> Edge["AWS WAF + ALB / App Runner (edge rate limit, TLS)"]
        Edge --> GW["FastAPI Gateway: signed session / tenant key, per-IP RPM, daily quota, spend cap"]
        GW --> IG["Input Guardrails (injection, PII, card, bidi)"]
        IG --> L2["L2 Response Cache (intent + market + lang + versions)"]
        L2 --> Router["Router: Tier-0 Rules / Tier-1 LLM / Spend-cap mode"]
        Router --> OG["Output Guardrails (grounding, URLs, prices, Never-Say)"]
        OG -->|"SSE: intent, offers, summary"| FE
    end

    subgraph B["B - Controlled Execution"]
        Router --> MGW["Model Gateway: deadline budget, circuit breakers"]
        MGW --> Gemini["Gemini 2.5 Flash (primary)"]
        MGW --> Groq["Groq Llama 3.3 70B (fallback)"]
        MGW --> Rules["Rule Parser + Template (final fallback)"]
        Router --> Cat["CatalogProvider + L1 Cache + distributed single-flight"]
        Cat --> Serper["Serper Shopping API (Noon / Amazon)"]
        Cat --> Seed["Seed Catalog (offline / demo)"]
        Cat -.-> ERP["Future Tenant Catalog / ERP"]
        Router --> Rank["Deterministic Value Scorer (Bayesian, anti-accessory)"]
    end

    subgraph C["C - State and Data Freshness"]
        Redis[("Redis 7: L1/L2 cache, rate limit, quotas, spend counter, locks")]
        PG[("PostgreSQL 16: signed sessions, feedback")]
        SM["AWS Secrets Manager: API keys, HMAC signing key"]
    end

    subgraph D["D - Production Operations"]
        Obs["Langfuse traces + structlog + CloudWatch dashboards and alerts"]
        Evals["Golden evals: offline CI gate + weekly live gate"]
        Release["CI/CD: GitHub Actions, ECR, rolling deploy, one-command rollback"]
    end

    GW --- Redis
    L2 --- Redis
    Cat --- Redis
    Router --- PG
    MGW -.-> Obs
    Router -.-> Obs
    Obs -.->|"thumbs-down traces"| Evals
    Evals --> Release
```

### 4.1 One request, end to end
Message: *"عايز سماعة بلوتوث أنكر من نون مصر بأرخص سعر وأعلى تقييم"*
1. **Edge & gateway** — WAF passes; gateway verifies the signed session cookie (or issues one), checks per-IP RPM, the session's daily quota, and the global spend cap.
2. **Input guardrails** — no injection, PII, or card data; language detected as Arabic.
3. **Router (Tier 0?)** — no prior intent to refine → escalate to Tier 1.
4. **Model gateway** — Gemini breaker closed → intent extraction within 1.2 s (`scope = shopping`, query, `store = noon`, `country = EG`, exclusions).
5. **L2 response cache** — key built from intent + `EG` + `ar` + versions → miss.
6. **Catalog** — L1 miss → distributed single-flight lock → Serper call within budget → offers stored in L1.
7. **Ranking** — deterministic Bayesian value score → Top-3 (SSE `offers` event sent immediately).
8. **Summary** — deterministic Arabic template → output guardrails pass → SSE `summary` + `done`; result written to L2.
9. **Observability** — full trace (tier, cache layers, latency per stage, tokens, cost) recorded; user's 👍/👎 attaches to the trace.

---

## 5. Decision Log

| # | Decision | Source |
|:---|:---|:---|
| D1 | Deliverable = new `spec/system-design.md` applying the guide framework + gap analysis | Interview Q1 |
| D2 | English document in `spec/` for consistency with other spec docs | Interview Q2 |
| D3 | Size for 10k DAU × 5 msgs, ×10 normal peak, ×20 sale peak (≈ 120 req/s) | Interview Q3 |
| D4 | Server-signed anonymous sessions (B2C) + per-tenant API keys (B2B target) | Interview Q4 |
| D5 | Per-session daily quota (150) + global daily LLM spend cap → Tier-0 mode, clear Arabic 429 message | Interview Q5 |
| D6 | `scope` field inside the existing intent call (no extra call) + "Never Say" list | Interview Q6 |
| D7 | Three cache layers (L1 catalog, L2 post-guardrail response, L3 provider prompt cache); vector semantic cache deferred | Interview Q7 |
| D8 | TTL 30 min / 10 min sale mode, visible "last updated", version-in-key invalidation | Interview Q8 |
| D9 | No human-in-the-loop path (read-only advisor); revisit if write actions are added | Interview Q9 |
| D10 | Tier-0 rules → Tier-1 fast LLM; template summary by default | Interview Q10 |
| D11 | 3 s deadline budget, per-provider circuit breakers, single in-budget Serper retry | Interview Q11 |
| D12 | Autoscale 2–10, SSE streaming, distributed single-flight, no queue, cache warming | Interview Q12 |
| D13 | CloudWatch + Langfuse dashboard, five alerts, rollback trigger, 👍/👎 feedback | Interview Q13 |
| D14 | Versioned prompts/weights, weekly live eval gate ≥ 90 %, gradual rollout, 👎 → eval cases | Interview Q14 |
| D15 | Gaps tracked in this document only; proposed post-MVP phase; no roadmap/code edits now | Interview Q15 |
| D16 | Availability target: 99.9 % GA (configurable templates); closed beta runs at 99.5 % / 1 instance | Interview 2026-12-09 |
| D17 | Daily spend cap covers LLM + search: \$40/day GA, \$5/day closed-beta default; cache-only degraded fallback when exceeded | Interview 2026-12-09 |
| D18 | Daily quotas: 150 msgs/session/day + 500 msgs/IP/day (both configurable) | Interview 2026-12-09 |
| D19 | Signed sessions: backend HMAC signing, Next.js `HttpOnly` per-market cookie map, header token for API clients | Interview 2026-12-09 |
| D20 | Remove raw `session_id` from `POST /api/v1/chat`; reject invalid/unsigned tokens with `HTTP 401` | Interview 2026-12-09 |
| D21 | Per-provider circuit breakers stored in-memory per container | Interview 2026-12-09 |
| D22 | Redis outage policy: quotas fail-open (local fallback counter), spend cap fails-closed (Tier-0 + cache only + alert) | Interview 2026-12-09 |
| D23 | Infra & 120 req/s load test: templates + local mock-provider script (`k6`/`Locust`) in repo; live AWS deploy/test manual with approval | Interview 2026-12-09 |
| D24 | Live eval workflow: weekly + manual dispatch, skips gracefully without secrets, capped cases per run | Interview 2026-12-09 |
| D25 | Thumbs 👍/👎 feedback logged as Langfuse trace score + `structlog` (no new DB table/migrations) | Interview 2026-12-09 |
| D26 | Schedule `G1`–`G11` across Phase 5 (security/cost/reliability) and Phase 6 (performance/ops); keep `G12` post-MVP | Interview 2026-12-09 |
| D27 | Pause `v0.1.0-rc1` launch review until Phases 5–6 complete, then re-run on a new RC | Interview 2026-12-09 |

---

## 6. Pre-Launch Checklist (Guide → Project Status)

| # | Checklist item | Status | Notes |
|:---|:---|:---|:---|
| 1 | Requirements with numeric targets | ✅ | §1 + `mission.md` |
| 2 | Back-of-envelope estimate | ✅ | §2 (this doc) |
| 3 | Every user authenticated; identity enforced in tools | ⚠️ | Client-supplied `session_id` → signed sessions (G1) |
| 4 | Per-user rate limits & quotas | ⚠️ | RPM + WAF exist; daily quota & spend cap missing (G2) |
| 5 | Input/output guardrails + signed-off "never say" list | ⚠️ | Guardrails strong; scope + Never-Say list missing (G3) |
| 6 | Cache policy (what, threshold, expiry, invalidation) | ⚠️ | L1 exists; L2, versioned keys, prompt cache missing (G6, G7) |
| 7 | Freshness target per data source | ⚠️ | TTL exists; sale mode + "last updated" missing (G7) |
| 8 | Escalation rules | ✅ | Explicitly N/A (D9) |
| 9 | Router → cheapest sufficient approach | ⚠️ | Failover only; Tier-0 missing (G4) |
| 10 | Timeouts, retries, tested fallback provider | ⚠️ | Timeouts exceed budget; no breakers (G5) |
| 11 | Load test at peak; streaming on | ❌ | No SSE, no load test (G8, G11) |
| 12 | Tracing, dashboards, alerts | ⚠️ | Tracing ✅; dashboards/alerts missing (G9) |
| 13 | Golden eval gate + rollback plan | ⚠️ | Offline gate ✅; live gate, versions, rollout missing (G10) |

---

## 7. Gap Analysis & Proposed Post-MVP Phase

### 7.1 Prioritized gaps
| ID | Gap | Block | Priority | Why this priority |
|:---|:---|:---|:---|:---|
| G1 | Server-signed anonymous sessions (stop trusting client `session_id`) | 01 | **High** | Privacy/security: prevents session cross-reads (guide Q12) |
| G2 | Per-session daily quota + global daily spend cap with Tier-0 mode | 02 | **High** | Hard cost ceiling; abuse protection |
| G3 | `scope` field in intent + "Never Say" list + evals | 03 | **High** | Reputation risk (off-topic/essay abuse, false promises) |
| G5 | Deadline budget (3 s) + per-provider circuit breakers; fix 8 s / 2 s timeouts | 08 | **High** | Current config cannot meet P95 during an outage |
| G4 | Tier-0 rule router for greetings & simple follow-ups | 07 | **Medium** | ≈ 30 % fewer LLM calls; lower latency |
| G6 | L2 response cache + L3 provider prompt caching + version-in-key | 04 | **Medium** | Cost + latency at peak |
| G7 | Sale mode TTL + "last updated" on cards | 05 | **Medium** | Trust in price freshness |
| G8 | SSE streaming endpoint + frontend progressive rendering | 09 | **Medium** | Perceived latency; touches frontend contracts |
| G9 | CloudWatch dashboard, five alerts, rollback trigger, 👍/👎 feedback | 10 | **Medium** | "No trace, no debugging"; enables G10 loop |
| G10 | Versioned prompts/weights, weekly live eval gate, rollout/rollback | 11 | **Medium** | Prevents silent prompt/model regressions |
| G11 | Distributed single-flight, autoscaling 2–10 config, cache warming, load test at 120 req/s | 09 | **Low** | Needed before the first sale season, not day one |
| G12 | B2B per-tenant API keys, quotas, scoring profiles | 01 | **Low** | Target design; only when the first tenant signs |

### 7.2 Scheduled hardening phases (in `spec/roadmap.md`)
**Phase 5 — Security, Cost Controls & Reliability Hardening**
- **Feature 5.1** — Signed anonymous sessions (cookie map + header, remove raw `session_id` → `401`), per-session/per-IP quotas, and global daily spend cap (`G1`, `G2`) — *Sensitive area*
- **Feature 5.2** — Scope guardrail + "Never Say" list, Tier-0 router + template summary default, and 3 s deadline budget + per-container circuit breakers (`G3`, `G4`, `G5`)

**Phase 6 — Performance, Streaming & Production Operations**
- **Feature 6.1** — L2/L3 caching, versioned keys, `SALE_MODE` TTL + "last updated", and SSE streaming (`G6`, `G7`, `G8`)
- **Feature 6.2** — Thumbs feedback (Langfuse + `structlog`), CloudWatch dashboard/alerts/rollback runbook, and weekly/manual live eval workflow (`G9`, `G10`) — *Sensitive area*
- **Feature 6.3** — Distributed single-flight, configurable autoscaling templates, cache warming script, and local mock-provider 120 req/s load test (`G11`)
- `G12` stays in the Post-MVP Expansion Horizon (B2B).

---

## 8. Open Questions (Resolved)
1. **Availability target**: **Resolved (`D16`)** — 99.9 % monthly for GA via configurable templates (`min 2–10`, Multi-AZ); closed beta defaults to 99.5 % with 1 instance.
2. **Daily spend cap value**: **Resolved (`D17`, `D22`)** — \$40/day GA, \$5/day closed-beta default, covering both LLM + search; cache-only degraded fallback on breach or Redis outage.
3. **Session quota value**: **Resolved (`D18`)** — 150 messages/session/day paired with 500 messages/IP/day against session-reset abuse.
4. **Weekly live eval secrets**: **Resolved (`D24`)** — weekly + manual workflow skips gracefully when provider secrets are missing, caps cases per run, and keys are added manually by the project owner.
