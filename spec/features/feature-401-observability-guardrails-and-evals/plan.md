# Plan: Feature 4.1 — LLMOps Observability, Post-LLM Prose Guardrails & Golden Evaluation Suite

- **Roadmap ID**: Feature 4.1
- **Folder**: `spec/features/feature-401-observability-guardrails-and-evals/`
- **Phase branch**: `phase/4-llmops-evals-and-aws-deployment`
- **Size**: Medium (5 execution groups across observability adapters, settings/logging, post-LLM output prose guardrails, workflow/FastAPI wiring, and golden evaluation suite)
- **Status**: Committed

---

## 1. Objective & Why

Deliver production-grade **LLMOps observability**, **defense-in-depth post-LLM output guardrails**, and an **automated Arabic/English golden evaluation gate** for the AI for E-Commerce backend ([`spec/mission.md`](../../mission.md) §4 & §6, [`spec/roadmap.md`](../../roadmap.md) Phase 4 — Feature 4.1, and folded Phase 2 backlog [`2026-11-15-phase2-post-llm-and-distributed-rate-limit-followups.md`](../../backlog/2026-11-15-phase2-post-llm-and-distributed-rate-limit-followups.md)).

Specifically, this feature proves and continuously monitors:
1. **Unit cost transparency & ceiling (`<= $0.002` per uncached query)** via deterministic per-model token + Serper search cost accounting emitted to `Langfuse` and structured JSON logs.
2. **Traceability & operational diagnostics** via `structlog` JSON logs correlated by `X-Request-ID`, with zero secret or PII leaks (`INV-01`, `INV-09`).
3. **Zero hallucination defense-in-depth (`INV-05`)** via deterministic validation of Call #1 (`clarification_question`) and Call #2 (`ChatResponse.reply`) prose before returning to the shopper.
4. **Automated quality gate (`backend/tests/evals/`)** validating `>= 90%` Top-3 relevance & intent accuracy, `100%` anti-accessory/safety compliance, `0%` hallucinated prices/links, and `<= 2` LLM calls per turn — 100% offline in CI (`INV-07`).

---

## 2. Scope

### In scope
- **Hexagonal Observability Port & Models**:
  - Typed internal telemetry/trace models (`LLMCallUsage`, `TurnTraceRecord`, `SearchTraceRecord`, `CostBreakdown`) in `backend/src/commerce_ai/domain/models.py` (internal only — zero breaking changes to public REST contracts).
  - Abstract `TelemetryTracer` protocol in `backend/src/commerce_ai/domain/ports.py`.
- **Observability Adapters (`backend/src/commerce_ai/adapters/observability/`)**:
  - Deterministic model & Serper USD pricing calculator (`pricing.py`) with configurable defaults for `gemini/gemini-2.5-flash`, `groq/llama-3.3-70b-versatile`, `openai/gpt-4o-mini`, `fake`, and `serper` calls, computing exact `Decimal` / rounded float USD unit costs.
  - `NoOpTracer` (`noop.py`) — zero-overhead, zero-network default when Langfuse keys are absent or `OBSERVABILITY_MODE=noop`.
  - `LangfuseTracer` (`langfuse.py`) — lightweight async `httpx` client posting batched trace + generation/span events to `<LANGFUSE_HOST>/api/public/ingestion` with HTTP Basic Auth (`LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY`), strict bounded timeout (`langfuse_timeout_seconds`, default `1.5s`), PII/secret redaction, and graceful error swallowing (`INV-08`).
  - `create_telemetry_tracer` factory (`factory.py`) selecting `LangfuseTracer` vs `NoOpTracer` based on `AppSettings`.
  - `structlog` structured JSON logging configuration (`logging.py`) binding `request_id` via contextvars, scrubbing URL credentials / API keys (`AIza`, `sk-`, `gsk_`, `pk-lf-`, `sk-lf-`) / `AppSettings` secrets, and integrating cleanly with FastAPI middleware & lifespan.
