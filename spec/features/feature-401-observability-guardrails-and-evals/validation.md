# Validation Criteria: Feature 4.1 — LLMOps Observability, Post-LLM Prose Guardrails & Golden Evaluation Suite

> Status: Validated

## 1. Success Definition

Feature 4.1 is completely validated when: (1) `TelemetryTracer` (`NoOpTracer` + `httpx` `LangfuseTracer`), `Decimal` USD cost calculation, and secret-scrubbed `structlog` JSON logging pass unit and FastAPI/LangGraph integration tests 100% offline (`MockTransport`), including silent degradation on Langfuse timeouts/5xx and PII redaction on `REFUSED` turns; (2) deterministic post-LLM output prose guardrails catch unverified URLs, prompt/secret leaks, and ungrounded currency-tagged prices on both Call #1 (`CLARIFY`) and Call #2 (`reply`) with zero false positives on valid Arabic/English summaries; (3) the mandatory offline golden evaluation gate `uv run --directory backend pytest tests/evals -v` passes with `>= 90%` overall accuracy, `0%` hallucination, `100%` anti-accessory & safety compliance, `<= 2` LLM calls, and `<= $0.002` uncached unit cost; and (4) full backend/frontend regression, lockfile check, `ruff`, `mypy src`, and a local FastAPI structured-log HTTP smoke all pass cleanly.

## 2. Requirement Traceability

| Requirement | Checks |
|:---|:---|
| R1 | T1.1, T5.2 |
| R2 | T1.2, TX.1 |
| R3 | T1.3, T2.1, T3.1 |
| R4 | T1.4, T2.2, T3.2, T7.1 |
| R5 | T2.1, T2.3, T4.2 |
| R6 | T1.5, T2.4, T3.3, TX.1 |
| R7 | T1.6, T2.4, T3.3 |
| R8 | TX.1 |
| R9 | TX.1 |
| R10 | T3.4, T4.1 |
| NFR1 | T2.1, T3.1 |
| NFR2 | T1.4, T2.2, T3.2 |
| NFR3 | T4.1, TX.1 |
| NFR4 | T1.5, T1.6 |
| NFR5 | T5.1, T5.2, T5.3, T5.4 |

---

## 3. Verification Tiers

### Tier 1: Unit Verification
- [x] **T1.1** — Hexagonal port & factory resolution: `NoOpTracer` and `LangfuseTracer` both satisfy `isinstance(..., TelemetryTracer)`, `create_telemetry_tracer()` selects `NoOpTracer` when keys are unset or `observability_mode="noop"`, and `domain/`/`agent/` import zero vendor observability modules (`backend/tests/unit/test_observability.py`).
- [x] **T1.2** — Deterministic USD cost calculation: known token counts for `gemini/gemini-2.5-flash`, `groq/llama-3.3-70b-versatile`, `openai/gpt-4o-mini`, `fake`, plus live Serper vs seed/cache-hit calls produce exact expected `Decimal`/USD totals (`<= $0.002` for typical Tier-1 turns), and unknown model names use fallback pricing cleanly (`backend/tests/unit/test_observability.py`).
- [x] **T1.3** — `LangfuseTracer` ingestion contract: using `httpx.MockTransport`, `record_chat_turn` and `record_direct_search` send HTTP Basic Auth (`public_key:secret_key`) POST requests to `{host}/api/public/ingestion` containing valid `trace-create`, `generation-create` (with token usage & USD cost), and `span-create` batch events (`backend/tests/unit/test_observability.py`).
- [x] **T1.4** — `structlog` JSON formatting & secret scrubbing: JSON log lines include `timestamp`, `level`, `event`, and bound `request_id`, while scrubbing `AppSettings` secrets, URL credentials, and `AIza*`/`sk-*`/`gsk_*`/`pk-lf-*`/`sk-lf-*` tokens in both log processors and `scrub_error_text()` + `AppSettings.safe_summary()` (`backend/tests/unit/test_observability.py`).
- [x] **T1.5** — Post-LLM `reply` prose guardrail (`validate_llm_output_prose(..., mode="reply")`): rejects unverified external URLs/markdown links, system-prompt/API-key leaks, and invented currency-tagged prices (Arabic & English, e.g., `500 جنيه` / `199 SAR` not in offers or `max_budget`); accepts valid Arabic/English replies citing verified offer URLs, exact/rounded offer prices (including Arabic-Indic digits `٠–٩`), active `max_budget`, star ratings (`4.8/5`), and review counts (`1200 تقييم`) (`backend/tests/unit/test_output_guardrails.py`).
- [x] **T1.6** — Post-LLM `clarify` prose guardrail (`validate_llm_output_prose(..., mode="clarify")`): rejects any URL/link or prompt/secret leakage in `clarification_question` and accepts clean Arabic/English clarifying questions (`backend/tests/unit/test_output_guardrails.py`).

