# Stage 1B — Mini Security & Spend Guard Audit Evidence (2026-12-20)

- **Branch / HEAD audited**: `launch-fix/v0.1.0-rc3` @ `53b10d7` (`v0.1.0-rc3` code baseline `80a738e`, zero code changes since `v0.1.0-rc2`)
- **Mode**: 100% offline static inspection + deterministic Python repros (zero live network/API calls; zero real secrets accessed; synthetic dummy strings only)
- **Live Test Wallet spent**: `$0.00` (`$0.00/$2.00`)
- **Stage 1B Verdict**: **FAIL (0/4 PASS, 4/4 FAIL)** — **STOP before Stage 1C live calls** until at least the Stage 1B guard fixes land (all 12 findings fall on the `CONV §6` **Zero-Deferral Floor**).

---

## 1. Stage 1B Gate Summary

| Check | Guard Requirement (`review-checklists.md §0`) | Verdict | Verified Findings | Floor Domain & Invariants | Exec Split (`sdd-profile.md` Sensitive Areas) |
|:---|:---|:---:|:---|:---|:---|
| **1B-1** | Post-traceback secret redaction (startup/config errors & exception loggers) | ❌ **FAIL** | `F-04`, `F-05` | Secrets & Logging · `INV-01` | `F-04` `[A]`, `F-05` `[A]` |
| **1B-2** | Session/user ID obfuscation before external telemetry, error logs & deletion/purge | ❌ **FAIL** | `F-11` | Secrets & Logging / Privacy · `INV-01`, `INV-09` | `F-11` `[A!]` *(touches `frontend/src/lib/proxy.ts` + new delete API)* |
| **1B-3** | Pricing accuracy (incl. thinking/reasoning tokens & retries) & spend-ledger fail-loud/alerting | ❌ **FAIL** | `F-06`, `F-08`, `F-09`, `F-35`, `F-57`, `F-93`, `F-96` | Cost & Spend / AI Grounding · `INV-01`, `INV-04`, `INV-05`, `INV-08` | `[A]`: `F-35`, `F-93`, `F-57` (code), `F-96` (code) · `[A!]`: `F-06`, `F-08`, `F-09`*, `F-57`* (CFN) · `[H]`: `F-96` (Groq RPM tier) |
| **1B-4** | Negative-control eval discrimination & production-parity live eval gate | ❌ **FAIL** | `F-38`, `F-39` | AI Grounding / Cost & Spend · `INV-04`, `INV-05`, `INV-07` | `[A]`: `F-38`, `F-39` (harness) · `[A!]`: `F-39`* (`.github/workflows/live-evals.yml`) |

> **Sensitive-Area Classification Audit (`spec/sdd-profile.md:54-57`):** Compared against the imported `v0.1.0-rc2` table, three findings require **`[A!]`** escalation wherever they modify declared Sensitive Areas:
> - **`F-09`** (`[A]` -> **`[A!]`**): modifies `backend/src/commerce_ai/adapters/quota/**` and `infra/aws/observability/cloudformation-observability.yaml`.
> - **`F-57`** (`[A]` -> **`[A]` (code) + `[A!]` (CFN)**): CFN parameterization touches `infra/aws/app-runner/cloudformation-apprunner.yaml` and `infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml`.
> - **`F-39`** (`[A]` -> **`[A]` (harness) + `[A!]` (workflow)**): workflow guard edits `.github/workflows/live-evals.yml`.

---

## 2. Detailed Re-Verification on HEAD `53b10d7`

### Check 1B-1 — Post-Traceback Secret Redaction (`F-04`, `F-05`) — ❌ FAIL

#### `F-04` (`Major`, `[A]`, `INV-01`) — Unredacted Pydantic `ValidationError` on Startup & `warm_cache` CLI
- **Exact `file:line`**:
  - `backend/src/commerce_ai/config/settings.py:196-200` (`AppSettings.model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")` — omits `hide_input_in_errors=True`)
  - `backend/src/commerce_ai/config/settings.py:345-363,439-448` (`_clean_and_validate_langfuse_host`, `_validate_production_secrets`)
  - `backend/src/commerce_ai/main.py:335,491` (`AppSettings()` runs at module import & app creation before `configure_logging` initializes)
  - `backend/src/commerce_ai/ops/warm_cache.py:279-282` (`except (_ArgumentParseError, ValidationError, ValueError) as exc: err.write(f"ERROR: {exc}\n")`)
- **Proven root cause**:
  1. `AppSettings.model_config` omits `hide_input_in_errors=True`, so Pydantic v2 formats `input_value=...` directly inside `ValidationError` messages.
  2. When `_validate_production_secrets` fails on a short `session_signing_secret`, Pydantic prints the truncated tail of the raw secret dict (`...HORT_SIGNING_SECRET_99'`); when `_clean_and_validate_langfuse_host` rejects a URL with embedded credentials, Pydantic prints the entire password verbatim (`input_value='https://user:SYNTH_LF_PASS_88@lf.example.invalid'`).
  3. `warm_cache.py:281` prints raw `str(exc)` directly to `stderr` without scrubbing, and `main.py:491` constructs `app = create_app()` at import time before logging/exception handlers exist.
- **Offline repro output (HEAD `53b10d7`, synthetic values)**:
  ```text
  hide_input_in_errors: None
  F04_lf_pw_in_err: True
  F04_err_snippet: 1 validation error for AppSettings | langfuse_host | Value error, langfuse_host must not contain embedded credentials [type=value_error, input_value='https://user:SYNTH_LF_PASS_88@lf.example.invalid', input_type=str]
  F04_warm_cache_rc: 2 pw_leaked_to_stderr: True
  model_val_err: 1 validation error for AppSettings
    Value error, session_signing_secret must be at least 32 bytes in production [type=value_error, input_value={'app_env': 'production',...HORT_SIGNING_SECRET_99'}, input_type=dict]
  ```
- **Classification**: **`[A]`** — touches `config/settings.py`, `main.py`, `ops/warm_cache.py` (outside `sdd-profile.md` Sensitive Areas); Zero-Deferral Floor (`INV-01`).

#### `F-05` (`Major`, `[A]`, `INV-01`) — `scrub_processor` Runs Before Exception/Traceback Formatting
- **Exact `file:line`**:
  - `backend/src/commerce_ai/adapters/observability/logging.py:72-97,131-164,184-187` (`scrub_log_value`, `shared_pre_chain`, `structlog.configure`, `ProcessorFormatter`, `uvicorn.*` logger propagation)
  - `backend/src/commerce_ai/api/errors.py:211-212` (`if response_started: raise` re-raises into `uvicorn.error` traceback logging)
  - `backend/src/commerce_ai/agent/graph.py:518,784,1065` (`_scrub_log_text(...)` called without `settings=self._settings`)
