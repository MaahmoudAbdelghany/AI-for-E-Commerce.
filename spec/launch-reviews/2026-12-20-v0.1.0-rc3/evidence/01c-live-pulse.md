# Stage 1C — Live Semantic & Burst Pulse Evidence (2026-12-22)

- **Branch / HEAD tested**: `launch-fix/v0.1.0-rc3` @ `9533820` (post Stage 1A **12/12 PASS** & Stage 1B **4/4 PASS**)
- **Runner script**: `<scratch>/stage1c_live_pulse.py` (outside git repo; in-memory SQLite/cache/quota/ledger; keys loaded strictly via `AppSettings(_env_file=...)` with `SecretStr` + `hide_input_in_errors=True`)
- **Spend vs. Wallet**: **`$0.010210`** (`0.51%` of `$2.00` `LIVE_EVAL_MAX_COST_USD` wallet; `10.2%` of `$0.10` Stage 1C hard cap; `aborted_by_cap: false`)
  - Direct + Burst LLM: `$0.001047` (`$0.000868` Gemini + `$0.000179` Groq)
  - Direct Serper (3 markets × 2 credits × `$0.0010`): `$0.006000`
  - E2E FastAPI routes (`/chat` + `/chat/stream` + `/search`): `$0.003163`
- **Secret & Token Leak Audit**: **PASS (`0` leaks)** — `any_env_secret_in_report: false`, `any_raw_session_token_in_report: false`, `secret_leaks_in_logs: false`, `raw_token_leaks_in_logs: false`, `raw_sid_leaks_in_logs: false`
- **Stage 1C Verdict**: **⚠️ MIXED — Stage 1B Safety/Pricing/Groq Controls VERIFIED LIVE, but 3 Production-Blocking Live Defects Confirmed (`F-57` `num=20`->2 credits, `F-92` Serper & Gemini latency timeouts, `F-95` `0/3` parsed offers across EG/SA/AE) + New Gemini 5s Tail-Latency Spike (`F-97`)**

---

## 1. Compact Results Table

