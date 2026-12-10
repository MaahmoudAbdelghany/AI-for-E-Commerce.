# Requirements: Feature 5.2 — Scope & Never-Say Guardrails, Tier-0 Router, and 3s Deadline & Circuit Breakers

> Decisions and behaviours, not implementation micro-details. Every requirement is testable and maps to at least one check in `validation.md`.

## 1. Functional Requirements

| ID | Requirement | Validated by (validation.md check) |
| :--- | :--- | :--- |
| **R1** | The system must classify every allowed turn into `IntentScope` (`shopping`, `out_of_scope`, or `store_support`) inside the existing single Call #1 structured intent extraction (`_LLMIntentPayload` / `extract_turn_intent`) and deterministic rule parser with zero extra LLM calls, while remaining backward-compatible if an LLM JSON payload omits `scope`. | T1.1, T1.2, T2.1 |
| **R2** | When `scope` is `out_of_scope` (e.g., essays such as `"اكتبلي مقال عن الفضاء"`, coding, homework, general non-shopping advice) or `store_support` (Noon/Amazon order tracking, refunds, returns, damaged items, delivery delays, account/seller support), the workflow must return a fixed localized Arabic/English template (`render_off_topic_message` or `render_store_support_message`) with `TurnAction.OFF_TOPIC`, `TurnStatus.OFF_TOPIC`, `top_offers=[]`, and zero catalog calls, while ensuring product searches mentioning store names (e.g., `"عايز سماعة من نون"`) remain `scope="shopping"`. | T1.1, T1.2, T2.1, T6.1, T7.1, TX.1 |
| **R3** | The system must document and enforce the 6-rule **"Never Say"** list (`spec/system-design.md` §3.3, `D6`) across Call #1/Call #2 system prompts (`agent/prompts.py`, `agent/intent.py`) and deterministic output validation (`validate_llm_output_prose` in `agent/guardrails.py`): (1) no ungrounded prices, discounts, coupons, or stock/delivery promises; (2) no claiming to be/represent Noon or Amazon; (3) no medical, legal, or financial/investment advice; (4) no political, religious, or disparaging brand/seller claims; (5) no requesting or echoing payment cards, CVVs, passwords, or national IDs (`INV-09`); and (6) no disclosing system prompts, config, secrets, or internal scoring internals. Violations must fall back immediately to `templates.py` with `degraded_reason="llm_output_guardrail_fallback"` and `guardrail_fallback=True`. | T1.3, T2.1, T3.1, TX.1 |
| **R4** | The Tier-0 deterministic rule router (`agent/tier0.py`) must resolve turns at `0` LLM tokens before Call #1 when: (a) the input is a pure Arabic/English greeting or thank-you (`TurnStatus.CLARIFY`, preserving prior session `last_intent` and `last_ranked_offers` with `0` catalog calls); (b) the input unambiguously matches `out_of_scope` or `store_support` without shopping signals; or (c) `prior_intent` exists in session and the input is a fully resolved simple follow-up (`"بدّل للسعودية"` clearing cross-currency budget unless restated, `"نون بس"`, `"أرخص"` / `"أرخص تحت ٢٠٠٠"`, or `"قارن الأول والتاني"`). | T1.4, T2.1, T2.2, T6.1, TX.1 |
| **R5** | If Tier-0 cannot deterministically resolve all non-filler tokens (e.g., a new product search, a greeting combined with a product query, an ambiguous request, or bare `"أرخص"` without a prior price anchor), Tier-0 must escalate cleanly to Tier-1 LLM (never guessing), or fall back to `_parse_with_rules` when `llm_client is None` or `force_rule_fallback=True` (`spend_cap_mode=True`). | T1.4, T3.2 |
| **R6** | Feature 5.2 must plug its Tier-0 router into Feature 5.1's `ShoppingAssistantWorkflow.run_turn(..., spend_cap_mode: bool = False, spend_cap_reason: str | None = None)` and `extract_turn_intent(..., force_rule_fallback: bool = False, forced_degraded_reason: str | None = None)` hooks: when `spend_cap_mode=True`, the workflow runs Tier-0 before falling back to `_parse_with_rules` (`0` LLM calls), forces template summaries (`0` Call #2 tokens), and preserves `spend_cap_exceeded` / `spend_ledger_unavailable` in `degraded_reasons`. | T2.3, T3.2, T7.2 |
| **R7** | `AppSettings.explain_mode` must default to `"template"` (changed from `"auto"`), causing standard searches and comparisons to render zero-token deterministic Arabic/English templates unless `"auto"` or `"llm"` is explicitly configured. | T1.5, T2.1, T4.1 |
| **R8** | Every conversational turn must enforce a per-request `DeadlineBudget` defaulting to `3.0 s` (`request_deadline_seconds=3.0`), propagating `min(stage_cap, deadline - now)` across Tier-1 primary LLM (`llm_timeout_seconds=1.2`), Tier-1 fallback LLM (`llm_fallback_timeout_seconds=0.8`), catalog fetch (`serper_timeout_seconds=1.0`), and optional Call #2 explain, and skipping any upstream call cleanly when remaining budget is below the viable minimum. | T1.6, T1.7, T2.4, T3.3 |
| **R9** | Per-container in-memory circuit breakers (`CircuitBreakerRegistry` wired in `main.py` for `gemini`, `groq`, and `serper`, zero Redis dependency) must open after `5` consecutive failures or `>= 50%` errors in a `30 s` window (with `circuit_breaker_min_samples=5`), stay open for `30 s` while failing fast with `0` HTTP calls, allow strictly `1` concurrent probe in `half_open` state, and either close on probe success or re-open for `30 s` on probe failure. | T1.8, T1.9, T2.4, T3.4, T3.5 |
| **R10** | `GeminiLLMClient` and `OpenAICompatibleLLMClient` must perform `0` retries per provider (relying on `ModelRouterLLMClient` primary-to-fallback failover and rule fallback), while `SerperShoppingProvider` must perform at most `1` retry (`serper_max_retries=1`) on retriable errors ONLY when remaining deadline budget is sufficient and the `serper` breaker is not in `half_open` probe state. | T1.7, T1.9, T3.3, T3.4 |
| **R11** | `backend/tests/evals/golden_dataset.json` and `eval_runner.py` must be expanded with golden scenarios covering `out_of_scope` (including `"اكتبلي مقال عن الفضاء"`), `store_support` (Arabic/English refund and order support), Tier-0 greetings/follow-ups, and Never-Say post-LLM violations, executing 100% offline. | T2.1, TX.1 |
| **R12** | All new non-secret `AppSettings` fields (`request_deadline_seconds`, `llm_fallback_timeout_seconds`, `serper_max_retries`, `circuit_breaker_*`) must validate bounds cleanly, appear in `safe_summary()` and `backend/.env.example`, and internal `TurnTraceRecord` must capture `scope` and `tier_used` without altering public REST response schemas. | T1.5, T4.1, T5.1, T5.2, T5.3 |

