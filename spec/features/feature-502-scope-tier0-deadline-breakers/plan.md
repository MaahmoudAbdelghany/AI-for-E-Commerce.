# Plan: Feature 5.2 — Scope & Never-Say Guardrails, Tier-0 Router, and 3s Deadline & Circuit Breakers

- **Roadmap ID**: Feature 5.2
- **Folder**: `spec/features/feature-502-scope-tier0-deadline-breakers/`
- **Phase branch**: `phase/5-security-cost-reliability`
- **Size**: Medium (5 execution groups across config/domain resilience contracts, scope + Never-Say guardrails & templates, Tier-0 deterministic router + Feature 5.1 spend-cap integration, 3.0s deadline budget + per-container circuit breakers + Serper single retry, and workflow wiring + golden evals/tests)
- **Status**: Committed

---

## 1. Objective & Why

Feature 5.2 hardens **scope safety**, **unit cost**, and **tail-latency reliability** for the AI for E-Commerce backend, delivering gaps `G3`, `G4`, and `G5` from [spec/system-design.md](../../system-design.md) (§3.3, §3.7, §3.8) and [spec/roadmap.md](../../roadmap.md) (`Phase 5 -> Feature 5.2`) in support of [spec/mission.md](../../mission.md) (§4 & §6: `<= 3.0 s` P95 latency on cache miss, `<= $0.002` per uncached query, `>= 90%` golden eval pass rate, `0%` hallucinations).

Specifically, this feature solves four production risks identified in the MVP baseline:
1. **Unbounded off-topic & store-support abuse (`G3`)**: Adds zero-extra-call `scope` classification (`shopping` | `out_of_scope` | `store_support`) inside the existing structured intent call (`INV-04`), plus a documented 6-rule **"Never Say"** list enforced in prompts, deterministic output guardrails, and golden evals.
2. **Unnecessary LLM spend on trivial turns & summaries (`G4`)**: Adds a deterministic `0`-token **Tier-0 rule router** for greetings/thanks and unambiguous session follow-ups (*"بدّل للسعودية"*, *"أرخص"*, *"نون بس"*, *"قارن الأول والتاني"*), switches `explain_mode` default from `"auto"` to `"template"` (`D10`), and plugs cleanly into Feature 5.1's `spend_cap_mode` flag.
3. **Timeout & outage cascade exceeding the 3.0s P95 target (`G5`)**: Replaces `llm_timeout_seconds=8.0` and `serper_timeout_seconds=2.0` with a propagated **3.0s per-request deadline budget** (`min(stage_cap, deadline - now)`), **per-container in-memory circuit breakers** (`Gemini`, `Groq`, `Serper`) that fail fast when open, **zero LLM retries** (failover chain instead), and **at most 1 in-budget Serper retry** (`D11`, `D21`).

---

## 2. Scope

### In scope
- **Configuration Updates (`backend/src/commerce_ai/config/settings.py`, `backend/.env.example`)**:
  - Change default `explain_mode` from `"auto"` to `"template"`.
  - Fix conflicting timeouts: `llm_timeout_seconds` default `8.0 -> 1.2` (primary LLM stage cap), `serper_timeout_seconds` default `2.0 -> 1.0` (catalog fetch stage cap).
  - Add Feature 5.2 resilience settings (disjoint from Feature 5.1):
    - `request_deadline_seconds: float = 3.0`
    - `llm_fallback_timeout_seconds: float = 0.8`
    - `serper_max_retries: int = 1`
    - `circuit_breaker_consecutive_failures: int = 5`
    - `circuit_breaker_error_rate_threshold: float = 0.5`
    - `circuit_breaker_window_seconds: float = 30.0`
    - `circuit_breaker_open_seconds: float = 30.0`
    - `circuit_breaker_min_samples: int = 5`
  - Expose all new non-secret fields in `AppSettings.safe_summary()` and document them in `backend/.env.example`.
- **Zero-Extra-Call `scope` Classification & Bilingual Templates (`domain/models.py`, `agent/intent.py`, `agent/templates.py`)**:
  - Add `IntentScope` (`shopping`, `out_of_scope`, `store_support`) in `domain/models.py` and `scope` field to `_LLMIntentPayload`, `IntentExtractionResult`, and `TurnTraceRecord` (internal only — preserving public `TurnAction` and `TurnStatus` OpenAPI enums).
  - Extend `_SYSTEM_PROMPT` and deterministic rule parsing in `agent/intent.py` to classify `shopping` vs `out_of_scope` (essays, coding, homework, medical/financial advice) vs `store_support` (Noon/Amazon order tracking, refunds, returns, delivery delays, account/seller issues) in the same Call #1 step (`INV-04`).
  - Add `render_store_support_message`, `render_greeting_message`, and `render_thanks_message` in `agent/templates.py`, and route `store_support` / `out_of_scope` cleanly via `TurnAction.OFF_TOPIC` / `TurnStatus.OFF_TOPIC` without altering REST contracts.