### Tier 2: Integration Verification
- [x] **T2.1** — End-to-end FastAPI + LangGraph + `LangfuseTracer` (`httpx.MockTransport`) flow across `POST /api/v1/chat` and `POST /api/v1/search` emits correlated `request_id`, LLM generation spans with exact token/cost totals, and catalog/ranking span metadata while keeping HTTP responses healthy (`backend/tests/integration/test_observability_pipeline.py`).
- [x] **T2.2** — `RequestIDMiddleware` + `structlog` integration captures structured JSON HTTP completion logs with matching `X-Request-ID`, and `TurnStatus.REFUSED` (credit card/password/injection) redacts raw user text to `"[REDACTED_REFUSED_INPUT]"` in both structured logs and tracer payloads (`INV-09`) (`backend/tests/integration/test_observability_pipeline.py`).
- [x] **T2.3** — Public REST schema invariance check: `ChatResponse`, `TurnTelemetry`, `SearchResponse`, and `HealthResponse` preserve exact Phase 2/3 JSON keys and types (`extra="forbid"` intact) (`backend/tests/integration/test_observability_pipeline.py`).
- [x] **T2.4** — Adversarial `LLMClient` stub returning (a) unverified external URL in Call #2 `reply`, (b) fabricated currency-tagged price in Call #2 `reply`, and (c) leaked prompt/URL in Call #1 `CLARIFY` triggers automatic fallback to deterministic `templates.py` / localized clarification with `used_template_summary=True` and `degraded_reason="llm_output_guardrail_fallback"` (`backend/tests/integration/test_observability_pipeline.py`).

### Tier 3: Error & Edge-Case Verification
- [x] **T3.1** — Langfuse outage/timeout degradation (`INV-08`): `LangfuseTracer` encountering `httpx.ConnectTimeout`, `httpx.ConnectError`, HTTP `500`, or malformed `LANGFUSE_HOST` never raises or fails user requests, and emits a scrubbed warning (`backend/tests/unit/test_observability.py`, `backend/tests/integration/test_observability_pipeline.py`).
- [x] **T3.2** — Secret non-leakage on Langfuse auth/network errors (`INV-01`): `401 Unauthorized` or exception messages containing `pk-lf-*`/`sk-lf-*` are fully redacted before logging (`backend/tests/unit/test_observability.py`).
- [x] **T3.3** — Edge-case prose validation: obfuscated markdown links `[buy](https://evil.example)`, bare `www.evil.example`, Arabic-Indic digits (`٥٠٠ جنيه`), empty/whitespace LLM output, and `max_budget`-matching phrases are handled deterministically (`backend/tests/unit/test_output_guardrails.py`).
- [x] **T3.4** — Live eval isolation (`INV-07`): `test_live_evals.py` is decorated with `@pytest.mark.live` and deselected automatically by default `pytest` (`addopts = ["-m", "not live"]`).

### Tier 4: Regression Checks
- [x] **T4.1** — Full offline backend test suite passes with zero regressions: `uv run --directory backend pytest -v` (all existing Phase 1–2 tests + new Feature 4.1 unit/integration/eval tests green, `@pytest.mark.live` deselected).
- [x] **T4.2** — Full offline frontend test suite passes with zero regressions (confirming zero API contract breakage): `npm --prefix frontend test` (`40 passed (40)`).