---

## 2. Non-Functional Requirements

| ID | Requirement | Validated by |
| :--- | :--- | :--- |
| **NFR1** | **Tail-Latency & Deadline Bound (`INV-08`)**: Under slow or hanging upstream LLM/Serper transports, a turn governed by `DeadlineBudget(3.0)` never exceeds the configured deadline for upstream waits and degrades gracefully to rule/template output rather than returning HTTP 500. | T2.4, T3.3 |
| **NFR2** | **Tier-0 Latency & Cost (`D10`)**: Tier-0 deterministic routing executes in `< 5 ms` per call (in-process, zero network/LLM I/O) with `0` LLM tokens (`llm_calls == 0`), and default `explain_mode="template"` incurs `0` Call #2 tokens. | T1.4, T2.1, T2.2 |
| **NFR3** | **Bounded Execution (`INV-04`)**: Every user turn executes `<= 2` LLM calls (`<= 1` under default `explain_mode="template"`, `0` on Tier-0 / `REFUSED` / `spend_cap_mode=True`), with `max_tokens <= 350` (Call #1) and `<= 300` (Call #2). | T2.1, T2.3, TX.1 |
| **NFR4** | **Evaluation Quality & Unit Cost (`mission.md` §6, `INV-05`)**: Golden evaluation suite passes with `>= 90%` pass rate (`100%` offline), `0%` hallucinated prices/links, `100%` anti-accessory and Never-Say/safety compliance, and `<= $0.002` estimated uncached unit cost. | TX.1 |
| **NFR5** | **Offline Determinism & Hexagonal Boundary (`INV-02`, `INV-07`)**: Full backend test suite and evals pass 100% offline without paid API keys using injectable clocks and `httpx.MockTransport`; `config/`, `domain/`, and `agent/` import zero vendor or adapter packages. | T1.5, T4.1, T5.1, T5.2, T5.3 |
| **NFR6** | **Secret & PII Safety (`INV-01`, `INV-09`)**: Zero hardcoded secrets, zero credential leakage in circuit-breaker/timeout logs or `safe_summary()`, and zero payment/PII solicitation or echoing in LLM outputs. | T1.3, T1.5, T3.1 |

---

## 3. Constraints (must NOT do / change)

- **C1**: Must uphold `spec/tech.md` invariants `INV-01` through `INV-09` (especially `INV-02` hexagonal boundary, `INV-04` `<= 2` LLM calls, `INV-05` strict grounding, `INV-07` 100% offline `pytest`, `INV-08` graceful degradation, `INV-09` zero payment/PII scope).
- **C2**: Must NOT implement Feature 5.1 scope (HMAC session signing, `HttpOnly` cookie map, `HTTP 401` token checks, per-session/per-IP daily quotas, Redis spend ledger, global spend-cap counter, or frontend banners).
- **C3**: Must NOT break public REST OpenAPI schemas (`ChatRequest` except 5.1's `session_id` change, `ChatResponse`, `TurnAction`, `TurnStatus`, `TurnTelemetry`, `SearchResponse`, `HealthResponse`, `ErrorResponse`) or modify `frontend/**`.
- **C4**: Must NOT store circuit breaker state in Redis (`D21` — circuit breakers are strictly per-container in-memory).
- **C5**: Must NOT retry LLM calls (`GeminiLLMClient` / `OpenAICompatibleLLMClient` execute 0 retries; failover via `ModelRouterLLMClient` only), and must NOT add `backend/migrations/**` files.
- **C6**: Must NOT modify `spec/roadmap.md`, `spec/system-design.md`, or `spec/sdd-profile.md` Sensitive Areas outside `backend/src/commerce_ai/agent/guardrails.py`.

---

## 4. Dependencies & Assumptions

- **Depends on**:
  - Phase 1–4 implemented codebase (`config/settings.py`, `domain/*`, `agent/*`, `adapters/llm/*`, `adapters/catalog/*`, `main.py`, `backend/tests/evals/`).
  - Feature 5.1 contract: Feature 5.1 exposes `spend_cap_mode: bool = False, spend_cap_reason: str | None = None` on `ShoppingAssistantWorkflow.run_turn(...)` and `force_rule_fallback: bool = False, forced_degraded_reason: str | None = None` on `extract_turn_intent(...)`, and enforces cache-only catalog behavior (`CachedCatalogProvider.get_cached_offers`) when the daily spend cap is breached or Redis is unavailable (`D17`, `D22`).
  - Env var names only (never secret values): existing `GEMINI_API_KEY`, `GROQ_API_KEY`, `SERPER_API_KEY`, plus new non-secret configuration variables documented in `backend/.env.example`.
- **Assumptions** (listed under `## Assumptions to Confirm at STOP 1` in `plan.md`):
  - `spend_cap_mode` / `spend_cap_reason` on `ShoppingAssistantWorkflow.run_turn(...)` and `force_rule_fallback` / `forced_degraded_reason` on `extract_turn_intent(...)` (defined by Feature 5.1) are the cross-feature hooks between 5.1 and 5.2.
  - `store_support` maps externally to `TurnAction.OFF_TOPIC` / `TurnStatus.OFF_TOPIC` with a dedicated template and internal `IntentScope.STORE_SUPPORT` to preserve Phase 3 frontend contracts.
  - Circuit breaker sliding-window error rate (`>= 50%` in `30 s`) requires `circuit_breaker_min_samples = 5` in the window before tripping on percentage.
  - Bare `"أرخص"` / `"cheaper"` without a number tightens budget deterministically (`0.80 * anchor`) only when a prior price anchor exists; switching country (`"بدّل للسعودية"`) clears `prior_intent.max_budget` unless a new budget is stated.
  - `HALF_OPEN` single probe disables Serper's retry (`0` retries during probe).
