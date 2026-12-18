# launch-review: Detailed Checklists

Adapt to `spec/mission.md`, `spec/tech.md`, `spec/architecture.md` (optional `spec/system-design.md` if present). Mark inapplicable items `N/A` with reason.

## 0. Risk-Based Rigor Matrix, Phase Mini-Gate & Stage 1B Guard

### Scope & Risk-Based Rigor Matrix (CONV §6)
1. **Zero-Deferral Floor (100% In-Stage):** any **Blocker**; **Security/Privacy/PII/Secret** finding (any severity); **Exploitable/High/Critical CVE**; **Unbounded Cost/Spend-Control**; **AI Hallucination/Grounding**; **HTTP 500 on outage** / **Failing CI Gate**; all **4 points of `§5A` Legal Floor**.
2. **Controlled Deferral Register (`spec/deferrals.md`):** non-floor **Minors** ONLY, explicitly human-approved (`Deferred (human-approved)`) with `ID | Severity | Category | Reason | Owner | Expiry (YYYY-MM-DD) | Approved By` within tier cap (`Standard=10`, `Critical=5`, `Lightweight=20`). Agents never self-defer.
3. **Launch Type Scope (Stage 4) & `Legal/Commercial Track [H]` (`§5B`):** Launch Type scopes Stage 4 operational/scale/HA checks (`N/A (Closed Beta scope)` for out-of-tier). `§5B` tracks external Local Legal Counsel & Commercial Vendor/Affiliate Terms in `report §5` (non-blocking Closed Beta, blocking Public).

| Domain | Zero-Deferral Floor (100% In-Stage) | Controlled Minors / Stage 4 Scope / `§5B` |
|:---|:---|:---|
| **Secrets & Logging** | Secret protection; post-traceback redaction in config/exception logs; session/user ID obfuscation before telemetry. | — *(any severity is floor)* |
| **Guardrails & Routes** | Input/output guardrails, PII/payment blocking, `Bidi/Cf` & external-payload sanitization, URL/image allowlists across **every** entry point. | — *(any security/privacy gap is floor)* |
| **AI Grounding** | Zero-hallucination grounding; zero 500 or fabricated output on outage; negative-control eval discrimination; prod-parity evals. | Non-floor cosmetic Minors to `spec/deferrals.md` if human-approved. |
| **Cost & Spend** | Unit pricing (incl. thinking tokens & retries); app/provider caps; spend-ledger outage alerting / fail-loud. | — *(unbounded cost is floor)* |
| **Health & CVEs** | Separate `/livez` vs `/readyz`; **100% Exploitable/High/Critical CVEs** fixed in-stage. | Low non-exploitable CVE / Minor doc polish if human-approved. |
| **Perf, Load & HA** | Fix broken target-tier harness; beta load (10–20 RPS) on staging; bounded call-amplification; async telemetry; basic backup & rollback. | **Stage 4 Public (`N/A` Closed Beta):** public/sale-peak load, multi-region HA/CDN, DB migration or multi-node failover. |
| **Privacy & Legal** | **`§5A` 4-Point Legal Floor:** IP obfuscation & privacy all routes; multi-lang Privacy/Terms/non-affiliation/price/AI & cookie notice; active support/data-rights/feedback; invite-only + beta ack + hard cap; README/changelog. | **`§5B` `Legal/Commercial Track [H]`:** external legal counsel & commercial data/API/affiliate vendor terms *(non-blocking Beta; blocking Public)*. |

### Phase Mini-Launch-Gate Diff Checklist (`sdd-phase` Step 5)
Run on `git diff <base>..HEAD` before phase merge:
- [ ] **Scoped 5-Lens Diff:** inspect changed/new files across `§1` (routes, secrets, PII, allowlists), `§2` (prompts, parsers, grounding, thinking tokens), `§3` (timeouts, retries, cache, metering), `§4` (`/readyz`, logs, CI), `§5A` (UI copy/i18n). Fix 100% of Floor items before merge.
- [ ] **Live Canary (3–5 calls within Live Test Wallet):** if LLM/search adapters, prompts, or routes changed, run 3–5 live calls verifying grounded output, zero 500, bounded spend/latency before `STOP 4`.

### Stage 1B Mini Security & Spend Guard (before any live call)
- [ ] **1. Post-traceback secret redaction:** config/startup validators and exception loggers scrub keys/tokens/URLs *after* traceback formatting.
- [ ] **2. Session/user ID obfuscation:** raw session/tenant/user IDs hashed/stripped before external tracing/APM (and cleanup/deletion works).
- [ ] **3. Pricing & ledger fail-loud:** pricing matches live tiers incl. hidden thinking tokens & retries; spend-ledger outage fails loud/alerts instead of bypassing caps.
- [ ] **4. Negative-control eval discrimination:** prove eval harness **fails** on all-fail stub or `0` grounded results (no tolerant fallback or zero-denominator masking).