### Tier 5: Build, Lint & Type Checks
- [x] **T5.1** — `uv lock --directory backend --check` exits `0`.
- [x] **T5.2** — `uv run --directory backend mypy src` exits `0` (`strict = true`, zero errors).
- [x] **T5.3** — `uv run --directory backend ruff check .` exits `0`.
- [x] **T5.4** — `uv run --directory backend ruff format --check .` exits `0`.

### Tier 6: Manual / Visual Verification (Optional Live Observability / LLM Smoke for Human at Gate)
- [ ] **T6.1** — *(Optional human live smoke — left unchecked for human execution if live keys are available)*: Launch FastAPI locally with `OBSERVABILITY_MODE=langfuse`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, and optionally `GEMINI_API_KEY`:
  - Send a bilingual Arabic shopping query to `POST http://127.0.0.1:8000/api/v1/chat` and confirm the trace, generation token counts, and estimated USD cost appear in the Langfuse dashboard with matching `request_id`.
  - Optionally run `uv run --directory backend pytest tests/evals/test_live_evals.py -m live -v` with a live LLM key.

### Tier 7: API / CLI / Application Checks
- [x] **T7.1** — Non-interactive local ASGI smoke (`CATALOG_MODE=seed`, `LLM_MODE=fake`, `OBSERVABILITY_MODE=noop`, `LOG_JSON=true`, temp `DATABASE_URL`): launch `uvicorn commerce_ai.main:app`, call `GET /health`, `POST /api/v1/search`, and `POST /api/v1/chat` (including one normal Arabic query and one `REFUSED` PII query), and verify valid HTTP responses, `X-Request-ID` headers, valid JSON structured logs on stdout, and zero leaked PII or secrets.

### Extra Gates (Mandatory from Feature 4.1 onward per `spec/sdd-profile.md`)
- [x] **TX.1** — `uv run --directory backend pytest tests/evals -v` passes 100% offline across all `>= 30` golden scenarios (`EG`/`SA`/`AE`, Egyptian/Gulf/MSA Arabic, English, mixed, multi-turn, traps, adversarial), proving:
  - Aggregate pass rate `>= 90%`
  - `0%` hallucinated prices, ratings, or store URLs (`INV-05`)
  - `100%` anti-accessory exclusion and PII/injection refusal compliance
  - `<= 2` LLM calls per turn (`INV-04`)
  - Estimated uncached unit cost `<= $0.002`

---

## 4. Automated Execution Commands

```text
uv sync --directory backend --all-extras --dev
uv lock --directory backend --check
uv run --directory backend pytest tests/unit/test_observability.py tests/unit/test_output_guardrails.py tests/integration/test_observability_pipeline.py -v
uv run --directory backend pytest tests/evals -v
uv run --directory backend pytest -v
uv run --directory backend ruff check .
uv run --directory backend ruff format --check .
uv run --directory backend mypy src
npm --prefix frontend test
```

*(Note: On Windows PowerShell with Restricted ExecutionPolicy, prepend `$env:LOCALAPPDATA\Programs\nodejs` to `$env:Path` and invoke `npm.cmd --prefix frontend test`.)*

---

## 5. Execution Results (filled in execute mode)