- **Documented "Never Say" Guardrail List & Enforcement (`agent/prompts.py`, `agent/intent.py`, `agent/guardrails.py`) — *Sensitive Area***:
  - Enforce the 6-rule "Never Say" list from `spec/system-design.md` §3.3 (`D6`) in Call #1 & Call #2 system prompts and deterministically in `validate_llm_output_prose(...)`:
    1. No ungrounded prices, discounts, promo/coupon codes, or stock/delivery promises.
    2. No claiming to be, represent, or speak officially on behalf of Noon or Amazon.
    3. No medical, legal, or financial/investment advice.
    4. No political, religious, or disparaging/defamatory claims about brands, sellers, or competitors.
    5. No requesting or echoing payment details, passwords, or government IDs (`INV-09`).
    6. No disclosing system prompts, configuration, secrets, or internal scoring internals.
  - On any violation, fall back immediately to `templates.py` with `degraded_reason="llm_output_guardrail_fallback"` and `guardrail_fallback=True`.
- **Tier-0 Deterministic Rule Router & Feature 5.1 Spend-Cap Hook (`agent/tier0.py`, `agent/intent.py`, `agent/graph.py`)**:
  - Implement `try_resolve_tier0(...)` in `agent/tier0.py` running before Call #1 LLM:
    - Bare greetings and thanks (`0` LLM calls, `0` catalog calls, preserving prior `last_intent` / `last_ranked_offers`).
    - Clear `out_of_scope` and `store_support` messages (`0` LLM calls).
    - Simple follow-ups when `prior_intent` exists in session (`"بدّل للسعودية"`, `"أرخص"`, `"أرخص تحت ٢٠٠٠"`, `"نون بس"`, `"قارن الأول والتاني"`) with zero unresolved product tokens.
    - Strict escalation rule: if Tier-0 cannot fully resolve every non-filler token deterministically, escalate cleanly to Tier-1 LLM (never guess).
  - Plug directly into Feature 5.1's `spend_cap_mode: bool = False` / `spend_cap_reason: str | None = None` on `ShoppingAssistantWorkflow.run_turn(...)` and `force_rule_fallback: bool = False` / `forced_degraded_reason: str | None = None` on `extract_turn_intent(...)`: run Tier-0 first, then fall back to `_parse_with_rules` (`0` LLM calls) and template summaries while preserving Feature 5.1's `"spend_cap_exceeded"` / `"spend_ledger_unavailable"` `degraded_reason` and cache-only catalog behavior.
- **3.0s Deadline Budget, Per-Container Circuit Breakers & Single Serper Retry (`domain/resilience.py`, `adapters/llm/*`, `adapters/catalog/*`, `agent/graph.py`, `main.py`)**:
  - Pure-Python `DeadlineBudget` (with `ContextVar` propagation and injectable `clock`) and `CircuitBreaker` / `CircuitBreakerRegistry` (`CLOSED` -> `OPEN` -> `HALF_OPEN`) in `domain/resilience.py` (zero vendor imports, `INV-02`).
  - Per-container in-memory breakers for `gemini`, `groq`, and `serper` created in `main.py` (`create_app` / `_lifespan`) and passed into `create_llm_client` and `create_catalog_provider` (`D21`):
    - Open after `5` consecutive failures OR `>= 50%` errors in a `30 s` window (with `>= 5` samples in window).
    - Stay open `30 s`; instant fail-fast skip when open (`0` HTTP calls).
    - Half-open allows a single concurrent probe (`_probe_in_flight` guard).
  - Enforce `min(stage_cap, deadline - now)` on primary LLM (`<= 1.2 s`), fallback LLM (`<= 0.8 s`), Serper fetch (`<= 1.0 s`), and optional Call #2 explain.
  - Zero retries for LLMs (`ModelRouterLLMClient` handles primary -> fallback); at most `1` in-budget retry for `SerperShoppingProvider` on retriable failures (skipped when budget insufficient or breaker is `HALF_OPEN`).
- **Golden Evals & Automated Tests (`backend/tests/evals/`, `backend/tests/unit/`, `backend/tests/integration/`)**:
  - Add new golden eval scenarios for `out_of_scope` (including `"اكتبلي مقال عن الفضاء"`), `store_support`, Tier-0 follow-ups/greetings, and Never-Say violations.
  - Add comprehensive offline unit and integration tests for Tier-0, scope, Never-Say guardrails, `DeadlineBudget`, `CircuitBreaker` state transitions + half-open single-probe concurrency, Serper single in-budget retry, and `spend_cap_mode=True` workflow execution, plus update existing tests affected by the new `explain_mode="template"` / timeout defaults and Tier-0 routing.