- **Configuration & Secret Redaction Updates**:
  - Add `structlog` dependency to `backend/pyproject.toml` and update `backend/uv.lock`.
  - Add Langfuse & observability fields to `AppSettings` (`backend/src/commerce_ai/config/settings.py`): `observability_mode` (`auto | noop | langfuse`), `langfuse_public_key` (`SecretStr | None`), `langfuse_secret_key` (`SecretStr | None`), `langfuse_host` (`str`, default `"https://cloud.langfuse.com"`), `langfuse_timeout_seconds` (`float`, default `1.5`), `log_json` (`bool`, default `True`), plus `safe_summary()` redaction and `scrub_error_text()` support for Langfuse keys (`pk-lf-*`, `sk-lf-*`).
  - Sync `backend/.env.example` with the new documented observability variables (names and defaults only, zero secrets).
- **Post-LLM Output Prose Guardrails (Folded Phase 2 Backlog)**:
  - Deterministic `validate_llm_output_prose(...)` in `backend/src/commerce_ai/agent/guardrails.py` enforcing 3 checks:
    1. **Unverified external URLs / markdown links**: reject any URL/domain in `clarification_question`; in `reply`, allow only URLs matching the turn's verified `top_offers` URLs.
    2. **System-prompt & secret leakage markers**: reject leaked prompt instructions/headers (`SYSTEM PROMPT`, `BEGIN SYSTEM`, `You are an AI shopping`, etc.), connection-string passwords, and API key prefixes.
    3. **Ungrounded currency-tagged prices**: in `reply`, reject currency-tagged monetary amounts (Arabic/English digits + currency labels like `EGP`/`SAR`/`AED`/`جنيه`/`ج.م`/`ريال`/`ر.س`/`درهم`/`د.إ`/`$`) that do not match either a verified `top_offers` price (exact or rounded integer) or `active_intent.max_budget`.
  - Wire into `extract_turn_intent` (`CLARIFY` path in `backend/src/commerce_ai/agent/intent.py`) and `ShoppingAssistantWorkflow._node_explain` (`backend/src/commerce_ai/agent/graph.py`), falling back immediately to deterministic `templates.py` with `degraded_reason="llm_output_guardrail_fallback"` and recording the guardrail violation in telemetry/logs.
- **Workflow & FastAPI Observability Wiring**:
  - Capture per-call `LLMResponse` usage (`provider`, `model`, `input_tokens`, `output_tokens`, `latency_ms`, `used_fallback_model`, `task_name`) inside `intent.py` and `graph.py` without changing public `TurnTelemetry` schema.
  - Emit structured trace records (`record_chat_turn`, `record_direct_search`) from `graph.py` / `routes.py` with `request_id` correlation, redacting user text whenever `status == TurnStatus.REFUSED` (`INV-09`).
  - Bind `request_id` into `structlog.contextvars` inside `RequestIDMiddleware` (`api/middleware.py`) and emit one structured request-completion log per HTTP request.
  - Wire tracer creation and clean shutdown (`aclose`) inside `main.py` (`create_app` / `_lifespan`), supporting dependency injection for tests.
- **Golden Arabic/English Evaluation Suite (`backend/tests/evals/`)**:
  - Curated `backend/tests/evals/golden_dataset.json` containing **32 scenarios** across `EG`, `SA`, `AE` covering:
    - Egyptian Arabic, Gulf Arabic, MSA Arabic, English, and mixed AR/EN queries.
    - Multi-turn conversational refinement (budget tightening, store switch, market switch, `COMPARE` on saved offers).
    - Anti-accessory filtering traps (cases/cables/chargers/straps excluded when searching core devices).
    - 1-review 5-star Bayesian rating traps (high-confidence 4.7–4.8 items outranking 1-review 5.0 items).
    - Budget caps, store filters (`noon` / `amazon` / `both`), honest `< 3` partial degradation, and `0`-match honesty.
    - Adversarial input guardrails (Arabic & English prompt injection, credit card/CVV/password/national ID PII refusal).
    - Post-LLM output prose guardrail probes (injected unverified URL, leaked system prompt, fabricated currency-tagged price → automatic template fallback).
  - Deterministic offline `pytest` evaluation harness (`backend/tests/evals/test_golden_evals.py`) runnable via `uv run --directory backend pytest tests/evals -v`, verifying `>= 90%` aggregate pass rate, `100%` safety/anti-accessory/zero-hallucination compliance, `<= 2` LLM calls, and `<= $0.002` estimated uncached unit cost.
  - Opt-in live evaluation module (`backend/tests/evals/test_live_evals.py`) marked with `@pytest.mark.live` (deselected by default per `INV-07`) allowing engineers to run a subset against real `GEMINI_API_KEY` / `GROQ_API_KEY` when desired.