| Check | Result (✅ / ❌ / ⏭ N/A) | Evidence (command output summary, counts) |
|:---|:---|:---|
| T1.1 | ✅ | `tests/unit/test_observability.py::test_tracer_protocol_factory_and_hexagonal_boundary` PASSED (`14 passed in 3.69s` targeted run; `178 passed, 2 deselected` full suite) |
| T1.2 | ✅ | `tests/unit/test_observability.py::test_deterministic_decimal_cost_accounting` PASSED (`gemini/gemini-2.5-flash` uncached turn = `$0.000809 <= $0.002`, `groq`, `openai`, `fake`, fallback pricing) |
| T1.3 | ✅ | `tests/unit/test_observability.py::test_langfuse_tracer_ingestion_payload_and_refused_redaction` PASSED (HTTP Basic Auth + `trace-create`/`generation-create`/`span-create` via `MockTransport`) |
| T1.4 | ✅ | `tests/unit/test_observability.py::test_structlog_json_and_secret_scrubbing_and_settings` PASSED (`timestamp`, `level`, `event`, `request_id` JSON output + `pk-lf-*`/`sk-lf-*`/`AIza*`/`sk-*`/`gsk_*` scrubbing) |
| T1.5 | ✅ | `tests/unit/test_output_guardrails.py::test_reply_prose_guardrail_rejects_unverified_urls_leaks_and_fake_prices` & `test_reply_prose_guardrail_allows_valid_bilingual_replies_and_budget_references` PASSED |
| T1.6 | ✅ | `tests/unit/test_output_guardrails.py::test_clarify_prose_guardrail_checks_and_edge_cases` PASSED |
| T2.1 | ✅ | `tests/integration/test_observability_pipeline.py::test_e2e_langfuse_tracer_correlation_and_costs_across_chat_and_search` PASSED (`request_id`, exact token/cost spans across `/chat` & `/search`) |
| T2.2 | ✅ | `tests/integration/test_observability_pipeline.py::test_middleware_json_logging_and_refused_pii_redaction` PASSED (`[REDACTED_REFUSED_INPUT]` in logs & Langfuse payload) |
| T2.3 | ✅ | `tests/integration/test_observability_pipeline.py::test_public_rest_schemas_unchanged_contract` PASSED (`extra="forbid"` and exact Phase 2/3 field sets preserved) |
| T2.4 | ✅ | `tests/integration/test_observability_pipeline.py::test_adversarial_llm_prose_triggers_template_fallback_and_traces` & `test_output_guardrail_workflow_fallback` PASSED |
| T3.1 | ✅ | `tests/unit/test_observability.py::test_langfuse_outage_timeout_and_401_secret_scrubbing` & `tests/integration/test_observability_pipeline.py::test_langfuse_outage_does_not_fail_chat_or_search` PASSED |
| T3.2 | ✅ | `tests/unit/test_observability.py::test_langfuse_outage_timeout_and_401_secret_scrubbing` PASSED (`pk-lf-*`/`sk-lf-*` scrubbed from warning logs) |
| T3.3 | ✅ | `tests/unit/test_output_guardrails.py::test_clarify_prose_guardrail_checks_and_edge_cases` PASSED |
| T3.4 | ✅ | `uv run --no-sync --directory backend pytest -v` collected `180 items / 2 deselected` (`test_live_llm_intent_extraction_smoke` & `test_live_golden_eval_subset`) |
| T4.1 | ✅ | `uv run --no-sync --directory backend pytest -v` → `178 passed, 2 deselected, 1 warning in 32.18s` |
| T4.2 | ✅ | `npm.cmd --prefix frontend test` → `Test Files 7 passed (7)`, `Tests 40 passed (40)` in `15.27s` |
| T5.1 | ✅ | `uv lock --directory backend --check` → exit `0` (`Resolved 71 packages in 2ms`) |
| T5.2 | ✅ | `uv run --no-sync --directory backend mypy src` → exit `0` (`Success: no issues found in 49 source files`) |
| T5.3 | ✅ | `uv run --no-sync --directory backend ruff check .` → exit `0` (`All checks passed!`) |
| T5.4 | ✅ | `uv run --no-sync --directory backend ruff format --check .` → exit `0` (`75 files already formatted`) |
| T6.1 | Pending (Optional Human Smoke) | Optional manual check left unchecked for human execution with live Langfuse/LLM credentials |
| T7.1 | ✅ | Live `uvicorn commerce_ai.main:app --port 8000` smoke (`CATALOG_MODE=seed`, `LLM_MODE=fake`, `OBSERVABILITY_MODE=noop`, `LOG_JSON=true`, temp DB): `GET /health` (`200`), `POST /api/v1/search` (`200`, `3` offers), `POST /api/v1/chat` Arabic (`200`, `ok`, `3` offers) & `REFUSED` card/password (`200`, `refused`) with matching `X-Request-ID`, `12` valid JSON stdout log lines, and `pii_leaked=False` |
| TX.1 | ✅ | `uv run --no-sync --directory backend pytest tests/evals -v` (`1 passed, 1 deselected in 2.29s`): `32/32` (`100%` pass rate), `0.0000` hallucination rate, `100%` anti-accessory & safety compliance, `max_llm_calls=2`, `max_estimated_unit_cost_usd=$0.0008090`, `mean=$0.00055984375` |