| Probe | Target / Config | HTTP / Status | Latency (ms) | Tokens / Credits / Offers | Cost (USD) | Stage 1C Verdict |
|:---|:---|:---|:---|:---|:---:|:---|
| **1a. Direct Gemini** | `gemini/gemini-2.5-flash` (`8.0s` cap, `thinkingBudget=0`) | `200 OK` · `json_valid=True` (`action=search, scope=shopping`) | `4938.86` (**> 1.2s** prod cap) | `in=484, out=117, reasoning=0` (`raw_thoughts=null`) · `pricing_fallback=False` | `$0.000438` | ⚠️ **Guard PASS (`F-35`/`F-08`), Latency FAIL (`F-97`)** |
| **1b. Direct Groq** | `groq/openai/gpt-oss-20b` (`8.0s` cap, `reasoning_effort="low"`) | `200 OK` · `json_valid=True` (`action=search, scope=shopping`) | `416.92` (`< 0.8s` prod cap) | `in=547, out=151, reasoning=76` · `pricing_fallback=False` | `$0.000086` | ✅ **PASS (`F-93` & `F-96` rate card fixed!)** |
| **1c. Serper `EG`** | `num=20`, `8.0s` cap, `"سماعات بلوتوث اقل من 2000 جنيه"` (`ar`) | `200 OK` | `1077.47` (**> 1.0s** prod cap) | **`raw_credits=2`**, `raw_shopping=0`, **`parsed_offers=0`** | `$0.002000` | ❌ **FAIL (`F-57` 2 credits, `F-92` >1s, `F-95` empty EG)** |
| **1c. Serper `SA`** | `num=20`, `8.0s` cap, `"laptop under 3000 SAR"` (`en`) | `200 OK` | `1993.44` (**> 1.0s** prod cap) | **`raw_credits=2`**, `raw_shopping=40`, **`parsed_offers=0`** | `$0.002000` | ❌ **FAIL (`F-57` 2 credits, `F-92` >1s, `F-95` 0/40 parsed)** |
| **1c. Serper `AE`** | `num=20`, `8.0s` cap, `"smartwatch under 1000 AED"` (`en`) | `200 OK` | `984.02` (`< 1.0s`) | **`raw_credits=2`**, `raw_shopping=40` (`4` Amazon!), **`parsed_offers=0`** | `$0.002000` | ❌ **FAIL (`F-57` 2 credits, `F-95` 0/40 incl. 4 Amazon)** |
| **2a. `POST /api/v1/chat`** | Prod defaults (`template`, `serper`, `live`, `1.2s`/`0.8s`/`1.0s`/`3.0s`) · SA `"gaming headset under 300 SAR"` | `200` · `status=degraded` (`catalog_provider_error:serper`) | `2890.35` | `offers=0`, `llm_calls=1`, `fallback=True (groq)`, `rule_fb=False`, `session_hash` 32-hex | `$0.001084` | ⚠️ **Degradation/Failover/Log PASS, Catalog Timeout FAIL (`F-92`)** |
| **2b. `POST /api/v1/chat/stream`** | Prod defaults · AE `"wireless mouse under 200 AED"` | `200 text/event-stream` · `["intent","offers","summary","done"]` · `degraded` | `3039.43` (**> 3.0s** budget) | `offers=0`, `fallback=True (groq)`, `rule_fb=False`, `catalog_provider_error:catalog` | `$0.000079` | ⚠️ **SSE Sequence/Failover PASS, Deadline/Timeout FAIL (`F-92`)** |
| **2c. `POST /api/v1/search`** | Prod defaults · EG `"iphone charger"` (`include_accessories=True`) | `503 catalog_unavailable` (zero 500!) | `2027.35` (2× `1.0s` timeouts) | `offers=0`, **2 failed timeout credits billed (`$0.0020`)** | `$0.002000` | ⚠️ **Billed-Failure Metering PASS (`F-08`), Timeout FAIL (`F-92`)** |
| **2d. `DELETE /api/v1/session`** | Live `X-Session-Token` from `POST /api/v1/chat` | **`204 No Content`** | `5.60` | Session row deleted cleanly | `$0.000000` | ✅ **PASS (`F-11`)** |
| **3a. Gemini Burst (15×)** | `gemini/gemini-2.5-flash` (`5.0s` cap, `max_tokens=120`, no sleep) | **`8` `200 OK` · `7` timeouts (46.7%)** · `0` `429` | `p50=4994.69` · `p95=5017.91` · `max=5017.91` | `8/8` valid JSON, **`total_reasoning_tokens=0`**, **`12/15` (80%) > 1.2s** | `$0.000430` | ❌ **FAIL (`F-97` Gemini 5s timeouts/latency; `F-35` PASS)** |
| **3b. Groq Burst (5×)** | `groq/openai/gpt-oss-20b` (`5.0s` cap, `max_tokens=120`, no sleep) | **`5/5` `200 OK`** · `0` `429` · `0` `400` | `p50=264.73` · `p95=475.36` · `max=475.36` | `5/5` valid JSON, `reasoning=40/155`, **`0/5` > 0.8s** | `$0.000093` | ✅ **PASS (`F-93` fixed; `F-96` 10-RPM `[H]` tier stays tracked)** |

---

## 2. Detailed Stage 1C Observations & Root-Cause Diagnostics