### Out of scope (explicit exclusions)
- **No frontend edits**: Zero changes to `frontend/**` and zero breaking changes to Phase 2/3 REST response schemas (`ChatResponse`, `TurnTelemetry`, `SearchResponse`, `MarketsResponse`, `HealthResponse`).
- **No Feature 4.2 or Sensitive Area edits**: Zero changes to `infra/aws/**`, `infra/docker/**`, `docker-compose.yml`, `.github/workflows/**`, `backend/src/commerce_ai/config/security*`, or `backend/migrations/**`.
- **No Redis distributed rate limiter**: Deferred to Feature 4.2 per Phase 4 Decision `P2`.
- **No official `langfuse` SDK package**: Using lightweight async `httpx` ingestion per Decision `P3`.
- **No `spec/sdd-profile.md` or `CHANGELOG.md` edits**: Handled at Phase close / Step 9 per `sdd-conventions`.

---

## 3. Decisions

| # | Decision | Source | Rationale |
|:---|:---|:---|:---|
| D1 | Use abstract `TelemetryTracer` port (`domain/ports.py`) + lightweight `httpx` `LangfuseTracer` (`/api/public/ingestion`) + `NoOpTracer` default + `structlog` JSON logging | Human answer (Q4) + `tech.md` (`INV-02`, `INV-07`, `INV-08`) | Zero heavy SDK conflicts, strict `mypy` compatibility, 100% offline `MockTransport` testing, and safe zero-op default. |
| D2 | Preserve existing Phase 2/3 public REST contracts (`ChatResponse`, `TurnTelemetry`, `SearchResponse`, `HealthResponse`) 100% unchanged; keep token counts & USD cost in traces and structured logs | Human answer (Q5) | Prevents Phase 3 frontend drift while delivering full LLMOps cost visibility. |
| D3 | Implement 3-part deterministic post-LLM prose guardrail (unverified URLs, prompt/secret leakage, ungrounded currency-tagged prices whitelisting verified offer prices & active `max_budget`) with immediate `templates.py` fallback | Human answer (Q6) + Phase 2 backlog + `INV-01`, `INV-05`, `INV-08` | Blocks hallucinated links/prices and prompt leaks inside free-text replies while avoiding false positives on legitimate budget phrasing. |
| D4 | Build a 32-scenario curated `golden_dataset.json` + offline `pytest tests/evals -v` gate (`>= 90%` overall, `0%` hallucination, `<= 2` calls, `<= $0.002` cost) + opt-in `@pytest.mark.live` eval harness | Human answer (Q7) + `spec/mission.md` §6 + `INV-07` | Meets every MVP metric reproducibly offline in CI while supporting optional live model benchmarking. |
| D5 | Never log or send raw user messages to Langfuse on `TurnStatus.REFUSED` turns (substitute `"[REDACTED_REFUSED_INPUT]"`) | `spec/tech.md` `INV-09` + agent security default | Prevents credit cards, CVVs, passwords, or national IDs submitted by users from persisting into logs or third-party observability clouds. |
| D6 | Add `structlog` to `backend/pyproject.toml` and lock via `uv lock` | `spec/tech.md` §1 (confirmed target) | Activates the constitution-approved structured logging library cleanly. |

---

## 4. Relevant Existing Architecture

- `backend/src/commerce_ai/config/settings.py`: `AppSettings`, `redact_url_password`, `safe_summary()` (`INV-01`).
- `backend/src/commerce_ai/domain/ports.py`: Hexagonal ports (`CatalogProvider`, `CacheStore`, `LLMClient`, `SessionRepository`) (`INV-02`).
- `backend/src/commerce_ai/domain/models.py`: `LLMResponse` (already carries `provider`, `model`, `input_tokens`, `output_tokens`, `latency_ms`, `used_fallback_model`), `TurnTelemetry`, `ChatTurnResult`, `RankedOffer`.
- `backend/src/commerce_ai/agent/guardrails.py`: Existing zero-token pre-LLM input guardrails (`check_input_guardrails`) and Arabic/digit normalization helpers.
- `backend/src/commerce_ai/agent/intent.py` & `graph.py`: Bounded LangGraph workflow (`<= 2` LLM calls/turn) with deterministic `templates.py` fallbacks.
- `backend/src/commerce_ai/api/middleware.py`, `errors.py`, `routes.py`, `dependencies.py`, `main.py`: `RequestIDMiddleware`, `scrub_error_text()`, lifespan resource management, and FastAPI endpoints.
- `backend/src/commerce_ai/adapters/catalog/seeds/{eg,sa,ae}.json`: 58 validated regional offers across 5 product categories backing offline golden evals.