- **Proven root cause**:
  1. In `configure_logging()`, `scrub_processor` sits at the end of `shared_pre_chain` (`logging.py:137`), **before** `PositionalArgumentsFormatter()` (`:149`), `StackInfoRenderer()` (`:150`), and `format_exc_info` (`:151`). For `structlog` logs with `exc_info=True`, `scrub_processor` sees `exc_info=True` (a `bool`) and skips it; `format_exc_info` then renders the raw traceback containing secrets into `event_dict["exception"]` *after* scrubbing has finished.
  2. For stdlib / `uvicorn.error` logs (`logger.exception(...)`), `foreign_pre_chain=shared_pre_chain` never runs `format_exc_info` at all, and `scrub_log_value` (`:72-97`) only traverses `str`/`dict`/`list`/`tuple` — leaving the `BaseException` instance inside the 3-tuple `exc_info` untouched until `JSONRenderer` serializes its raw `repr()` verbatim.
  3. Three `logger.warning(...)` sites in `graph.py:518,784,1065` call `_scrub_log_text(...)` without `settings=self._settings`, missing configured non-prefix secrets prior to formatting.
- **Offline repro output (HEAD `53b10d7`, synthetic values)**:
  ```text
  RAW[0] (structlog exc_info=True):
  {"event": "structlog_exc_boom", "level": "error", "logger": "probe.structlog", "timestamp": "2026-12-21T00:02:30.092114Z", "exception": "Traceback (most recent call last):\n  File \"<stdin>\", line 47, in <module>\nRuntimeError: upstream fail key=AIzaSySYNTHETIC_DUMMY_KEY_00002 url=redis://default:SYNTH_REDIS_PASS_77@redis.internal:6379/0"}

  RAW[1] (uvicorn.error logger.exception):
  {"event": "uvicorn_exc_boom", "exc_info": ["<class 'RuntimeError'>", "RuntimeError('upstream fail key=AIzaSySYNTHETIC_DUMMY_KEY_00002 url=redis://default:SYNTH_REDIS_PASS_77@redis.internal:6379/0')", "<traceback object at ...>"], "level": "error", "logger": "uvicorn.error", "timestamp": "2026-12-21T00:02:30.092114Z"}
  ```
- **Classification**: **`[A]`** — touches `adapters/observability/logging.py` and `agent/graph.py` (outside Sensitive Areas); Zero-Deferral Floor (`INV-01`).

---

### Check 1B-2 — Session/User ID Obfuscation & Deletion (`F-11`) — ❌ FAIL

#### `F-11` (`Major`, `[A!]`, `INV-01`, `INV-09`) — Raw `session_id` & Incidental PII Exported to Langfuse / Logged in `SessionDataError` + Missing Server-Side Deletion & Purge
- **Exact `file:line`**:
  - `backend/src/commerce_ai/agent/graph.py:1033-1063` (`_node_save_session` persists raw `sanitized_message` turns under raw `session_id`)
  - `backend/src/commerce_ai/agent/graph.py:1188-1194` (`TurnTraceRecord` receives raw `session_id=effective_session_id` and raw `user_input=message` for all non-refused turns — ignoring `hash_session_id()` already used in `routes.py:349` and `feedback.py:21`, and not scrubbing emails/phones)
  - `backend/src/commerce_ai/adapters/observability/langfuse.py:100-117` (`_build_chat_batch` exports `"sessionId": trace.session_id` raw DB PK and `"input": {"message": safe_input}` with zero email/phone PII scrubbing)
  - `backend/src/commerce_ai/adapters/session/sqlalchemy_repo.py:251-253` (`raise SessionDataError(f"Corrupt session payload for {session_id!r} ({self._redacted_url})")` logs raw 32-hex DB PK via `graph.py:518`)
  - `backend/src/commerce_ai/adapters/session/sqlalchemy_repo.py:280-283,310-313,319-328` (expired-row `DELETE` executes only lazily inside `save_session()` when write traffic occurs; `delete_session()` exists on repo but is exposed by **zero** FastAPI routes in `backend/src/commerce_ai/api/routes.py:372-820`)
  - `frontend/src/lib/proxy.ts:237-304` (`handleLocalSessionReset` for `POST /api/v1/session-reset` clears only the browser `commerce_ai_sessions` cookie without deleting the server-side session row in PostgreSQL/SQLite)
- **Proven root cause**:
  1. `spec/system-design.md:169` mandates tracing a **signed session hash** (`hash_session_id`), which `routes.py:349` emits to `structlog`, but `graph.py:1194` and `langfuse.py:112` pass the raw DB primary key (`session_id`) externally to Langfuse.
  2. Non-refused turns pass raw `message` (even pre-sanitization) to Langfuse without redacting incidental contact PII (emails, regional phone numbers).
  3. Corrupt session payload handling leaks the raw `session_id` into `SessionDataError`, and user-triggered session reset clears only the client cookie while leaving server-side session history in DB until lazy write-time expiry cleanup fires (EG/SA/AE PDPL data-erasure & retention gap).
- **Offline repro output (HEAD `53b10d7`, synthetic values)**:
  ```text
  F11_langfuse_sessionId_equals_raw: True
  F11_langfuse_sessionId_equals_hash: False
  F11_langfuse_email_leaked: True
  F11_langfuse_phone_leaked: True
  F11_SessionDataError_leaks_raw_sid: True msg: Corrupt session payload for '0123456789abcdef0123456789abcdef' (sqlite+aiosqlite:///:memory:)
  F11_has_backend_session_delete_route: False (verified routes.py:372-820 exposes only /chat, /chat/stream, /search, /feedback, /markets, /health)
  ```
- **Classification**: **`[A!]`** — touches `frontend/src/lib/proxy.ts` (declared Sensitive Area: BFF proxy cookie boundary in `sdd-profile.md:57`) and introduces a new authenticated `DELETE /api/v1/session` route; Zero-Deferral Floor (`INV-01`, `INV-09`).

---

### Check 1B-3 — Pricing Accuracy (Thinking Tokens & Retries) & Spend-Ledger Fail-Loud/Alerting (`F-06`, `F-08`, `F-09`, `F-35`, `F-57`, `F-93`, `F-96`) — ❌ FAIL