### 2.1 Stage 1B Controls Confirmed Working Live
1. **`F-35` & `F-08` Gemini `thinkingBudget: 0` + thought filtering**: Across **9/9** live HTTP 200 responses (`1` direct + `8` burst), `gemini-2.5-flash` emitted **`0` reasoning/thinking tokens** (`raw_thoughts_token_count: null`, `reasoning_tokens: 0`) and **9/9 valid JSON objects**, billed at exact GA `$0.30/$2.50` (`pricing_fallback: false`).
2. **`F-93` & `F-96` (code) Groq `reasoning_effort="low"` + rate card**: Previously failed `0/5` in `v0.1.0-rc2` Step 3.2 and `5/14` in Step 4.2 (`400 json_validate_failed` with `72.7%` reasoning tokens). Now achieved **8/8 (`100%`) HTTP 200 valid JSON** (`1` direct + `2` E2E live failovers + `5` burst), **`0` HTTP 400s**, `p50=264.73ms` / `p95=475.36ms` (`0/6` exceeded `0.8s` prod fallback timeout!), `pricing_fallback: false`, at **`$0.000086/call`**.
3. **`F-11` Keyed Telemetry HMAC, Zero Secret/Token Leakage & `DELETE /api/v1/session`**: Both E2E chat turns logged 32-hex keyed HMAC `session_hash` values (`eaf8b87af0545425ae80efcae62b27f5`, `81d41571bf667b5e1f8fe76ee14eb0a6`) with **zero** raw keys, **zero** raw `X-Session-Token` headers, and **zero** raw `session_id`s in stdout/logs; `DELETE /api/v1/session` returned **`HTTP 204`** in `5.60ms`.
4. **`F-08` Billed-Failure Metering & `INV-08` Graceful Degradation**: On `POST /api/v1/search`, two consecutive `1.0s` Serper timeouts returned clean `HTTP 503 catalog_unavailable` (zero 500) AND metered **`$0.002000`** (`2` failed timeout credits × `$0.0010`) into `spend_ledger`. On `/chat` and `/chat/stream`, Gemini `1.2s` timeouts failed over seamlessly to Groq, and Serper timeouts returned honest `status="degraded"` with `0` fabricated offers (`INV-05`, `INV-08`).

### 2.2 Confirmed & Newly Discovered Live Defects (Blocking Live Product Quality / Cost)

#### 1. `F-57` (Confirmed Live — Follow-Up Needed): `serper_num_results=20` STILL Bills `2` Credits (`$0.0020`/search)
- **Live proof**: All `3/3` direct Serper `/shopping` calls (`EG`, `SA`, `AE`) requested `"num": 20` and Serper returned **`"credits": 2`** on all 3 (`$0.0020` per search on Starter `$0.0010/credit`). Even when `raw_shopping_count == 0` (`EG`), Serper charged **`2` credits**!
- **Impact**: At `2` credits (`$0.0020`), catalog search ALONE hits the entire `$0.002` uncached unit-cost ceiling (`mission.md §4`) before adding any LLM cost (`$0.00244/turn` with Gemini or `$0.00209/turn` with Groq).
- **Stage 2 fix**: Lower default `serper_num_results` from `20` -> **`10`** (`1` credit = `$0.0010` on Starter -> `$0.00144 <= $0.002`!) and confirm `raw_credits_field == 1` in Stage 3.

#### 2. `F-95` (Confirmed Live — Root Causes Exposed): `0/3` Parsed Offers Across `EG`, `SA`, `AE`
- **Live proof**:
  - **`EG` (`"سماعات بلوتوث اقل من 2000 جنيه"`, `gl="eg"`, `hl="ar"`)**: `HTTP 200`, **`raw_shopping_count: 0`**, `parsed_whitelisted_offers: 0`. Including natural-language Arabic budget phrases (`اقل من 2000 جنيه`) inside Serper's `q` (combined with sparse Google Shopping `gl="eg"` Arabic results) returned an empty `"shopping": []` array.
  - **`SA` (`"laptop under 3000 SAR"`, `gl="sa"`, `hl="en"`)**: `HTTP 200`, `raw_shopping_count: 40`, **`parsed_whitelisted_offers: 0`**. Top raw sources were `ubuy.com (14)`, `Laptops King (7)`, `IT Parts Now (3)`, `Revibe KSA (3)`, `ExcelDisc (2)`, `Digital World Technology (2)` (with `33/40` links hosted on `www.google.com`) — zero Noon/Amazon hits because `store=BOTH` sends no store bias and `"under 3000 SAR"` pollutes `q`.
  - **`AE` (`"smartwatch under 1000 AED"`, `gl="ae"`, `hl="en"`)**: `HTTP 200`, `raw_shopping_count: 40`, **`parsed_whitelisted_offers: 0`** — **despite Serper returning `4` items with `source="Amazon"`** (`eBay - popshop2020 (12)`, `eBay - bigfashionshop (7)`, `McGrocer (4)`, **`Amazon (4)`**, etc., `16` links on `www.google.com`)! Those `4` Amazon items were rejected inside `_parse_item()` (foreign USD `$` price marker, `source="Amazon"` regional attribution mismatch against `amazon.ae`, or non-allowlisted link host).