---

## 5. Proposed Approach

```mermaid
sequenceDiagram
    participant Client as Caller / Eval Harness
    participant MW as RequestIDMiddleware + structlog
    participant Route as FastAPI Route (/chat or /search)
    participant WF as ShoppingAssistantWorkflow
    participant PG as Post-LLM Prose Guardrail
    participant TR as TelemetryTracer (Langfuse / NoOp)

    Client->>MW: HTTP Request (optional X-Request-ID)
    MW->>MW: Bind request_id to structlog.contextvars
    MW->>Route: Dispatch
    Route->>WF: run_turn(..., request_id=request_id)
    WF->>WF: Input guardrails -> Call #1 (intent) -> Catalog -> Rank -> Call #2 (explain)
    WF->>PG: Validate Call #1 clarify / Call #2 reply (URLs, prompt/secret, currency prices)
    alt Prose Violation Detected
        PG-->>WF: Reject + violation reason
        WF->>WF: Fallback to deterministic templates.py + degraded_reason
    end
    WF->>TR: record_chat_turn(TurnTraceRecord with token counts, USD cost, redacted input if REFUSED)
    TR-->>WF: Non-blocking / bounded timeout (swallows errors per INV-08)
    WF-->>Route: ChatTurnResult (unchanged public schema)
    Route-->>MW: ChatResponse
    MW->>MW: Emit 1 structured JSON request log + clear contextvars
    MW-->>Client: HTTP Response + X-Request-ID
```

### Key Design Boundaries
- **Cost Accounting (`adapters/observability/pricing.py`)**: Pure deterministic pricing table mapping `(provider, model)` prefixes to `(input_usd_per_1m, output_usd_per_1m)` using `Decimal` plus configurable `serper_cost_per_call_usd` (default `Decimal("0.0005")` on live cache-miss Serper calls, `Decimal("0")` on seed or cache hit). Unknown live models fall back cleanly to a documented conservative Tier-1 default rate and flag `pricing_fallback=True` in trace metadata.
- **Langfuse Ingestion Payload (`adapters/observability/langfuse.py`)**: Builds a single batched `POST {langfuse_host}/api/public/ingestion` request containing `trace-create` plus nested `generation-create` (for each LLM call with `usage` input/output tokens and `costDetails`) and `span-create` (for catalog lookup & ranking) events, authenticated with HTTP Basic Auth (`public_key`, `secret_key`), respecting `langfuse_timeout_seconds` and silently recording a scrubbed warning log on any transport/HTTP failure (`INV-08`).
- **Post-LLM Prose Guardrail (`agent/guardrails.py`)**:
  - `OutputGuardrailResult(allowed: bool, reason_code: str | None)`
  - `validate_llm_output_prose(text: str, *, mode: Literal["reply", "clarify"], allowed_offers: Sequence[RankedOffer] = (), max_budget: Decimal | None = None, settings: AppSettings | None = None) -> OutputGuardrailResult`
  - Normalizes Arabic-Indic digits (`٠–٩`) to ASCII digits before extracting currency-tagged amounts; verifies extracted numbers against verified offer prices (`offer.price` exact or rounded integer) and `max_budget` (exact or rounded integer); rejects any URL not in `{offer.offer.url}` (or any URL at all in `clarify` mode); rejects prompt-leakage patterns and API key/credential markers.
- **Golden Evaluation Suite (`backend/tests/evals/`)**:
  - `golden_dataset.json`: Schema-validated list of 32 scenarios (`eval_id`, `category`, `dialect`, `country`, `turns`, `expected_action`, `expected_status`, `expected_store`, `max_budget`, `forbid_accessory_keywords`, `must_include_offer_ids` / `must_exclude_offer_ids`, `simulated_llm_output`, etc.).
  - `eval_runner.py`: Reusable offline evaluator wired against `SeedCatalogProvider`, `InMemorySessionStore`, `FakeLLMClient` (plus programmable adversarial LLM stubs for post-LLM guardrail & multi-turn scenarios), and a recording `TelemetryTracer` asserting `>= 90%` overall accuracy, `100%` hard-invariant checks (`INV-04`, `INV-05`, `INV-09`, anti-accessory), and `<= $0.002` cost.