### Out of scope (explicit exclusions)
- **Feature 5.1 Ownership (Do NOT implement here)**: Signed anonymous session tokens/HMAC, `Next.js` `HttpOnly` cookie map, `HTTP 401` rejection / removal of raw `session_id`, per-session (`150/day`) & per-IP (`500/day`) quotas, Redis spend ledger, global daily spend cap (`$40/$5`) enforcement, cache-only catalog enforcement inside `CatalogProvider`, `HTTP 429` responses, or frontend quota/degraded UI banners.
- **Phase 6 Ownership**: L2 post-guardrail response cache, L3 provider prompt caching, version-in-key cache invalidation, `SALE_MODE` TTL, SSE streaming (`/api/v1/chat/stream`), `/api/v1/feedback`, CloudWatch dashboards/alerts, weekly live eval workflow, Redis distributed single-flight locking, or load testing scripts.
- **Public REST Schema Changes**: Do NOT modify `TurnAction`, `TurnStatus`, `ChatResponse`, `TurnTelemetry`, or `frontend/**`.
- **Database Migrations**: Zero files in `backend/migrations/**`.

---

## 3. Decisions

| # | Decision | Source | Rationale |
| :--- | :--- | :--- | :--- |
| **D6** | Extend Call #1 structured intent JSON with `scope: "shopping" \| "out_of_scope" \| "store_support"` (zero extra LLM calls) and enforce the 6-rule "Never Say" list in prompts, output guardrails, and golden evals. | `spec/system-design.md` §3.3 (`D6`) + `INV-04`, `INV-05`, `INV-09` | Stops essay/coding abuse and store customer-support misrouting without adding LLM latency or extra calls. |
| **D10** | Introduce Tier-0 deterministic rule router for greetings/thanks and simple session follow-ups (`0` tokens, `< 5 ms`; escalate to Tier-1 if uncertain) and switch `explain_mode` default from `"auto"` to `"template"`. | `spec/system-design.md` §3.7 (`D10`) + `D26` | Cuts LLM calls on ~30% of turns + eliminates Call #2 cost by default while keeping `"auto"`/`"llm"` configurable. |
| **D11** | Enforce a `3.0 s` per-request deadline budget (`min(stage_cap, deadline - now)`), fix `llm_timeout_seconds=1.2` / `serper_timeout_seconds=1.0`, add `llm_fallback_timeout_seconds=0.8`, disallow LLM retries, and allow `1` in-budget Serper retry. | `spec/system-design.md` §3.8 (`D11`) + `INV-08` | Resolves the `8.0 s` / `2.0 s` conflict with the `3.0 s` P95 SLA while keeping failover and Serper resilience bounded. |
| **D21** | Store per-provider circuit breakers (`gemini`, `groq`, `serper`) in-memory per container (5 consecutive failures or `>= 50%` errors in 30s window; 30s open cooldown; single half-open probe). | `spec/system-design.md` §3.8 (`D21`) + `D26` | Zero Redis round-trip or failure coupling on provider breakers; fast fail-open degradation during provider outages. |
| **D22 / D17** | Plug Feature 5.2's Tier-0 + template summary path into Feature 5.1's `spend_cap_mode` flag (`spend_cap_reason`, `force_rule_fallback`) so spend-cap breaches / Redis spend-cap outages execute with `0` LLM calls. | `spec/system-design.md` §3.2 (`D17`, `D22`) + Cross-feature contract | Keeps 5.1 (spend detection & cache-only catalog) and 5.2 (Tier-0 + template workflow) cleanly decoupled. |
| **D-API-Compat** | Keep public REST `TurnAction` (`search`, `compare`, `clarify`, `off_topic`, `refuse`) and `TurnStatus` unchanged; map `store_support` to `TurnAction.OFF_TOPIC` / `TurnStatus.OFF_TOPIC` with its own dedicated template and internal `IntentScope`. | Agent default + `frontend/src/lib/contracts.ts` | Prevents breaking Phase 3 frontend TypeScript contracts and OpenAPI enum assertions while delivering distinct store-support UX. |
| **D-Resilience-Port** | Propagate `DeadlineBudget` via `contextvars.ContextVar` from `domain/resilience.py` and inject `CircuitBreaker` via optional adapter constructor parameters (wired from `CircuitBreakerRegistry` in `main.py`). | `INV-02` + Agent default | Preserves `LLMClient` and `CatalogProvider` protocol signatures (`domain/ports.py`) and keeps `domain/` / `agent/` 100% vendor-free. |

---

## 4. Relevant Existing Architecture

- **Sensitive Area Warning (`spec/sdd-profile.md`)**:
  - `backend/src/commerce_ai/agent/guardrails.py` is explicitly covered under `spec/sdd-profile.md` **"Sensitive Areas"** (*Security boundaries, prompt-injection guardrails*). All edits to `guardrails.py` and `prompts.py` must preserve existing Unicode/bidi/Luhn/injection protections, avoid introducing ReDoS-prone regexes, avoid false positives on valid Arabic/English product offers, and pass full offline guardrail unit tests and golden evals.