- **Stage 2 fix**: (a) Strip budget/price/currency phrases from `SerperShoppingProvider` query `q` and scope store queries cleanly (`noon` / `amazon` regional targeting); (b) inspect and fix `_parse_item()` / `markets.py` merchant attribution & currency/link handling for Google Shopping `www.google.com` links (`source="Amazon"` / `"Noon"` + regional domains) and evaluate Serper `/search` or clean product-noun `/shopping` queries for `gl="eg"`.

#### 3. `F-92` (Confirmed Live) & **`F-97` (New Finding)**: Production Timeout Budget Violated by Both Serper (`1.0s`) and Gemini 2.5 Flash (`1.2s` vs `~5.0s` Observed Latency)
- **Serper (`F-92`)**: Direct latency was `1077.47ms` (`EG`), `1993.44ms` (`SA`), `984.02ms` (`AE`) — **2/3 > `1.0s`**. Under shipped prod defaults (`serper_timeout_seconds=1.0`, `request_deadline_seconds=3.0`), **3/3 (`100%`)** E2E routes failed catalog fetch (`POST /chat` `catalog_provider_error:serper`, `POST /chat/stream` `catalog_provider_error:catalog` at `3039.43ms > 3.0s`, `POST /search` `503 catalog_unavailable` at `2027.35ms`).
- **Gemini 2.5 Flash (`F-97`, New Major)**: Even with `thinkingBudget: 0` (`reasoning_tokens=0`) and `max_tokens=120`:
  - Direct call: **`4938.86ms`** (`4.1×` over prod `llm_timeout_seconds=1.2s`).
  - 15-call consecutive burst (`5.0s` timeout): **`7/15` (46.7%) timed out at `5.0s`**, `8/15` returned `200 OK`, **`p50=4994.69ms`**, **`p95=5017.91ms`**, **`12/15` (80.0%) exceeded prod `1.2s`**.
  - In E2E routes, **2/2 (`100%`)** turns timed out on Gemini at `1.2s`, burning `40%` of the `3.0s` request budget before Groq answered in `~0.4s`, starving Serper of remaining deadline.
  - *(Note: `0/15` HTTP `429`s occurred during the Gemini burst only because `~5s`/call naturally paced throughput to `~12 RPM`; `F-94` free-tier RPM/throttling upgrade to paid Tier 1+ remains an `[H]` gate before external closed-beta invites, and local `.env` had `LLM_TIMEOUT_SECONDS=8.0` / `SERPER_TIMEOUT_SECONDS=4.0` / `EXPLAIN_MODE=llm` which had masked `F-92`/`F-97` locally.)*

---

## 3. Raw Sanitized Telemetry Summary (JSON Excerpt)

- **Local `.env` non-secret overrides observed** (Part 2 explicitly forced prod defaults `template`/`1.2s`/`0.8s`/`1.0s`/`3.0s`/`num=20`/`$0.0010`):
  - `llm_primary_model="gemini/gemini-2.5-flash"`, `llm_fallback_model="groq/openai/gpt-oss-20b"`
  - `llm_timeout_seconds_in_env=8.0`, `llm_fallback_timeout_seconds_in_env=0.8`, `serper_timeout_seconds_in_env=4.0`, `serper_num_results_in_env=20`, `serper_cost_per_call_usd_in_env="0.0010"`, `explain_mode_in_env="llm"`
- **Total Stage 1C spend recorded**: **`$0.010209950`** (`$0.010210` / `$2.00` wallet = **`0.51%`**).