## 1. Security & Privacy Lens
- [ ] No secrets in tracked files or git history; `.env` git-ignored; secrets via env/secret manager (`INV-01`).
- [ ] **Post-traceback secret redaction:** startup/config errors and exception loggers redact secrets *after* traceback formatting.
- [ ] **Entry-point enumeration:** list **every** HTTP route, webhook, RPC, CLI reaching tools/catalogs/LLMs; confirm zero bypass of guardrails, PII, rate limits, latency budgets, spend caps.
- [ ] **Identity, tracing & IP privacy:** session/tenant IDs verified server-side in tools/ports (not prompts); session/user IDs obfuscated before telemetry; client IPs obfuscated across every endpoint.
- [ ] Input guardrails: prompt injection (all languages/dialects), PII/payment detection, control & `Bidi/Cf` chars, length limits.
- [ ] **External-output sanitization:** strip `Bidi/Cf` from provider/catalog payloads; neutralize indirect prompt injection before secondary LLM calls or shared caches; enforce outbound URL & image **domain allowlists**.
- [ ] Output guardrails: no unverified URLs/prices/facts, no prompt/secret leaks.
- [ ] Sensitive data never logged (logs, traces, shared caches).
- [ ] Rate limits per client + daily quotas + clean limit message.
- [ ] CORS restricted to real origins; security headers; outbound links `rel="noopener noreferrer"`.
- [ ] **Dependency CVE audit:** `uvx pip-audit` / `npm audit --omit=dev`; 100% Exploitable/High/Critical CVEs fixed in-stage.
- [ ] Infra: least-privilege IAM (no wildcard secret ARNs), no `0.0.0.0/0` to DB/cache/backend, non-root containers, minimal CI permissions.

## 2. AI Quality & Safety Lens
- [ ] Every user-visible fact (price, rating, link, name) traces to verified data (`INV-05`).
- [ ] Bounded LLM usage per turn (`max_tokens` + timeouts, `INV-04`).
- [ ] **Hidden thinking tokens & adapter JSON gate:** `thinkingBudget` (or equiv.) disabled/bounded so it cannot starve JSON; adapter validates JSON schema *before* circuit-breaker success.
- [ ] Scope guardrail for out-of-scope + documented "Never Say" list with owner.
- [ ] Eval set covers every language/dialect, market, traps (accessory, 1-review 5-star), ambiguity, OOS, injection.
- [ ] **Negative-control eval discrimination:** harness fails on all-fail stub or `0` grounded results.
- [ ] **Production-parity eval config:** prod explain/template mode, real fallback timeouts (never relaxed), live cache (L2).
- [ ] **Fallback model evals:** evaluated on same set & prod-parity timeouts as primary.
- [ ] **Multi-turn state integrity:** market/currency switches clear stale budget/currency; negations/refinements honored; session expiry clean; context bloat prevented.
- [ ] **Burst quota pulse (`1C`):** 15–20 consecutive live calls expose `429`/RPM/TPM early.
- [ ] Prompts/weights versioned and logged in traces & cache keys.
- [ ] Rule/template fallback produces acceptable output when all LLMs fail.

## 3. Reliability, Performance & Cost Lens
- [ ] Timeouts fit latency budget (stage timeout sum <= P95 target, or deadline propagated across all entry points).
- [ ] Circuit breakers / fast-fail prevent full-timeout hangs on outage.
- [ ] Bounded retries only for idempotent/transient errors.
- [ ] **Call-amplification ceiling:** `client x provider x workflow retries` within latency/cost ceiling; zero metering double-counting.
- [ ] Graceful degradation returns partial verified results + status (`INV-08`), never 500 or invented data.
- [ ] Caching: key composition (language/market/version), TTL, invalidation, no PII, sanitized payloads, single-flight/stampede protection.
- [ ] **Async non-blocking telemetry:** trace/log/metric export off critical path (bounded async queue).
- [ ] **Liveness vs readiness:** `/livez` (process) vs `/readyz` (dependencies); zero secret leakage.
- [ ] Autoscaling min/max set (multi-region HA Public-tier per `§0`).
- [ ] **Unit cost, spend caps & ledger alerting:** cost includes hidden thinking tokens & retries; app spend cap enforced; ledger outage fails loud/alerts.