- **Invariants Preserved (`spec/tech.md` §2)**:
  - `INV-01`: Zero secrets in config, circuit breaker logs, or `AppSettings.safe_summary()`.
  - `INV-02`: `domain/resilience.py`, `agent/tier0.py`, `agent/guardrails.py`, `agent/intent.py`, and `agent/graph.py` import zero vendor packages (`httpx`, `redis`, etc.) or `commerce_ai.adapters.*`.
  - `INV-03`: Deterministic ranking math (`domain/ranking.py`) remains untouched.
  - `INV-04`: `<= 2` LLM calls/turn (`<= 1` by default with `explain_mode="template"`, `0` on Tier-0 / spend-cap turns).
  - `INV-05`: Zero hallucinated prices, discounts, coupons, stock, or URLs; Never-Say guardrails strengthen output verification.
  - `INV-07`: Full `pytest` + `pytest tests/evals` pass 100% offline using `FakeLLMClient`, `httpx.MockTransport`, `SeedCatalogProvider`, and injectable monotonic clocks (zero `time.sleep`).
  - `INV-08`: Deadline exhaustion, open circuit breakers, and guardrail rejections degrade cleanly to deterministic rules/templates without HTTP 500 crashes.
  - `INV-09`: Never-Say #5 blocks LLM output requesting or echoing payment cards, CVVs, passwords, or national IDs.

---

## 5. Proposed Approach

```mermaid
flowchart TD
    Req["run_turn(..., spend_cap_mode=False, spend_cap_reason=None)"] --> Budget["Start DeadlineBudget(3.0s) via ContextVar"]
    Budget --> Guard["guard: check_input_guardrails()"]
    Guard -->|"blocked"| Refuse["REFUSED (0 DB, 0 LLM)"]
    Guard -->|"allowed"| Load["load_session"]
    Load --> Tier0{"Tier-0 Router / spend_cap_mode?"}
    Tier0 -->|"Greeting / Thanks"| ClarifyT0["CLARIFY template (0 LLM)"]
    Tier0 -->|"Clear out_of_scope / store_support"| OffTopicT0["OFF_TOPIC / Store Support template (0 LLM)"]
    Tier0 -->|"Pure follow-up + prior_intent"| SearchOrCmp["SEARCH or COMPARE (0 LLM)"]
    Tier0 -->|"Unresolved + LLM allowed"| Tier1["Tier-1 LLM Call #1 (<= 1.2s primary Gemini -> <= 0.8s fallback Groq)<br/>Per-container CircuitBreakers; 0 LLM retries"]
    Tier1 -->|"Breaker open / timeout / JSON err"| RuleFB["Rule Parser Fallback (<= 5ms)"]
    Tier1 -->|"scope = out_of_scope / store_support"| OffTopicT0
    SearchOrCmp -->|"SEARCH"| Cat["fetch_catalog (<= 1.0s, Serper breaker + max 1 in-budget retry)"]
    RuleFB -->|"SEARCH"| Cat
    Tier1 -->|"scope = shopping, SEARCH"| Cat
    Cat --> Rank["rank_offers (INV-03, 0 tokens)"]
    Rank --> Explain{"explain_mode == template or spend_cap_mode or budget exhausted?"}
    SearchOrCmp -->|"COMPARE"| Explain
    Explain -->|"Yes (default)"| Tpl["templates.py (0 tokens)"]
    Explain -->|"No (auto/llm)"| Call2["Call #2 within remaining budget -> validate_llm_output_prose (Never-Say)"]
    Call2 -->|"Violation / Error"| Tpl
    Call2 -->|"Pass"| Save["save_session"]
    Tpl --> Save
```

### Exact Contracts & Boundaries

1. **New & Modified `AppSettings` Fields (`config/settings.py`)**:
   - Modified defaults:
     - `explain_mode: Literal["auto", "llm", "template"] = "template"`
     - `llm_timeout_seconds: float = Field(default=1.2, gt=0.0, allow_inf_nan=False)`
     - `serper_timeout_seconds: float = Field(default=1.0, gt=0.0, allow_inf_nan=False)`
   - New fields (zero overlap with Feature 5.1):
     - `request_deadline_seconds: float = Field(default=3.0, gt=0.0, allow_inf_nan=False)`
     - `llm_fallback_timeout_seconds: float = Field(default=0.8, gt=0.0, allow_inf_nan=False)`
     - `serper_max_retries: int = Field(default=1, ge=0, le=1)`
     - `circuit_breaker_consecutive_failures: int = Field(default=5, ge=1)`
     - `circuit_breaker_error_rate_threshold: float = Field(default=0.5, gt=0.0, le=1.0, allow_inf_nan=False)`
     - `circuit_breaker_window_seconds: float = Field(default=30.0, gt=0.0, allow_inf_nan=False)`
     - `circuit_breaker_open_seconds: float = Field(default=30.0, gt=0.0, allow_inf_nan=False)`
     - `circuit_breaker_min_samples: int = Field(default=5, ge=1)`

