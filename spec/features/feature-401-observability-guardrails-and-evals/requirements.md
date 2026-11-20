# Requirements: Feature 4.1 — LLMOps Observability, Post-LLM Prose Guardrails & Golden Evaluation Suite

> Status: Approved (Gate 1)
> Decisions and behaviours, not implementation micro-details. Every requirement must be testable and map to at least one check in `validation.md`.

## 1. Functional Requirements

| ID | Requirement | Validated by (`validation.md` check) |
|:---|:---|:---|
| R1 | The system must define a hexagonal `TelemetryTracer` protocol (`domain/ports.py`) and typed internal trace/cost models (`domain/models.py`) so `domain/` and `agent/` never import Langfuse, `structlog`, or HTTP SDKs directly (`INV-02`). | T1.1, T5.2 |
| R2 | The system must compute deterministic USD unit costs (`Decimal`-based) per turn from per-call `(provider, model, input_tokens, output_tokens)` usage and live Serper search calls (`$0` on seed or cache hit), supporting configurable default rates for primary/fallback Tier-1 models and safe fallback pricing for unknown model IDs. | T1.2, TX.1 |
| R3 | The system must provide a `NoOpTracer` (default when `LANGFUSE_PUBLIC_KEY` or `LANGFUSE_SECRET_KEY` is unset or `OBSERVABILITY_MODE=noop`) and a lightweight async `httpx` `LangfuseTracer` posting batched trace/generation/span events to `{LANGFUSE_HOST}/api/public/ingestion` with HTTP Basic Auth and a bounded timeout (`LANGFUSE_TIMEOUT_SECONDS`). | T1.3, T2.1, T3.1 |
| R4 | The system must configure structured JSON logging via `structlog` (controlled by `LOG_LEVEL` and `LOG_JSON`), bind `X-Request-ID` per HTTP request in `RequestIDMiddleware`, emit one structured completion log per request, and scrub all secrets (`AppSettings` secrets, URL passwords, `AIza*`, `sk-*`, `gsk_*`, `pk-lf-*`, `sk-lf-*`) across logs and `scrub_error_text()`. | T1.4, T2.2, T3.2, T7.1 |
| R5 | The system must capture per-call LLM token/latency usage across Call #1 (intent) and Call #2 (explanation) and emit `TurnTraceRecord` (for `/api/v1/chat`) and `SearchTraceRecord` (for `/api/v1/search`) correlated with `request_id`, while keeping all public Phase 2/3 REST response schemas (`ChatResponse`, `TurnTelemetry`, `SearchResponse`, `HealthResponse`) 100% unchanged. | T2.1, T2.3, T4.2 |
| R6 | The system must validate Call #2 `ChatResponse.reply` prose deterministically (`validate_llm_output_prose`) against (a) unverified external URLs/markdown links not matching verified `top_offers` URLs, (b) system-prompt/secret leakage markers, and (c) currency-tagged monetary amounts not matching verified `top_offers` prices (exact or rounded integer) or active `max_budget`; any violation must immediately fall back to `templates.py` with `used_template_summary=True` and `degraded_reason="llm_output_guardrail_fallback"`. | T1.5, T2.4, T3.3, TX.1 |
| R7 | The system must validate Call #1 `CLARIFY` `clarification_question` prose deterministically against any URL/link or prompt/secret leakage marker, falling back to the localized deterministic clarification template (`_localized_clarification`) with a `degraded_reason` on violation. | T1.6, T2.4, T3.3 |
| R8 | The system must provide a curated golden evaluation dataset (`backend/tests/evals/golden_dataset.json`, `>= 30` scenarios across `EG`, `SA`, `AE`) covering Egyptian/Gulf/MSA Arabic, English, mixed AR/EN, multi-turn refinement & `COMPARE`, anti-accessory traps, 1-review 5-star Bayesian rating traps, budget/store filtering, honest `< 3` / `0`-match degradation, PII/injection refusal, and post-LLM hallucination probes. | TX.1 |
| R9 | Running `uv run --directory backend pytest tests/evals -v` offline must verify: aggregate pass rate `>= 90%`, `0%` hallucinated prices/ratings/URLs (`INV-05`), `100%` anti-accessory and safety refusal accuracy, `<= 2` LLM calls per turn (`INV-04`), and estimated uncached unit cost `<= $0.002`. | TX.1 |
| R10 | The system must include an opt-in live evaluation module (`backend/tests/evals/test_live_evals.py`) marked with `@pytest.mark.live` (deselected by default in standard `pytest` runs) to benchmark real configured LLM credentials on demand. | T3.4, T4.1 |