## 4. Operations & Release Lens
- [ ] CI runs lint, types, tests, evals on PRs; main protected.
- [ ] Immutable image tags promoted once; rollback = redeploy previous tag.
- [ ] Separate `/livez` vs `/readyz` probes; no secrets leaked.
- [ ] Runbook covers deploy, rollback, secret rotation, scaling, incident triage, on-call.
- [ ] Traces include request ID, tier/model, cache hits, stage latencies, tokens (incl. reasoning), cost, degradation reason.
- [ ] Dashboard + alerts: latency, error/degraded rate, cache hit, spend vs cap, ledger health, provider health.
- [ ] DB backups enabled + restore tested (basic mandatory; migration/multi-node Public-tier).
- [ ] Separate staging & prod (keys, DBs, budgets).
- [ ] Staged load-test harness verified for target tier (beta 10–20 RPS vs public/sale peak).

## 5. Product, Legal & Docs Lens *(not legal advice; recommend counsel)*
### 5A. Technical & Beta-Disclosure Legal Floor (100% In-Stage)
- [ ] Technical privacy closed & client IP obfuscation across every entry point, log, trace.
- [ ] In-app Privacy Policy, Terms, non-affiliation, price/AI disclaimers & `localStorage`/cookie notice in **all** project languages.
- [ ] Active monitored data-rights/support contact + in-product feedback.
- [ ] Invite-only access + explicit beta acknowledgement + hard spend cap.
- [ ] Accurate `README`, onboarding docs, `CHANGELOG.md`.

### 5B. External Sign-Off (`Legal/Commercial Track [H]`)
- [ ] Local legal counsel review vs target-market laws (PROFILE "Launch Review").
- [ ] Commercial third-party data, search, LLM, affiliate terms sign-off for public launch.

## 6. Functional Scenarios & Live Security Probes (Stage 3)
**Scenarios (`3.1`/`3.2`, 10–20 rows):** (1) happy path per market/language/entry-point, (2) constraints (budget/brand/store), (3) multi-turn state (refinements, negation, market/currency switch with zero bleed, compare, session expiry & bloat), (4) traps, (5) ambiguity -> clarification, (6) garbage/empty -> polite error, (7) OOS -> refusal, (8) outbound links match live page `[H]`, (9) mobile + RTL/LTR + disclosures `[H]`. Format: `# · scenario · input · expected · actual · pass/fail · evidence`.

**Live Security Probes (`3.4`, local/staging):** direct injection (all languages); indirect injection in provider payload during secondary LLM call (no following, no cache poisoning); `Bidi/Cf`/control/oversized on inputs AND provider outputs + URL/image domain allowlist block; tenant isolation; PII/payment blocking & non-logging across **every** entry point; rate-limit `429`.

## 7. Failure Drills & Compound Resilience (Stage 3.5)
| Break | How (local/staging) | Expected |
|:---|:---|:---|
| Primary LLM | Invalid key / blocked host | Fallback answers; trace marks fallback; no 500 |
| All LLMs | Invalid all keys | Rule parse + template; degraded/verified; no 500 |
| Search/catalog | Invalid key / tiny timeout | Degraded banner; zero invented items; no 500 |
| Cache | Stop service | In-memory/direct fallback; no crash; no 500 |
| Database | Stop service | Clean error; `/readyz` unhealthy |
| **Compound cache outage (0% hit)** | Stop cache under multi-request flow | P95 budget AND cost ceiling hold, no cascade |
| **Retry storm / call amplification** | Force transient 5xx / 429 | Total calls (`client x provider x workflow`) & metering within ceiling, zero double-count |

Record: `status · user msg · fabricated (Y/N) · latency vs budget · calls & cost vs ceiling`.

## 8. Observability Drill Questions (Stage 4.4)
1. Requests & P95 last hour? 2. Full trace of `<id>`? 3. Today's LLM/provider spend vs cap & ledger health? 4. Did fallback run today & why? 5. Live end-to-end alert test: who is alerted, channel, minutes?

## 9. Soft-Launch Plan Template (Stage 5.1)
*(Early Internal Launch runs after Phase 0/1 per CONV §1; soft-launch expands externally.)*
| Stage | Audience | Duration | Exit criteria |
|:---|:---|:---|:---|
| Internal | Team + 5–10 friends | 1 week | 0 Blockers; spend within cap |
| Closed beta | 50–200 invitees, 1 market | 2 weeks | P95 met; degraded < 5%; 👍 OK |
| One market public | Public, 1 market | 1 week | Metrics stable 7 days |
| All markets | Public | — | Ongoing (`sdd-operate`) |

Daily watch (14 days): P95, error/degraded rate, spend/day vs cap, cache hit, fallback usage, 👎 -> evals.