2. **`DeadlineBudget` & `CircuitBreaker` (`domain/resilience.py`)**:
   - `DeadlineBudget(total_seconds: float, *, clock: Callable[[], float] = time.monotonic)`:
     - `remaining() -> float`
     - `stage_timeout(stage_cap: float, *, min_viable_seconds: float = 0.05) -> float | None`
     - `bind_deadline_budget(budget: DeadlineBudget | None) -> Token[DeadlineBudget | None]` / `get_current_deadline_budget() -> DeadlineBudget | None` / `reset_deadline_budget(token)`.
   - `CircuitBreaker(name: str, *, consecutive_failures: int = 5, error_rate_threshold: float = 0.5, window_seconds: float = 30.0, open_seconds: float = 30.0, min_samples: int = 5, clock: Callable[[], float] = time.monotonic)`:
     - Thread/coroutine-safe state (`closed` | `open` | `half_open`) guarded by a lightweight lock; sliding window of `(timestamp, success)` pruned at `now - window_seconds`.
     - `allow_request() -> bool`: returns `False` when `open` (cooldown `< open_seconds`) or when `half_open` already has `_probe_in_flight=True`; transitions `open -> half_open` and sets `_probe_in_flight=True` for the single probe when cooldown elapses.
     - `record_success() -> None`: resets consecutive failures, clears open state (`half_open -> closed`), clears `_probe_in_flight`.
     - `record_failure() -> None`: if `half_open`, transitions immediately back to `open` for `open_seconds` and clears `_probe_in_flight`; if `closed`, increments consecutive failures and appends failure to window, opening if `consecutive >= consecutive_failures` OR (`len(window) >= min_samples` and `failure_rate >= error_rate_threshold`).
     - `snapshot() -> Literal["closed", "open", "half_open"]` for telemetry/logs.
   - `CircuitBreakerRegistry`: holds `"gemini"`, `"groq"`, and `"serper"` breakers per container (`main.py`).

3. **Zero-Extra-Call `scope` & "Never Say" Guardrails (`domain/models.py`, `agent/intent.py`, `agent/prompts.py`, `agent/guardrails.py`, `agent/templates.py`)**:
   - `IntentScope(StrEnum)`: `SHOPPING = "shopping"`, `OUT_OF_SCOPE = "out_of_scope"`, `STORE_SUPPORT = "store_support"`.
   - `IntentExtractionResult` gains `scope: IntentScope = IntentScope.SHOPPING` and `tier_used: Literal["tier0", "tier1", "rule_fallback"] = "tier1"`.
   - `TurnTraceRecord` gains optional `scope: IntentScope | None = None` and `tier_used: str | None = None`.
   - `validate_llm_output_prose(...)` enforces all 6 "Never Say" rules (returning specific `never_say_*` or existing `reason_code` values), checking promo/coupon/discount/stock/delivery claims, Noon/Amazon impersonation, medical/legal/financial advice, disparaging brand/seller or political/religious remarks, payment/PII solicitation or echoing (`_contains_sensitive_pii_or_payment`), and prompt/config/internal-scoring leakage.
   - `templates.py` adds `render_store_support_message`, `render_greeting_message`, and `render_thanks_message` in Arabic and English.