---

## 6. Expected Files / Areas Affected

| Path | Change | Purpose |
|:---|:---|:---|
| `backend/pyproject.toml` | Modify | Add `structlog>=24.4,<26.0` runtime dependency and register `evals` marker if needed |
| `backend/uv.lock` | Modify | Re-lock dependencies cleanly (`uv lock --check` green) |
| `backend/.env.example` | Modify | Document `OBSERVABILITY_MODE`, `LANGFUSE_TIMEOUT_SECONDS`, `LOG_JSON` alongside existing `LANGFUSE_*` vars |
| `backend/src/commerce_ai/config/settings.py` | Modify | Add observability/Langfuse typed settings, `SecretStr` validation, `safe_summary()` redaction |
| `backend/src/commerce_ai/domain/__init__.py` | Modify | Export internal trace & cost models (`LLMCallUsage`, `CostBreakdown`, `TurnTraceRecord`, `SearchTraceRecord`) |
| `backend/src/commerce_ai/domain/models.py` | Modify | Add internal trace & cost models (`LLMCallUsage`, `CostBreakdown`, `TurnTraceRecord`, `SearchTraceRecord`) |
| `backend/src/commerce_ai/domain/ports.py` | Modify | Add `@runtime_checkable class TelemetryTracer(Protocol)` |
| `backend/src/commerce_ai/adapters/observability/__init__.py` | Create | Package exports |
| `backend/src/commerce_ai/adapters/observability/pricing.py` | Create | Deterministic `Decimal` token + Serper USD cost calculator |
| `backend/src/commerce_ai/adapters/observability/logging.py` | Create | `structlog` JSON configuration, `request_id` contextvar helpers, secret scrubbing processor |
| `backend/src/commerce_ai/adapters/observability/noop.py` | Create | Zero-overhead `NoOpTracer` |
| `backend/src/commerce_ai/adapters/observability/langfuse.py` | Create | Lightweight async `httpx` Langfuse `/api/public/ingestion` adapter with graceful degradation |
| `backend/src/commerce_ai/adapters/observability/factory.py` | Create | `create_telemetry_tracer(settings, http_client=...)` factory |
| `backend/src/commerce_ai/agent/guardrails.py` | Modify | Add `OutputGuardrailResult` & `validate_llm_output_prose(...)` (URLs, prompt/secret leaks, currency-tagged prices) |
| `backend/src/commerce_ai/agent/intent.py` | Modify | Return Call #1 `LLMCallUsage` metadata and validate Call #1 `CLARIFY` question with `validate_llm_output_prose` |
| `backend/src/commerce_ai/agent/graph.py` | Modify | Validate Call #2 `reply` via `validate_llm_output_prose` (fallback to `templates.py`), track LLM usage/cost, emit `TurnTraceRecord` to `TelemetryTracer` (redacting `REFUSED` input) |
| `backend/src/commerce_ai/api/errors.py` | Modify | Extend `scrub_error_text()` to redact `langfuse_public_key`, `langfuse_secret_key`, and `pk-lf-`/`sk-lf-` prefixes |
| `backend/src/commerce_ai/api/middleware.py` | Modify | Bind/clear `request_id` in `structlog.contextvars` and log structured request summary |
| `backend/src/commerce_ai/api/dependencies.py` | Modify | Add `get_telemetry_tracer` dependency accessor |
| `backend/src/commerce_ai/api/routes.py` | Modify | Pass `request_id` to `workflow.run_turn(...)` and emit `SearchTraceRecord` on `/api/v1/search` |
| `backend/src/commerce_ai/main.py` | Modify | Configure `structlog`, wire `TelemetryTracer` in `create_app()` & `_lifespan` with safe `aclose()` |
| `backend/tests/unit/test_observability.py` | Create | Unit tests for pricing math, `NoOpTracer`, `LangfuseTracer` (`MockTransport` + outage degradation), `structlog` scrubbing, settings redaction |
| `backend/tests/unit/test_output_guardrails.py` | Create | Unit tests for post-LLM URL, prompt-leak, secret, and Arabic/English currency-tagged price guardrails |
| `backend/tests/integration/test_observability_pipeline.py` | Create | End-to-end FastAPI + LangGraph + tracer + structured logging integration tests (including `REFUSED` PII redaction & guardrail fallback) |
| `backend/tests/evals/__init__.py` | Create | Evals test package |
| `backend/tests/evals/golden_dataset.json` | Create | 32 curated Arabic (EG/Gulf/MSA), English, mixed, multi-turn, trap, & adversarial evaluation scenarios |
| `backend/tests/evals/eval_runner.py` | Create | Deterministic evaluation runner & metrics aggregator |
| `backend/tests/evals/test_golden_evals.py` | Create | Mandatory offline `pytest tests/evals -v` quality, grounding, anti-accessory, and cost gate |
| `backend/tests/evals/test_live_evals.py` | Create | Opt-in `@pytest.mark.live` live-model evaluation harness (deselected by default) |