## 2. Non-Functional Requirements

| ID | Requirement | Validated by |
|:---|:---|:---|
| NFR1 | **Graceful Observability Degradation (`INV-08`)**: Langfuse HTTP `5xx`, network timeouts, invalid host URLs, or missing credentials MUST NEVER raise unhandled exceptions, break `/api/v1/chat` or `/api/v1/search`, or exceed `langfuse_timeout_seconds` per emission. | T3.1, T2.1 |
| NFR2 | **Zero Secret & PII Leakage (`INV-01`, `INV-09`)**: `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` must be stored as `SecretStr`, masked in `safe_summary()` / `repr()` / `scrub_error_text()` / logs, and `TurnStatus.REFUSED` user messages must be replaced with `"[REDACTED_REFUSED_INPUT]"` before trace or log emission. | T1.4, T2.2, T3.2 |
| NFR3 | **100% Offline Deterministic Execution (`INV-07`)**: `uv run --directory backend pytest -v` and `uv run --directory backend pytest tests/evals -v` must pass 100% offline with zero API keys and zero live network calls in `< 30 s` for targeted/eval runs. | T4.1, TX.1 |
| NFR4 | **Zero False Positives on Valid Bilingual Replies**: `validate_llm_output_prose` must accept valid natural Arabic (including Arabic-Indic digits `٠–٩`) and English summaries referencing verified offer prices (exact or rounded integer), active `max_budget`, star ratings (`4.8/5`), review counts (`1200 تقييم`), and verified store URLs. | T1.5, T1.6 |
| NFR5 | **Strict Static Quality & Lockfile Hygiene**: `ruff check .`, `ruff format --check .`, `mypy src` (`strict = true`), and `uv lock --check` must all exit `0` with zero errors. | T5.1, T5.2, T5.3, T5.4 |

## 3. Constraints (must NOT do / change)

- **C1**: Must uphold all `spec/tech.md` invariants (`INV-01` through `INV-09`).
- **C2**: Must NOT modify any file under `frontend/**` or break existing Phase 2/3 REST contracts (`ChatResponse`, `TurnTelemetry`, `SearchResponse`, `MarketsResponse`, `HealthResponse`, `ErrorResponse`).
- **C3**: Must NOT touch any `spec/sdd-profile.md` Sensitive Areas (`infra/aws/**`, `.github/workflows/**`, `backend/src/commerce_ai/config/security*`, `backend/migrations/**`) or create Feature 4.2 files (`infra/docker/**`, `docker-compose.yml`).
- **C4**: Must NOT add the third-party `langfuse` SDK package (use lightweight `httpx` per `D1`).
- **C5**: Must NOT commit secrets, `.env`, or touch pre-existing untracked/modified `.agents/skills/` files.

## 4. Dependencies & Assumptions

- **Depends on**: Completed Phases 1–3 (`main` at `8ad0a66`), `structlog` added to `backend/pyproject.toml` and locked in `backend/uv.lock`.
- **Environment variables (names only, never values)**: `OBSERVABILITY_MODE`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST`, `LANGFUSE_TIMEOUT_SECONDS`, `LOG_LEVEL`, `LOG_JSON`.
- **Assumptions**:
  - Langfuse public ingestion endpoint `/api/public/ingestion` accepts standard batch JSON events (`trace-create`, `generation-create`, `span-create`) with HTTP Basic Auth (`public_key:secret_key`).
  - Existing 58 curated regional offers across `seeds/{eg,sa,ae}.json` provide sufficient category/brand/price/trap coverage for the 32 golden evaluation scenarios without modifying production seed integrity.