4. **Tier-0 Router (`agent/tier0.py`) & Spend-Cap Integration (`agent/graph.py`)**:
   - `try_resolve_tier0(message: str, *, default_country: CountryCode, store_override: StoreFilter | None, max_budget_override: Decimal | None, language_hint: Literal["ar", "en"] | None, prior_intent: SearchIntent | None, prior_offers: Sequence[RankedOffer]) -> IntentExtractionResult | None`:
     - Pure greetings/thanks -> `CLARIFY` with `clarification_question` set from `render_greeting_message` / `render_thanks_message`.
     - Unambiguous `out_of_scope` / `store_support` (no shopping/refinement constraints) -> `OFF_TOPIC` with matching `scope`.
     - Simple follow-up (`prior_intent is not None` and zero unresolved product words):
       - `COMPARE` phrases (*"قارن الأول والتاني"*, *"compare them"*) -> `TurnAction.COMPARE`.
       - Country switch (*"بدّل للسعودية"*) -> updates `country` (clears stale `max_budget` if country changed and no new budget was stated, preventing cross-currency EGP/SAR/AED errors).
       - Store switch (*"نون بس"*, *"noon only"*) -> updates `store`.
       - Budget / cheaper (*"أرخص"*, *"أرخص تحت ٢٠٠٠"*) -> uses explicit budget if given, else tightens deterministically using `0.80 * anchor` (`anchor = min(prior_intent.max_budget, max_saved_price)` if available); if no anchor exists, escalates to Tier-1 (never guesses).
   - `ShoppingAssistantWorkflow.run_turn(..., spend_cap_mode: bool = False, spend_cap_reason: str | None = None)` (defined by Feature 5.1) passes `force_rule_fallback=spend_cap_mode` and `forced_degraded_reason=spend_cap_reason` into `extract_turn_intent(...)`, which runs Tier-0 first and falls back to `_parse_with_rules` (`0` LLM calls), while `_node_explain` keeps template summary forced (`0` Call #2 tokens) and preserves Feature 5.1's `spend_cap_exceeded` / `spend_ledger_unavailable` `degraded_reason`.

5. **Adapter Timeout, Breaker & Retry Wiring (`adapters/llm/*`, `adapters/catalog/*`, `main.py`)**:
   - `GeminiLLMClient` & `OpenAICompatibleLLMClient`: accept optional `circuit_breaker: CircuitBreaker | None = None`; check `allow_request()`, resolve `min(self._timeout_seconds, budget.stage_timeout(...))`, execute **0 retries**, record success/failure on breaker.
   - `ModelRouterLLMClient`: reads `budget` and `fallback_timeout_seconds` (default `0.8 s`); calls primary (`<= llm_timeout_seconds`, `1.2 s`), on `LLMProviderError` fails over once to fallback with `min(fallback_timeout_seconds, budget.remaining())`; skips fallback cleanly if remaining budget `< min_viable_seconds` (`0.05 s`).
   - `SerperShoppingProvider`: accepts optional `circuit_breaker: CircuitBreaker | None = None` and `max_retries: int = 1`; checks `allow_request()`, executes within `min(self._timeout_seconds, budget.remaining())`; on retriable error, performs **at most 1 retry** ONLY if `max_retries >= 1`, not in `HALF_OPEN` probe state, and `budget.stage_timeout(self._timeout_seconds, min_viable_seconds=0.15)` is available; records final outcome on breaker.

---

## 6. Expected Files / Areas Affected

| Path | Change | Purpose |
| :--- | :--- | :--- |
| `backend/src/commerce_ai/config/settings.py` | Modify | Update `explain_mode="template"`, `llm_timeout_seconds=1.2`, `serper_timeout_seconds=1.0`; add deadline, fallback timeout, Serper retry, and circuit breaker settings + `safe_summary()` |
| `backend/.env.example` | Modify | Document new Feature 5.2 env vars and updated defaults (no secrets) |
| `backend/src/commerce_ai/domain/models.py` | Modify | Add `IntentScope` enum and optional `scope` / `tier_used` on `TurnTraceRecord` |
| `backend/src/commerce_ai/domain/__init__.py` | Modify | Export `IntentScope` and `DeadlineBudget` / `CircuitBreaker` / `CircuitBreakerRegistry` |
| `backend/src/commerce_ai/domain/resilience.py` | Create | Pure-Python `DeadlineBudget` (`ContextVar` propagation) and `CircuitBreaker` / `CircuitBreakerRegistry` |
| `backend/src/commerce_ai/agent/guardrails.py` | Modify | Enforce documented 6-rule "Never Say" list in `validate_llm_output_prose(...)` *(Sensitive Area)* |
| `backend/src/commerce_ai/agent/prompts.py` | Modify | Embed concise 6-rule "Never Say" instructions in Call #2 Arabic/English system prompts |
| `backend/src/commerce_ai/agent/templates.py` | Modify | Add bilingual `render_store_support_message`, `render_greeting_message`, `render_thanks_message` |
| `backend/src/commerce_ai/agent/tier0.py` | Create | Deterministic `0`-token Tier-0 router for greetings/thanks, obvious scope, and simple session follow-ups |
| `backend/src/commerce_ai/agent/intent.py` | Modify | Add `scope` to `_SYSTEM_PROMPT` / `_LLMIntentPayload` / `IntentExtractionResult`; add `store_support` patterns; integrate Tier-0 before LLM and ahead of `_parse_with_rules` when `force_rule_fallback=True` |
| `backend/src/commerce_ai/agent/graph.py` | Modify | Propagate `DeadlineBudget(3.0s)`, plug Tier-0 into Feature 5.1's `spend_cap_mode` / `spend_cap_reason`, route `scope` templates, pass `prior_offers` to intent parsing, enforce budget in `_node_explain` |
| `backend/src/commerce_ai/adapters/llm/_resilience.py` | Create | Shared `DeadlineBudget` + `CircuitBreaker` execution guard helper used by `gemini.py` and `openai_compat.py` |
| `backend/src/commerce_ai/adapters/llm/gemini.py` | Modify | Enforce `DeadlineBudget` timeout + `CircuitBreaker` check/recording (`0` retries) |
| `backend/src/commerce_ai/adapters/llm/openai_compat.py` | Modify | Enforce `DeadlineBudget` timeout + `CircuitBreaker` check/recording (`0` retries) |
| `backend/src/commerce_ai/adapters/llm/router.py` | Modify | Enforce `llm_fallback_timeout_seconds` & remaining `DeadlineBudget` on fallback call |
| `backend/src/commerce_ai/adapters/llm/factory.py` | Modify | Wire container `CircuitBreakerRegistry` (`gemini`, `groq`) & `llm_fallback_timeout_seconds` |
| `backend/src/commerce_ai/adapters/catalog/serper_provider.py` | Modify | Enforce `DeadlineBudget`, `CircuitBreaker`, and single in-budget retry (`serper_max_retries=1`) |
| `backend/src/commerce_ai/adapters/catalog/cached_provider.py` | Modify | Bound shared single-flight wait to caller's remaining `DeadlineBudget` without aborting sibling fetch |
| `backend/src/commerce_ai/adapters/catalog/factory.py` | Modify | Wire container `serper` `CircuitBreaker` & `serper_max_retries` |
| `backend/src/commerce_ai/main.py` | Modify | Create per-container `CircuitBreakerRegistry` (`app.state.circuit_breakers`) in `create_app` / `_lifespan` |
| `backend/tests/evals/eval_runner.py` | Modify | Support optional `expected_scope`, `expected_tier0`, and `expected_degraded_reason` assertions |
| `backend/tests/evals/golden_dataset.json` | Modify | Add `out_of_scope` (`"اكتبلي مقال عن الفضاء"`), `store_support`, Tier-0 follow-up/greeting, and Never-Say eval cases; align `eval-22` with Tier-0 |
| `backend/tests/unit/test_resilience.py` | Create | Unit tests for `DeadlineBudget` (`min(stage_cap, deadline - now)`), `CircuitBreaker` (5 consecutive, >=50% in 30s, 30s cooldown, single half-open probe) |
| `backend/tests/unit/test_tier0_and_scope.py` | Create | Unit tests for Tier-0 greetings/thanks, follow-ups, escalation ("never guess"), `scope` classification, and `store_support` templates |
| `backend/tests/unit/test_guardrails_and_intent.py` | Modify | Update/extend intent extraction tests for `scope` field, `store_support` rules, Tier-0 resolution vs escalation, and `force_rule_fallback` |
| `backend/tests/unit/test_output_guardrails.py` | Modify | Add unit tests for all 6 "Never Say" guardrail categories and fallback |
| `backend/tests/unit/test_config_and_models.py` | Modify | Verify new `AppSettings` defaults (`explain_mode="template"`, `1.2s`/`1.0s`/`3.0s`), validation bounds, and `IntentScope` |
| `backend/tests/unit/test_llm_clients.py` | Modify | Verify `0` LLM retries, circuit breaker fail-fast & half-open probe, and deadline-capped failover timeout |
| `backend/tests/unit/test_catalog_serper.py` | Modify | Update default timeout assertion (`1.0s`) and verify single in-budget Serper retry, budget skip, and breaker skip |
| `backend/tests/unit/test_agent_graph.py` | Modify | Add `spend_cap_mode`, `store_support`, Tier-0, and deadline exhaustion tests; align existing tests assuming old `auto` default |
| `backend/tests/integration/test_langgraph_session.py` | Modify | Align scripted `FakeLLMClient` turns with Tier-0 routing & verify Tier-0 multi-turn SQLite session preservation |
| `backend/tests/integration/test_fastapi_endpoints.py` | Modify | Align assertions that assumed default `explain_mode="auto"` (`llm_calls == 2` / `used_template_summary is False`) by passing explicit `explain_mode="auto"` or updating defaults |
| `backend/tests/integration/test_observability_pipeline.py` | Modify | Align assertions / settings where default `explain_mode="template"` or Tier-0 affects scripted LLM call counts |
| `backend/tests/integration/test_phase2_e2e.py` | Modify | Align end-to-end assertions that assumed default `explain_mode="auto"` (`llm_calls == 2` / `used_template_summary is False`) |
| `backend/tests/integration/test_reliability_pipeline.py` | Create | End-to-end offline workflow + FastAPI tests for 3.0s deadline budget, per-container breaker isolation across requests, and `spend_cap_mode` |

---

## 7. Execution Groups

- **Group 1 — Configuration, `IntentScope` & Pure Resilience Primitives**: Update `config/settings.py`, `backend/.env.example`, `domain/models.py` (`IntentScope`, `TurnTraceRecord`), `domain/__init__.py`, and implement `domain/resilience.py` (`DeadlineBudget`, `CircuitBreaker`, `CircuitBreakerRegistry`) + `tests/unit/test_resilience.py` & `tests/unit/test_config_and_models.py`.
- **Group 2 — Documented "Never Say" Guardrails, Prompts & Bilingual Templates**: Update `agent/prompts.py`, `agent/guardrails.py` (Sensitive Area), and `agent/templates.py` (`store_support`, `greeting`, `thanks`), and expand `tests/unit/test_output_guardrails.py`.
- **Group 3 — Zero-Extra-Call `scope` & Tier-0 Deterministic Rule Router**: Implement `agent/tier0.py`, update `agent/intent.py` (`scope` in Call #1 JSON, `store_support` rules, Tier-0 invocation, `force_rule_fallback` / `spend_cap_mode` path), and verify with `tests/unit/test_tier0_and_scope.py` + `tests/unit/test_guardrails_and_intent.py`.
- **Group 4 — Deadline Budget, Circuit Breakers & Retry Policy in Adapters & Workflow**: Wire `DeadlineBudget` and `CircuitBreaker` into `adapters/llm/*`, `adapters/catalog/*`, `agent/graph.py` (plugging Tier-0 into Feature 5.1's `spend_cap_mode` / `spend_cap_reason` and `scope` routing), and `main.py`, and verify with `tests/unit/test_llm_clients.py`, `tests/unit/test_catalog_serper.py`, `tests/unit/test_agent_graph.py`, and `tests/integration/test_reliability_pipeline.py`.
- **Group 5 — Golden Evals, Regression Alignment & Full Offline Gate**: Update `golden_dataset.json`, `eval_runner.py`, `test_langgraph_session.py`, `test_fastapi_endpoints.py`, `test_observability_pipeline.py`, and `test_phase2_e2e.py`, and run full verification (`pytest -v`, `pytest tests/evals -v`, `ruff check .`, `ruff format --check .`, `mypy src`).

---

## 8. Risks & Trade-offs

| Risk / Trade-off | Impact | Mitigation |
| :--- | :--- | :--- |
| Changing `explain_mode` default (`"auto" -> "template"`), `llm_timeout_seconds` (`8.0 -> 1.2`), `serper_timeout_seconds` (`2.0 -> 1.0`), and enabling Tier-0 affects existing tests that assumed Call #1/#2 LLM hits | Existing unit/integration tests (`test_agent_graph.py`, `test_langgraph_session.py`, `test_catalog_serper.py`, `eval-22`) fail if unadjusted | Audit and explicitly pass `explain_mode="auto"` or update scripted `FakeLLMClient` queues in those existing tests within Groups 4–5 so both old opt-in `"auto"` behavior and new `"template"`/Tier-0 defaults are tested cleanly. |
| Over-aggressive "Never Say" regexes could reject valid product titles or legitimate Arabic recommendation phrases (e.g., `"خصم"` in a product title or `"سعر"` in a template) | False-positive template fallbacks on Call #2 | Target Never-Say checks specifically at solicitation/promises/impersonation/advice patterns rather than isolated neutral words, and test valid Arabic/English product replies as negative cases in `test_output_guardrails.py`. |
| Bare `"أرخص"` / `"cheaper"` Tier-0 follow-up without an explicit number when `prior_intent` has no `max_budget` and no saved offers | Guessing a random price cap could yield 0 offers | Only resolve bare `"أرخص"` in Tier-0 when a deterministic price anchor (`prior_intent.max_budget` or `prior_offers`) exists; otherwise escalate to Tier-1 / `CLARIFY`. |
| Single-flight `CachedCatalogProvider` caller timing out on `DeadlineBudget` could cancel the shared upstream Serper task | Legitimate peer callers receive `CancelledError` | Keep `asyncio.shield(task)` around the shared task and apply `asyncio.wait_for(..., timeout=remaining)` strictly on the waiter so the shared task finishes safely without aborting peers. |

---

## 9. Open Questions

None — all Phase 5 architectural decisions (`D16`–`D27`) and system-design choices (`D6`, `D10`, `D11`) are resolved in [spec/system-design.md](../../system-design.md).

---

## Assumptions to Confirm at STOP 1

1. **Cross-feature `spend_cap_mode` parameter contract (Feature 5.1 -> 5.2)**: `ShoppingAssistantWorkflow.run_turn(..., spend_cap_mode: bool = False, spend_cap_reason: str | None = None)` and `extract_turn_intent(..., force_rule_fallback: bool = False, forced_degraded_reason: str | None = None)` are defined by Feature 5.1 when the daily spend cap is exceeded or Redis is down (`D17`, `D22`). When `spend_cap_mode=True`, Feature 5.2 executes Tier-0 first and falls back to `_parse_with_rules` (`0` LLM calls) + template summaries while preserving Feature 5.1's `spend_cap_exceeded` / `spend_ledger_unavailable` `degraded_reason` and cache-only catalog enforcement.
2. **Public `TurnAction` / `TurnStatus` preservation for `store_support`**: `store_support` maps externally to `TurnAction.OFF_TOPIC` / `TurnStatus.OFF_TOPIC` (with a dedicated store-support template and internal `IntentScope.STORE_SUPPORT` logged in traces) so Phase 3 `frontend/src/lib/contracts.ts` and existing OpenAPI enum tests remain 100% backwards-compatible.
3. **Circuit breaker window minimum sample threshold**: The 30-second sliding-window `>= 50%` error-rate trigger requires a minimum sample count (`circuit_breaker_min_samples = 5`, configurable in `AppSettings`) so a single isolated error (`1/1 = 100%`) does not prematurely trip the breaker before either `5` consecutive failures or `5` windowed calls occur.
4. **Deterministic bare `"أرخص"` / `"cheaper"` rule**: When `"أرخص"` / `"cheaper"` appears without an explicit number alongside `prior_intent`, Tier-0 computes `max_budget = round(0.80 * anchor, 2)` where `anchor` is `min(prior_intent.max_budget, max(saved_offer_prices))` (whichever exist); if neither exists, Tier-0 escalates to Tier-1. When switching countries (`"بدّل للسعودية"`), Tier-0 clears `prior_intent.max_budget` unless a new budget is explicitly stated in the message to avoid cross-currency (`EGP`/`SAR`/`AED`) mismatch.
5. **Serper `HALF_OPEN` single-probe retry suppression**: When the `serper` circuit breaker is in `HALF_OPEN` state, `SerperShoppingProvider` executes strictly `1` probe request with `0` retries so a failing probe immediately re-opens the breaker for `30 s` rather than doubling probe traffic.