---

## 7. Execution Groups

- **Group 1 — Dependencies, Config & Domain Contracts**: Add `structlog` to `backend/pyproject.toml` + `uv.lock`, extend `AppSettings` & `scrub_error_text()` with Langfuse/observability settings and redaction, update `.env.example`, and add internal trace models (`domain/models.py`) + `TelemetryTracer` protocol (`domain/ports.py`).
- **Group 2 — Observability Adapters (`adapters/observability/`)**: Implement `pricing.py`, `logging.py` (`structlog` JSON + secret scrubber), `noop.py`, `langfuse.py` (`httpx` ingestion + graceful degradation), `factory.py`, and `tests/unit/test_observability.py`.
- **Group 3 — Post-LLM Output Prose Guardrails**: Implement `validate_llm_output_prose` in `agent/guardrails.py`, wire into `intent.py` (`CLARIFY`) and `graph.py` (`_node_explain`) with `templates.py` fallback + `degraded_reason`, and add `tests/unit/test_output_guardrails.py`.
- **Group 4 — Workflow & FastAPI Telemetry/Logging Wiring**: Propagate `request_id` and `LLMCallUsage` through `intent.py`, `graph.py`, `routes.py`, `middleware.py`, `dependencies.py`, and `main.py` (with `REFUSED` PII redaction per `INV-09` and zero REST schema changes), and add `tests/integration/test_observability_pipeline.py`.
- **Group 5 — Golden Arabic/English Evaluation Suite (`backend/tests/evals/`)**: Author `golden_dataset.json` (32 cases), `eval_runner.py`, `test_golden_evals.py` (offline gate), and `test_live_evals.py` (`@pytest.mark.live`), then run full validation (`pytest -v`, `pytest tests/evals -v`, `ruff`, `mypy src`, `npm --prefix frontend test`).

---

## 8. Risks & Trade-offs

| Risk / Trade-off | Impact | Mitigation |
|:---|:---|:---|
| Adding `structlog` requires updating `backend/uv.lock` | Medium (reproducible installs) | Run `uv lock --directory backend` and verify `uv lock --directory backend --check` and full `pytest -v`. |
| Currency-tagged price regex in Arabic/English could misparse ratings (`4.8/5`) or review counts (`1200 تقييم`) as prices | Medium (false template fallback) | Trigger price checking **only** on numbers directly adjacent to explicit currency tokens (`EGP`/`SAR`/`AED`/`جنيه`/`ج.م`/`ريال`/`ر.س`/`درهم`/`د.إ`/`USD`/`$`), never on ratings/counts/ranks, and add positive Arabic/English natural-reply unit tests. |
| `LangfuseTracer` fire-and-forget vs awaited bounded POST during ASGI tests | Medium (flaky async shutdown or slow requests) | Await a bounded `httpx` POST with strict timeout (`1.5s` default) wrapped in `try/except` inside `LangfuseTracer`, keeping async lifecycle deterministic in tests (`MockTransport`) and capping worst-case overhead cleanly. |
| Offline evals using `FakeLLMClient` / rule fallback don't test cloud LLM reasoning directly | Low (expected per `INV-07`) | Complement deterministic offline evals (testing full guardrails, intent parser, seed catalog, ranking math, Bayesian traps, post-LLM guardrails, cost math) with opt-in `@pytest.mark.live` `test_live_evals.py`. |

---

## 9. Open Questions

None — all design decisions were resolved during the Phase 4 interview (`D1`–`D6`, `P1`–`P8`).