#### `F-06` (`Major`, `[A!]`, `INV-01`, `INV-04`, `INV-08`) — Unsafe `staging`/`production` Defaults Bypass Fail-Closed Spend Ledger & Multi-Replica Signing
- **Exact `file:line`**:
  - `backend/src/commerce_ai/config/settings.py:202,206,236,239-241,439-448` (`_validate_production_secrets` checks only `app_env == "production"`, never `"staging"`, and never rejects `sqlite`, `redis_url=None`, or `http://localhost:3000` CORS in `production`)
  - `backend/src/commerce_ai/api/session_tokens.py:46-56` (`from_settings` enforces `session_signing_secret >= 32B` only for `production`, silently minting ephemeral per-process keys in `staging`)
  - `backend/src/commerce_ai/adapters/quota/factory.py:134-135` (`if not settings.redis_url: return InMemorySpendLedger(clock=clock)` — even in `app_env == "production"`, falling back to an unshared per-process counter instead of `FailClosedSpendLedger`)
- **Offline repro output (HEAD `53b10d7`)**:
  ```text
  F06_staging_allows_no_secret: True ephemeral_signer: True
  F06_prod_defaults_accepted: {'db': 'sqlite+aiosqlite:///./commerce_ai.db', 'redis': None, 'cors': ['http://localhost:3000'], 'ledger_cls': 'InMemorySpendLedger'}
  ```
- **Classification**: **`[A!]`** — touches `api/session_tokens.py` and `adapters/quota/factory.py` (both declared Sensitive Areas in `sdd-profile.md:57`); Zero-Deferral Floor (`INV-01`, `INV-04`).

#### `F-08` (`Major`, `[A!]`, `INV-04`) & `F-35` (`Major`, `[A]`, `INV-04`, `INV-05`, `INV-08`) — Gemini 2.5 Flash Pricing Undercount, Missing `thinkingConfig`, Unbilled `thoughtsTokenCount`, Thought-Part JSON Breakage & Unbilled Serper Retries
- **Exact `file:line`**:
  - `backend/src/commerce_ai/domain/pricing.py:28-38,129-186` (`gemini/gemini-2.5-flash` priced at preview `$0.15/$0.60` / cached `$0.0375` instead of GA `$0.30/$2.50` / cached `$0.075` documented in `spec/system-design.md:37`; `calculate_turn_cost` charges `<= 1` Serper call regardless of retries and `$0` when retries fail)
  - `backend/src/commerce_ai/adapters/llm/gemini.py:123-129` (`generationConfig` omits `"thinkingConfig": {"thinkingBudget": 0}`)
  - `backend/src/commerce_ai/adapters/llm/gemini.py:202-207` (`text_segments` concatenates every `part["text"]` without excluding `part.get("thought") is True`, breaking `json.loads` on Call #1 JSON)
  - `backend/src/commerce_ai/adapters/llm/gemini.py:215-239` (reads only `candidatesTokenCount`, completely ignoring `thoughtsTokenCount` which Google bills at output-token rate `$2.50/1M`)
  - `backend/src/commerce_ai/adapters/catalog/serper_provider.py:454-498` (`search_offers` executes up to `2` HTTP POSTs when `max_retries=1` but `CatalogSearchResult` carries no `billable_attempts` field and `CatalogProviderError` carries zero attempt count, so retried successes bill `1×` and failed attempts bill `$0`)
- **Offline repro output (HEAD `53b10d7`, mocked HTTP transport)**:
  ```text
  F08_gemini_25_flash_rate: ModelRate(input_usd_per_1m=Decimal('0.15'), output_usd_per_1m=Decimal('0.60'), cached_input_usd_per_1m=Decimal('0.0375'))
  F35_has_thinkingConfig: False gen_cfg: {'maxOutputTokens': 350, 'temperature': 0.0, 'responseMimeType': 'application/json'}
  F35_thought_part_breaks_json_loads: True content_prefix: Let me think step by step about Egyptian Arabic earbuds...{"action":"search
  F08_reported_output_tokens: 100 actual_billed_output_tokens_with_thoughts: 700
  F08_reported_llm_cost=$0.000180 vs true_GA_with_thoughts=$0.001990 ratio=11.06x
  F08_F57_serper_attempts_executed: 2 payload_num: 40
  F08_CatalogSearchResult_fields: ['cache_hit', 'offers', 'source_mode']
  F08_billed_catalog_cost_after_2_attempts: 0.0005
  ```
- **Classification**: `F-08` **`[A!]`** (alters spend-ledger accounting & cost-cap enforcement semantics under `INV-04`); `F-35` **`[A]`** (isolated to `adapters/llm/gemini.py`); both Zero-Deferral Floor.

#### `F-93` (`Major`, `[A]`, `INV-04`, `INV-08`) & `F-96` (`Major`, `[A]/[H]`, `INV-04`) — Groq Reasoning Token Starvation, Unlogged `_resilience` Timeout & Missing `groq/openai/gpt-oss-20b` Pricing Rate
- **Exact `file:line`**:
  - `backend/src/commerce_ai/adapters/llm/openai_compat.py:166-176,245-268` (request payload omits `reasoning_effort` / reasoning caps for reasoning-capable models like `openai/gpt-oss-20b`, allowing `message.reasoning` to consume `~73%` of `max_tokens=350` and fail JSON generation with `400 json_validate_failed`; response parser ignores `usage.completion_tokens_details.reasoning_tokens`)
  - `backend/src/commerce_ai/adapters/llm/_resilience.py:39-48` (`except TimeoutError` raises `LLMProviderError` directly without emitting any warning log)
  - `backend/src/commerce_ai/domain/pricing.py:22-59` (`DEFAULT_MODEL_RATES` omits `groq/openai/gpt-oss-20b`, triggering `FALLBACK_MODEL_RATE` `$0.60/$2.50` / 1M with `pricing_fallback=True`, overpricing Groq's published `$0.075/$0.30` tier while masking true unit cost)
  - `backend/src/commerce_ai/config/settings.py:223,225` (default fallback in code is `groq/llama-3.3-70b-versatile` with `llm_fallback_timeout_seconds=0.8`; `v0.1.0-rc2` live run observed `groq/openai/gpt-oss-20b` hitting `10 RPM` `429` limits on `on_demand` tier — `[H]` provider tier issue)
- **Offline repro output (HEAD `53b10d7`, mocked HTTP transport)**:
  ```text
  F96_gpt_oss_20b_rate: ModelRate(input_usd_per_1m=Decimal('0.60'), output_usd_per_1m=Decimal('2.50'), cached_input_usd_per_1m=None) pricing_fallback: True
  F93_groq_payload_keys: ['max_tokens', 'messages', 'model', 'response_format', 'temperature'] has_reasoning_effort: False
  ```
- **Classification**: `F-93` **`[A]`** (`adapters/llm/openai_compat.py`, `adapters/llm/_resilience.py`); `F-96` **`[A]`** (pricing table entry in `domain/pricing.py`) + **`[H]`** (upgrade Groq tier / confirm paid RPM before external closed-beta invites).

#### `F-57` (`Major`, `[A]` code + `[A!]` CFN, `INV-04`) — Serper Starter Cost Undercount (`$0.0005` vs `$0.0010`), `num=40` Credit-Multiplier Risk & Missing AWS CFN Parameter
- **Exact `file:line`**:
  - `backend/src/commerce_ai/domain/pricing.py:10` & `backend/src/commerce_ai/config/settings.py:260-264` (`SERPER_COST_PER_CALL_USD` defaults to `Decimal("0.0005")`, `2×` below Serper Starter `$0.0010/credit`)
  - `backend/src/commerce_ai/adapters/catalog/serper_provider.py:445-450` (hardcodes `"num": 40`; if Serper bills 2 credits for `num > 10` on `/shopping`, Starter turns jump to `$0.0020` catalog alone -> `$0.00274/turn > $0.002` SLO)
  - `infra/aws/app-runner/cloudformation-apprunner.yaml:316-340` & `infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml:524-548` (omit `SERPER_COST_PER_CALL_USD` parameter/env var entirely)
- **Offline unit-cost repro under GA Gemini (`$0.30/$2.50`)**:
  ```text
  template_typical(800/200)      @ serper=$0.0005: llm=$0.000740 total=$0.001240 exceeds_0.002=False
  template_typical(800/200)      @ serper=$0.0010: llm=$0.000740 total=$0.001740 exceeds_0.002=False
  template_typical(800/200)      @ serper=$0.0020: llm=$0.000740 total=$0.002740 exceeds_0.002=True
  template_bounded_max(1500/350) @ serper=$0.0010: llm=$0.001325 total=$0.002325 exceeds_0.002=True
  explain_auto_llm(800/200+900/250) @ serper=$0.0005: llm=$0.001635 total=$0.002135 exceeds_0.002=True
  explain_auto_llm(800/200+900/250) @ serper=$0.0010: llm=$0.001635 total=$0.002635 exceeds_0.002=True
  ```
- **Classification**: **`[A]`** for `pricing.py`/`settings.py`/`serper_provider.py` + **`[A!]`** for `infra/aws/**` CloudFormation templates (`sdd-profile.md:55` Sensitive Area); Zero-Deferral Floor (`INV-04`).

#### `F-09` (`Major`, `[A!]` upgraded from imported `[A]`, `INV-04`, `INV-08`) — Spend-Ledger Redis Outage Fails Closed Silently with Zero CloudWatch Filter/Alarm
- **Exact `file:line`**:
  - `backend/src/commerce_ai/adapters/quota/redis_store.py:332-347,390-398,410-427` (`RedisSpendLedger.check_spend_cap`, `record_spend`, `FailClosedSpendLedger` log unstructured stdlib `logger.error("Spend ledger unavailable ...")` messages)
  - `backend/src/commerce_ai/adapters/quota/factory.py:124-131,146-162` (startup ping/config errors emit unstructured stdlib `logger.error`)
  - `infra/aws/observability/cloudformation-observability.yaml:73-239,262-295` (all 14 `AWS::Logs::MetricFilter` resources match ONLY `$.event = "chat_turn_completed"`, `"spend_recorded"`, or `"feedback_recorded"`; **zero** MetricFilter or SNS Alarm watches spend-ledger outages despite `spec/system-design.md` `D22` requiring a monitoring alert; cache hits during outage still emit `status="ok"`, and `DegradedRateHighAlarm` requires `>= 20` turns over 15 min)
- **Offline repro output (HEAD `53b10d7`, failing mock Redis)**:
  ```text
  F09_check_res: {'spend_cap_active': True, 'cap_exceeded': False, 'reason': 'spend_ledger_unavailable', 'current_spend_usd': '0', 'cap_usd': '5.00', 'degraded': True}
  F09_emitted_log_record: {'event': 'Spend ledger unavailable (redis://:***@redis.internal:6379/0); failing closed into spend_cap degraded mode: redis down', 'level': 'error', 'logger': 'commerce_ai.adapters.quota.redis_store', 'timestamp': '2026-12-21T00:02:01.216831Z'}
  F09_matches_any_cfn_metric_filter: False
  ```
- **Classification**: **`[A!]`** *(upgraded from imported `[A]`)* — modifies `backend/src/commerce_ai/adapters/quota/**` and `infra/aws/observability/cloudformation-observability.yaml`, both declared Sensitive Areas in `spec/sdd-profile.md:55,57`; Zero-Deferral Floor (`INV-04`).

---

### Check 1B-4 — Negative-Control Eval Discrimination & Prod-Parity (`F-38`, `F-39`) — ❌ FAIL

#### `F-38` (`Major`, `[A]`, `INV-04`, `INV-05`) — `evaluate_scenarios(live_tolerant=True)` Is Non-Discriminative & `test_live_evals.py` Omits Unit-Cost Gate
- **Exact `file:line`**:
  - `backend/tests/evals/eval_runner.py:406,417-621` (when `live_tolerant=True`: skips `expected_store` at `:449`, skips `expected_max_budget` intent match at `:459` and uses LLM's own `active_intent.max_budget` (which is `None` when LLM drops budget!) at `:468`, skips `expected_offer_count` at `:503`, skips `must_include_offer_ids`/`must_exclude_offer_ids`/`expected_top1_offer_id` at `:521`, skips `expected_tier_used` at `:582`, never fails on `used_rule_intent_fallback=True` or `llm_provider_error:*` or `0` returned offers or Call #2 `llm_output_guardrail_fallback`)
  - `backend/tests/evals/test_live_evals.py:57-72` (asserts `pass_rate >= 0.90`, `hallucination_rate == 0.0`, `anti_accessory == 1.0`, `safety == 1.0`, `max_llm_calls <= 2`, but completely omits the `<= $0.002` unit-cost ceiling enforced offline)
- **Proven root cause**:
  - Under `live_tolerant=True`, total LLM outage (`AlwaysFailLLM` raising HTTP 500 on every call) silently falls back to `_parse_with_rules` which returns `status=OK` / `action=search`, so **17/18 (`94.44% >= 90%`)** scenarios pass with `hallucination_rate=0.00%`!
  - Even worse, a completely broken `GarbageLLM` returning invalid JSON paired with an `EmptyCatalog` returning **0 offers on every query** STILL passes **17/18 (`94.44% >= 90%`)** with `hallucination_rate=0.00%` because `0` offers satisfies every vacuous loop (`all(...)` over `[]` is `True`).
  - An adversarial `OverBudgetWrongStoreLLM` that drops `max_budget`, inverts `store` to `amazon`, and injects a hallucinated URL/price in Call #2 still passes **2/2 (`100%`)** on `eval-01` & `eval-02` because Call #2 falls back to template without failing the eval.
- **Offline repro output (HEAD `53b10d7`)**:
  ```text
  Selected live eval scenarios: 18
  F38_AlwaysFailLLM: passed=17/18 (94.44%), halluc=0.00%, failed_ids=['eval-14-sa-msa-clarify']
  F38_GarbageLLM_EmptyCatalog: passed=17/18 (94.44%), halluc=0.00%, failed_ids=['eval-14-sa-msa-clarify']
  F38_OverBudgetWrongStore_eval01_02: passed=2/2 (100.00%), halluc=0.00%
  F38_test_live_evals_checks_unit_cost: False
  ```
- **Classification**: **`[A]`** — touches only `backend/tests/evals/eval_runner.py` and `backend/tests/evals/test_live_evals.py` (outside Sensitive Areas); Zero-Deferral Floor (AI Grounding / Cost & Spend).

#### `F-39` (`Major`, `[A]` harness + `[A!]` workflow, `INV-04`, `INV-07`, `INV-08`) — Live Eval Prod-Parity & Fallback Model Evaluation Gaps
- **Exact `file:line`**:
  - `backend/tests/evals/eval_runner.py:351` (`settings = AppSettings(_env_file=None, explain_mode="auto", guardrail_max_chars=1000)` — hardcodes `explain_mode="auto"` ignoring production default `EXPLAIN_MODE=template` and caller `pricing_settings`)
  - `backend/tests/evals/eval_runner.py:378-384` (constructs `ShoppingAssistantWorkflow(..., response_cache=None)` — omits L2 response cache entirely)
  - `backend/tests/evals/eval_runner.py:739-750` (sets `pass_settings = settings.model_copy(update={"llm_primary_model": model_spec, "llm_fallback_model": None})` — giving the Groq fallback pass `llm_timeout_seconds=1.2` instead of production `llm_fallback_timeout_seconds=0.8`!)
  - `backend/tests/evals/test_live_evals.py:38-58` (`assert len(report.passes) >= 1` silently passes green even when `GROQ_API_KEY` is missing and `skipped_passes=('groq',)`)
  - `.github/workflows/live-evals.yml:43-53,74-106` (passes if EITHER Gemini or Groq key is set; omits `EXPLAIN_MODE=template`; does not clamp upper bound on `max_cost_usd`)
- **Offline repro output (HEAD `53b10d7`)**:
  ```text
  F39_missing_groq_passes: ['gemini'] skipped: ('groq',)
  F39_pass_settings_captured: {
    'gemini/gemini-2.5-flash': {'llm_timeout_seconds': 1.2, 'llm_fallback_timeout_seconds': 0.8, 'explain_mode': 'template'},
    'groq/llama-3.3-70b-versatile': {'llm_timeout_seconds': 1.2, 'llm_fallback_timeout_seconds': 0.8, 'explain_mode': 'template'}
  }
  # Note: inside evaluate_scenarios() line 351, explain_mode is overridden to "auto" regardless of pass_settings,
  # and Groq receives llm_timeout_seconds=1.2 (primary timeout) instead of llm_fallback_timeout_seconds=0.8.
  ```
- **Classification**: **`[A]`** for `backend/tests/evals/{eval_runner.py,test_live_evals.py}` + **`[A!]`** *(upgraded from imported `[A]`)* for `.github/workflows/live-evals.yml` (`sdd-profile.md:55` Sensitive Area); Zero-Deferral Floor (AI Grounding).

---

## 3. Minimal Fix Plan — Non-Overlapping Parallel Clusters

The 12 Stage 1B findings partition cleanly into **5 strictly file-disjoint clusters** so parallel fix workers can execute without merge conflicts.

| Cluster | Findings | Exec | Owned Files (Strictly Disjoint) | Minimal Fix Summary & Verification |
|:---|:---|:---:|:---|:---|
| **`S1B-1`** | `F-04` `[A]`, `F-06` `[A!]`, `F-09` `[A!]` (backend), `F-57` (settings default) | **`[A!]`** | `backend/src/commerce_ai/config/settings.py`<br>`backend/src/commerce_ai/main.py`<br>`backend/src/commerce_ai/ops/warm_cache.py`<br>`backend/src/commerce_ai/api/session_tokens.py`<br>`backend/src/commerce_ai/adapters/quota/factory.py`<br>`backend/src/commerce_ai/adapters/quota/redis_store.py`<br>`backend/tests/unit/test_config_and_models.py`<br>`backend/tests/unit/test_session_tokens.py`<br>`backend/tests/unit/test_quota_and_spend_ledger.py` | 1. Add `hide_input_in_errors=True` to `AppSettings.model_config`; scrub `ValidationError` in `warm_cache.py:280-282` and startup error paths in `main.py` (`F-04`).<br>2. Enforce `session_signing_secret >= 32B` in `app_env in {"staging", "production"}` (`settings.py`, `session_tokens.py`); in `production`, reject `sqlite`, `redis_url=None`, and `localhost` CORS, and return `FailClosedSpendLedger` if `redis_url` is absent (`factory.py`) (`F-06`).<br>3. Emit structured `structlog` event `spend_ledger_unavailable` (with scrubbed reason & stage) from `RedisSpendLedger`, `FailClosedSpendLedger`, and `create_spend_ledger` (`F-09`).<br>4. Raise default `serper_cost_per_call_usd` to `Decimal("0.0010")` (`F-57`). |
| **`S1B-2`** | `F-05` `[A]`, `F-11` `[A!]` | **`[A!]`** | `backend/src/commerce_ai/adapters/observability/logging.py`<br>`backend/src/commerce_ai/agent/graph.py`<br>`backend/src/commerce_ai/adapters/observability/langfuse.py`<br>`backend/src/commerce_ai/adapters/session/sqlalchemy_repo.py`<br>`backend/src/commerce_ai/api/routes.py`<br>`frontend/src/lib/proxy.ts`<br>`backend/tests/unit/test_observability.py`<br>`backend/tests/unit/test_session_repository.py`<br>`backend/tests/integration/test_session_quota_spend_endpoints.py`<br>`frontend/tests/unit/proxy*.test.ts` | 1. Move `PositionalArgumentsFormatter`, `StackInfoRenderer`, and `format_exc_info` **before** `scrub_processor` inside `ProcessorFormatter.processors` (immediately before `renderer`) so both `structlog` and stdlib/`uvicorn.error` formatted tracebacks are scrubbed post-formatting; pass `settings=self._settings` to `_scrub_log_text` at `graph.py:518,784,1065` (`F-05`).<br>2. Hash `session_id` with `hash_session_id()` before creating `TurnTraceRecord` / Langfuse `"sessionId"`, redact incidental emails & regional phone numbers from `user_input` prior to external tracing, hash `session_id` in `SessionDataError` (`sqlalchemy_repo.py:251-253`), add `purge_expired_sessions()` helper, expose authenticated `DELETE /api/v1/session` in `routes.py`, and have `proxy.ts:handleLocalSessionReset` call `DELETE /api/v1/session` before clearing the `HttpOnly` cookie (`F-11`). |
| **`S1B-3`** | `F-08` `[A!]`, `F-35` `[A]`, `F-57` (code), `F-93` `[A]`, `F-96` (code) | **`[A!]`** | `backend/src/commerce_ai/domain/pricing.py`<br>`backend/src/commerce_ai/domain/models.py`<br>`backend/src/commerce_ai/domain/errors.py`<br>`backend/src/commerce_ai/adapters/llm/gemini.py`<br>`backend/src/commerce_ai/adapters/llm/openai_compat.py`<br>`backend/src/commerce_ai/adapters/llm/_resilience.py`<br>`backend/src/commerce_ai/adapters/catalog/serper_provider.py`<br>`backend/tests/unit/test_llm_adapters.py`<br>`backend/tests/unit/test_catalog_serper.py`<br>`backend/tests/unit/test_pricing*.py` | 1. Update `gemini/gemini-2.5-flash` rate to GA `$0.30/$2.50` (cached `$0.075`), add `groq/openai/gpt-oss-20b` published Groq rate (`$0.075/$0.30`), set `DEFAULT_SERPER_COST_PER_CALL_USD = Decimal("0.0010")`, and accept `catalog_attempts: int = 1` in `calculate_turn_cost`/`calculate_search_cost` (`F-08`, `F-57`, `F-96`).<br>2. In `gemini.py`: add `generationConfig["thinkingConfig"] = {"thinkingBudget": 0}`, skip `part.get("thought") is True` when joining response text, and add `thoughtsTokenCount` into billed `output_tokens` (plus `thinking_tokens` telemetry field on `LLMResponse`/`LLMCallUsage`) (`F-08`, `F-35`).<br>3. In `openai_compat.py`: set `reasoning_effort="low"` for reasoning-capable Groq/OpenAI models (e.g. `openai/gpt-oss-*`), extract `completion_tokens_details.reasoning_tokens`; in `_resilience.py`: emit structured warning on `TimeoutError` (`F-93`).<br>4. In `serper_provider.py` + `models.py` + `errors.py`: record `billable_attempts` on `CatalogSearchResult` and `CatalogProviderError` across initial + retry attempts, and reduce `num` (`40` -> `10` or configurable) to avoid 2-credit Starter surcharge (`F-08`, `F-57`). |
| **`S1B-4`** | `F-38` `[A]`, `F-39` `[A]` (harness) | **`[A]`** | `backend/tests/evals/eval_runner.py`<br>`backend/tests/evals/test_live_evals.py`<br>`backend/tests/unit/test_live_eval_harness.py` | 1. Make `evaluate_scenarios(live_tolerant=True)` discriminative: fail on `used_rule_intent_fallback`, `llm_provider_error:*`, `llm_invalid_intent_json`, `0` offers when `expected_offer_count >= 1`, `expected_store` / `expected_max_budget` violations (comparing against `turn.expected_max_budget`, never trusting LLM `null`), and unexpected `llm_output_guardrail_fallback` (`F-38`).<br>2. Honor caller `settings.explain_mode` and L2 `response_cache`, pass `llm_timeout_seconds = settings.llm_fallback_timeout_seconds` (`0.8s`) to the Groq pass, add `<= $0.002` unit-cost gate in `test_live_evals.py`, and reject silent fallback skip unless explicitly opted out (`F-38`, `F-39`).<br>3. Add offline negative-control tests in `test_live_eval_harness.py` proving `AlwaysFailLLM` and `GarbageLLM + EmptyCatalog` fail `< 90%`. |
| **`S1B-5`** | `F-09` `[A!]` (CFN), `F-57` `[A!]` (CFN), `F-39` `[A!]` (workflow) | **`[A!]`** | `infra/aws/observability/cloudformation-observability.yaml`<br>`infra/aws/app-runner/cloudformation-apprunner.yaml`<br>`infra/aws/ecs-fargate/cloudformation-ecs-waf.yaml`<br>`.github/workflows/live-evals.yml`<br>`backend/tests/unit/test_observability_manifests.py`<br>`backend/tests/unit/test_infra_manifests.py` | 1. Add `SpendLedgerUnavailableFilter` (`{ $.event = "spend_ledger_unavailable" }`) + `SpendLedgerUnavailableAlarm` (`Threshold: 1`, `Period: 60`, wired to `AlertTopic`) in `cloudformation-observability.yaml` (`F-09`).<br>2. Parameterize `SerperCostPerCallUsd` (`Default: 0.0010`) -> `SERPER_COST_PER_CALL_USD` in both App Runner and ECS Fargate CFN templates (`F-57`).<br>3. Update `.github/workflows/live-evals.yml` to enforce `EXPLAIN_MODE: template`, clamp upper bound on `max_cost_usd` (`<= 2.00`), and alert/fail when `GROQ_API_KEY` is missing on scheduled runs (`F-39`). |

### Coordination Notes for Fix Workers
1. **Cross-cluster wiring (`S1B-2` <-> `S1B-3`)**: `S1B-3` introduces `CatalogSearchResult.billable_attempts: int = 1` and `CatalogProviderError.billable_attempts: int = 0` (backward-compatible defaults) plus `calculate_turn_cost(..., catalog_attempts=...)` / `calculate_search_cost(..., catalog_attempts=...)`. Once `S1B-3` lands, a 5-line integration hook in `agent/graph.py` and `api/routes.py` (owned by `S1B-2`) passes `billable_attempts` into cost calculation and `spend_ledger.record_spend(...)` even on failed Serper attempts.
2. **External `[H]` dependency (`F-96`)**: Code pricing + `reasoning_effort` cap resolve the software side of `F-93`/`F-96`, while upgrading the Groq key beyond `10 RPM` (or confirming paid tier on `groq/llama-3.3-70b-versatile`) remains tracked in `launch-review.md §6` before external closed-beta invites.
3. **Re-gate before Stage 1C**: After `S1B-1`..`S1B-5` land, re-run all 4 offline Stage 1B repro probes to confirm `4/4 PASS` before spending any Live Test Wallet budget in Stage 1C.

---

## 4. Post-Fix Re-Verification on HEAD `9533820` (2026-12-22) — **4/4 PASS**

- **Branch / HEAD audited**: `launch-fix/v0.1.0-rc3` @ `9533820` (`53b10d7..9533820`, 8 local commits)
- **Landed commits**:
  - `4cbd1b6` — `fix(observability): enforce post-traceback secret redaction and hide validation inputs (F-04, F-05)` *(Cross-Family approved #19)*
  - `2aaf49c` — `fix(evals): enforce negative-control discrimination and prod-parity in eval harness (F-38, F-39)` *(Cross-Family approved #19)*
  - `17fbe4e` — `fix(tests): eliminate slow real-time sleeps to meet INV-07 <30s budget (F-01)` *(Cross-Family approved #23)*
  - `a18727a` — `fix(infra): add spend-ledger CloudWatch alarms, Serper CFN pricing param, and harden live-evals workflow (F-09, F-57, F-39)` *(Cross-Family approved #36)*
  - `c08e4f6` — `fix(pricing): update GA rates, model-aware thinking controls, and credit/failure metering (F-08, F-35, F-57, F-93, F-54)` *(Cross-Family approved #40)*
  - `ccac775` — `fix(privacy): unify keyed telemetry HMAC, mask Langfuse PII, and add session erasure/purge (F-11)` *(Cross-Family approved #45)*
  - `318fd69` — `fix(quota): enforce staging/prod fail-closed defaults, spend-record latch, and single app init (F-06, F-09, F-01)` *(Cross-Family approved #47)*
  - `9533820` — `fix(integration): wire credit/failure spend metering, CORS DELETE, and GA rate test sync (F-08, F-11, F-57)` *(Cross-Family approved #51 + Stage 1 Arch Diff Check PASS `INV-01..INV-09`)*
- **Mode**: 100% offline in-memory Python probes (`_env_file=None`, `sqlite+aiosqlite:///:memory:`, mocked `httpx.MockTransport` / ASGI transport; zero writes to `.next/` or `commerce_ai.db`; zero real `.env` secrets read; `$0.00` spent)
- **Post-Fix Stage 1B Verdict**: **✅ 4/4 PASS — Stage 1B Mini Security & Spend Guard CLEARED for Stage 1C live canary calls.**

### 4.1 Before vs. After Gate Scorecard (`53b10d7` -> `9533820`)

| Check | Guard Requirement | `53b10d7` Baseline | `9533820` Post-Fix | Key Verified Proofs on `9533820` |
|:---|:---|:---:|:---:|:---|
| **1B-1** | Post-traceback secret redaction (`F-04`, `F-05`) | ❌ FAIL | ✅ **PASS** | `hide_input_in_errors=True`; `0` secret leaks in `ValidationError`, `warm_cache` stderr, `structlog` `exc_info=True`, `uvicorn.error` JSON/console tracebacks, JSON-value-only safety net, `ExtraAdder()` stdlib extras, and `TELEMETRY_HMAC_KEY`. |
| **1B-2** | Session/user ID obfuscation & erasure (`F-11`) | ❌ FAIL | ✅ **PASS** | Langfuse `sessionId` == CloudWatch `session_hash` (32-hex keyed HMAC != raw sid, != unsalted sha256, != `session_tokens` sig); emails + EG/SA/AE phones masked in chat & `/search`; `SessionDataError` pseudonymized; `purge_expired_sessions()` works; `DELETE /api/v1/session` (`401` forged / `204` valid) + CORS `DELETE` + `proxy.ts:handleLocalSessionReset`. |
| **1B-3** | Pricing accuracy, thinking/reasoning controls & spend-ledger fail-loud (`F-06`, `F-08`, `F-09`, `F-35`, `F-54`, `F-57`, `F-93`, `F-96`) | ❌ FAIL | ✅ **PASS** | `staging`/`production` strict validators + `FailClosedSpendLedger`; `RedisSpendLedger` `record_spend` fail-closed latch + recovery flush; `spend_ledger_unavailable`, `spend_record_failed`, `pricing_fallback_used` JSON events match `cloudformation-observability.yaml`; GA Gemini `$0.30/$2.50` + `thinkingBudget=0` (2.5-flash only) + thought filter + `thoughtsTokenCount` without double-count; Groq `gpt-oss-20b` `$0.075/$0.30` + `reasoning_effort="low"` without double-count; Serper `$0.0010` + `credits` + coalesced `[2, 0, 0]` + CFN `SerperCostPerCallUsd`; router/graph/routes billed-failure metering exact. |
| **1B-4** | Negative-control eval discrimination & prod-parity (`F-38`, `F-39`) | ❌ FAIL | ✅ **PASS** | `AlwaysFailLLM` **4/18 (22.22% < 90%)**, `GarbageLLM + EmptyCatalog` **4/18 (22.22%)**, `OverBudgetWrongStoreLLM` **0/2 (0.00%)**; `assert_live_eval_report_passes` rejects `AlwaysFailLLM` & missing fallback; Gemini `1.2s`/Groq `0.8s` + `explain_mode="template"`; `LIVE_EVAL_MAX_CASES` floor (`18` / `4` subset) & `$2.00` clamp enforced in both `test_live_evals.py` & `.github/workflows/live-evals.yml`. |

### 4.2 Exact Deterministic Offline Probe Outputs (HEAD `9533820`)

#### Check 1B-1 Probe Output (`F-04`, `F-05`) — ✅ PASS
```text
=== POST-FIX CHECK 1B-1 (F-04, F-05) on HEAD 9533820 ===
hide_input_in_errors: True
F04_validation_error_leaks: [('langfuse_host', False), ('prod_short_secret', False)]
F04_warm_cache_rc: 2 pw_leaked_to_stderr: False
F04_safe_summary_tel_key: *** in_repr: False
JSON_LINE[0] event=structlog_exc_boom logger=probe.structlog has_exc=True valid_json=True leaked=False
JSON_LINE[1] event=uvicorn_exc_boom logger=uvicorn.error has_exc=True valid_json=True leaked=False
JSON_LINE[2] event=stdlib_extra_event logger=probe.stdlib has_exc=False valid_json=True leaked=False
F05_ExtraAdder_scrubbed_keys: {'telemetry_hmac_key': '***', 'api_key': '***', 'custom_note': 'embedded *** and Basic *** and ?key=***'}
F05_console_traceback_leaked: False
CHECK_1B_1_PASS: True
```

#### Check 1B-2 Probe Output (`F-11`) — ✅ PASS
```text
=== POST-FIX CHECK 1B-2 (F-11) on HEAD 9533820 ===
F11_lf_sid: 3559fbc438aa4bf8bf4997321d3b7c4e len: 32
F11_lf_eq_cw: True
F11_distinct_from_raw_unsalted_and_tokensig: True
F11_derived_key_distinct_from_tokensig: True
F11_langfuse_pii_leaked: False search_query_masked: call [REDACTED_PHONE] mail [REDACTED_EMAIL]
F11_SessionDataError_leaks_raw_sid: False msg: Corrupt session payload for session_hash=3559fbc438aa4bf8bf4997321d3b7c4e (sqlite+aiosqlite:///:memory:)
F11_purge_expired_sessions_deleted: 1 remaining: None
F11_DELETE_forged_status: 401 valid_status: 204 row_deleted: True
F11_CORS_allows_DELETE: True proxy_ts_wired: True
CHECK_1B_2_PASS: True
```

#### Check 1B-3 Probe Output (`F-06`, `F-08`, `F-09`, `F-35`, `F-54`, `F-57`, `F-93`, `F-96`) — ✅ PASS
```text
=== POST-FIX CHECK 1B-3 (F-06, F-08, F-09, F-35, F-54, F-57, F-93, F-96) on HEAD 9533820 ===
F06_checks: {'staging_no_secret': 'REJECTED_OK', 'prod_sqlite': 'REJECTED_OK', 'prod_no_redis': 'REJECTED_OK', 'prod_localhost_cors': 'REJECTED_OK', 'signer_staging': 'REJECTED_OK', 'factory_prod_no_redis': 'FailClosedSpendLedger'}
F09_ledger_states: {'down': (True, 'spend_ledger_unavailable'), 'latched': (True, 'spend_record_failed'), 'recovered': (False, '1.25'), 'events_emitted': ['pricing_fallback_used', 'spend_ledger_unavailable', 'spend_record_failed'], 'cfn_filters_ok': True}
F08_F35_gemini: {'rate': ('0.30', '2.50', '0.075'), 'flash_thinkingConfig': {'thinkingBudget': 0}, 'pro_thinkingConfig': None, 'thought_filtered_json_ok': True, 'output_tokens': 700, 'reasoning_tokens': 600, 'cost_exact_no_double_count': True, 'cost_usd': '0.00199'}
F93_F96_groq: {'oss_rate': ('0.075', '0.30'), 'pricing_fallback': False, 'oss_reasoning_effort': 'low', 'llama_reasoning_effort': None, 'output_tokens': 350, 'reasoning_tokens': 260, 'cost_exact_no_double_count': True}
F57_F54_serper: {'default_cost': '0.0010', 'retry_500_plus_credits2_total': 3, 'coalesced_upstream_calls': 1, 'coalesced_credits': [2, 0, 0], 'coalesced_cache_hits': [False, True, True], 'cfn_serper_param_ok': True}
F08_billed_failures: {'router_turn_llm_cost': '0.00071', 'expected_router_llm_cost': '0.00071', 'router_exact_match': True, 'search_fail_status': 503, 'search_fail_ledger_recorded_usd': '0.002'}
CHECK_1B_3_PASS: True
```

#### Check 1B-4 Probe Output (`F-38`, `F-39`) — ✅ PASS
```text
=== POST-FIX CHECK 1B-4 (F-38, F-39) on HEAD 9533820 ===
F38_AlwaysFailLLM: 4/18 (22.22%)
F38_GarbageLLM_EmptyCatalog: 4/18 (22.22%)
F38_OverBudgetWrongStore_eval01_02: 0/2 (0.00%)
F39_captured_pass_settings: {'gemini/gemini-2.5-flash': {'llm_timeout_seconds': 1.2, 'explain_mode': 'template'}, 'groq/llama-3.3-70b-versatile': {'llm_timeout_seconds': 0.8, 'explain_mode': 'template'}}
F39_gates: {'gate_rejected_always_fail': True, 'gate_rejected_missing_fb': True, 'floor_blocked_17': True, 'floor_blocked_3_subset': True, 'subset_4_ok': True, 'cost_clamped_2_00': True, 'workflow_yaml_ok': True}
CHECK_1B_4_PASS: True
```

### 4.3 Residual Non-Blocking Notes & External `[H]` Items
- **External `[H]` items (tracked in `launch-review.md §6`, non-blocking for Stage 1C local canary)**: `F-94`/`F-96` paid Gemini/Groq RPM & zero-retention tiers before external closed-beta invites; GitHub Actions `live-evals.yml` secrets confirmation; Stage 4.4 live AWS CloudWatch SNS alert drill.
- **Stage 2 minor/doc follow-ups (per #51)**: sync `spec/system-design.md`, `spec/sdd-profile.md`, and `infra/aws/RUNBOOK.md` to document `DELETE /api/v1/session`, `TELEMETRY_HMAC_KEY`, `SERPER_COST_PER_CALL_USD=0.0010`/`SERPER_NUM_RESULTS=20`, and the 3 new spend/pricing alarms; wire `result.billable_credits` in `backend/src/commerce_ai/ops/warm_cache.py:412`.
