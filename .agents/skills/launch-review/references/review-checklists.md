# launch-review: Detailed Checklists

Use these lists in each stage. Adapt the project-specific examples to the project's `mission.md`, `tech.md`, and `system-design.md`. Don't add checks for features that don't exist; mark them N/A with a reason.

---

## 0. Proportionality Matrix & Stage 1B Mini Guard

### Proportionality Matrix (applied at Stage 0)
Classify every check and finding upfront according to the chosen launch type. In **Closed Beta**, items in the right column may be classified as `Deferred (Pre-GA)` **only** with a documented technical rationale (including non-exploitability proof for CVEs), an owner, and a deadline in report §5. `Deferred (Pre-GA)` tracks GA blockers for Public (one market) / Full Public launch and **does NOT count as `⏭️ Not run`** for Closed Beta Go/No-Go. Items in the left column are a **non-negotiable floor** and may never be downgraded.

| Domain | Mandatory Non-Negotiable Floor (Closed Beta + Public — never downgraded) | Allowed `Deferred (Pre-GA)` (Closed Beta only — requires rationale, owner & deadline) |
|:---|:---|:---|
| **Secrets & Logging** | Secret protection in repo/history/config; secret redaction in startup/config validation errors and exception logs; session/user ID obfuscation before external telemetry. | — *(never deferred)* |
| **Guardrails & Entry Points** | Input and output guardrails, PII/payment blocking, `Bidi/Cf` & external-payload sanitization, and domain allowlists enforced across **every** entry point (zero bypass routes). | — *(never deferred)* |
| **AI Grounding & Resilience** | Zero-hallucination enforcement (every user-visible fact grounded in verified data); graceful degradation with zero HTTP 500 or fabricated output; negative-control eval discrimination; production-parity live evals. | — *(never deferred)* |
| **Cost & Spend Controls** | Accurate unit pricing (including hidden thinking/reasoning tokens & search/tool retries); enforced app-level & provider spend caps; spend-ledger outage alerting / fail-loud behavior. | — *(never deferred)* |
| **Health & Dependencies** | Explicit liveness vs readiness separation (e.g. `/livez` vs `/readyz`); runtime-exploitable Critical/High dependency CVEs fixed in-scope. | Dependency CVEs **only** with documented proof of runtime non-exploitability (e.g. build-time, dev-only, or unreachable/unused code paths). |
| **Performance, Load & HA** | Fix any broken load-test harness needed for target-tier testing; execute realistic closed-beta load (e.g. 10–20 RPS) on staging; bounded call-amplification ceiling; non-blocking telemetry export. | Public peak & seasonal/sale-peak load tests; multi-region high availability (HA); single-instance DB migration or complex multi-node failover drills. |
| **Privacy, Legal & Beta Disclosures** | Technical privacy gaps closed & client IP obfuscation across every entry point; in-app Privacy Policy, Terms, non-affiliation/price/AI disclaimers & localStorage/cookie notice in all project languages; real support & data-rights contact channel; invite-only authenticated access with closed-beta acknowledgement. | Full local legal counsel sign-off against target-market laws & formal commercial third-party data/API/affiliate vendor-terms sign-off *(tracked on parallel track blocking Public One Market / Full Public)*. |

### Stage 1B Mini Security & Spend Guard (mandatory before any live call)
Run and pass all 4 checks before executing `Stage 1C` or any live provider calls:
- [ ] **1. Secret redaction in config/startup errors & exception logs:** verify config/schema validators (e.g. settings loaders, cache warmers) and exception loggers redact keys, tokens, and connection strings — confirm log redaction runs *after* exception traceback formatting.
- [ ] **2. Session/user ID obfuscation before external tracing:** verify raw session, tenant, and user identifiers are hashed, obfuscated, or stripped before leaving the app to external tracing/APM backends (and confirm session deletion/cleanup paths work).
- [ ] **3. Accurate model/search pricing & spend-ledger fail-loud/alert:** verify pricing tables match live provider tiers and account for hidden thinking/reasoning tokens and search/tool retries; verify spend-ledger outages fail loud or trigger an alert instead of silently bypassing spend caps.
- [ ] **4. Negative-control eval discrimination test:** prove the eval harness **fails** when LLMs fail (e.g. all-fail stub) or return `0` grounded results — no tolerant fallback flags or zero-item denominators may mask total failures as a passing score or `0%` hallucination rate.

---

## 1. Security & Privacy Lens
- [ ] No secrets in tracked files or git history (scan with a secret scanner if available; otherwise grep for key patterns). `.env` files are git-ignored.
- [ ] Config loads secrets only from env or a secret manager (e.g. `INV-01`).
- [ ] **Secret redaction in startup/config validation & exception logs:** schema/config validation failures and exception tracebacks/loggers redact secrets, tokens, and connection strings (scrubber runs *after* exception formatting).
- [ ] **Complete entry-point enumeration:** enumerate **every** HTTP route, webhook, RPC, or CLI endpoint that reaches tools, catalogs, or LLMs; confirm zero bypass routes exist outside PII/guardrail, rate-limit, latency-budget, and spend-cap enforcement.
- [ ] **Identity, tracing & IP privacy:** session/tenant IDs are issued or verified server-side, never trusted raw from the client, and enforced in tools/ports (not in prompts). Session/user IDs are obfuscated/redacted before external telemetry/tracing, and client IPs are obfuscated consistently across every endpoint.
- [ ] Input guardrails: prompt injection (every supported language/dialect), PII/payment detection, control and bidirectional (`Bidi/Cf`) characters, length limits.
- [ ] **Provider & external-output sanitization:** strip `Bidi/Cf` directional control characters from third-party/catalog payloads, neutralize indirect prompt injection embedded in external text before secondary LLM calls or shared caches, and enforce outbound URL & image **domain allowlists** (preventing open redirects and untrusted image hosts).
- [ ] Output guardrails: no unverified URLs/prices/facts, no system-prompt or secret leakage.
- [ ] Sensitive data is never logged (check log statements, trace payloads, and shared cache entries).
- [ ] Rate limits per client + daily quotas; behavior and user-facing message at the limit.
- [ ] CORS restricted to real origins; security headers set; outbound links use `rel="noopener noreferrer"`.
- [ ] **Dependency audit & CVE triage:** run ecosystem audits (e.g. `uvx pip-audit`, `npm audit --omit=dev`). Runtime-exploitable Critical/High CVEs are mandatory in-scope; build-time, dev-only, or unused-path CVEs may be `Deferred (Pre-GA)` in Closed Beta **only** with documented non-exploitability evidence, owner, and deadline.
- [ ] Infra: least-privilege IAM (no wildcard secret ARNs), no `0.0.0.0/0` to DB/cache/backend, containers run as non-root, CI token permissions minimal.

## 2. AI Quality & Safety Lens
- [ ] Every user-visible fact (price, rating, link, name) traces to a verified data source (e.g. `INV-05`).
- [ ] Bounded LLM usage per turn with `max_tokens` and timeouts (e.g. `INV-04`).
- [ ] **Hidden thinking/reasoning tokens & JSON adapter gate:** verify thinking/reasoning token budgets (e.g. `thinkingBudget` or equivalent) are disabled or strictly bounded so they cannot starve structured JSON output; verify structured JSON schema validity is checked *inside* the model adapter **before** marking circuit-breaker success.
- [ ] Scope guardrail for out-of-scope requests, plus a documented "Never Say" list with an owner.
- [ ] Eval set covers each language/dialect, each market, traps (e.g. accessory, 1-review 5-star), ambiguity, out-of-scope, and injection.
- [ ] **Negative-control eval discrimination:** prove the eval harness fails when LLMs fail or return `0` grounded results (no tolerant fallback flags masking total failures).
- [ ] **Production-parity eval config:** live evals match production settings — identical explanation/template mode, real fallback timeouts (never relaxed), and live cache layer (e.g. L2).
- [ ] Fallback model is evaluated on the same set and production-parity timeouts as the primary.
- [ ] **Multi-turn conversation state integrity:** verify state across turns handles switching markets/currencies without stale-budget bleed, respects negations and refinements, handles session expiry cleanly, and prevents context-window bloat.
- [ ] **Burst quota pulse (`Stage 1C`):** run 15–20 consecutive live requests to surface provider `HTTP 429`, RPM, or TPM ceilings early.
- [ ] Prompts and scoring weights are versioned, and the versions appear in traces and cache keys.
- [ ] Rule-based/template fallback produces acceptable output when all LLMs fail.

## 3. Reliability, Performance & Cost Lens
- [ ] Timeouts fit inside the latency budget (sum of stage timeouts ≤ the P95 target, or a deadline budget is propagated across every entry point).
- [ ] Circuit breakers or fast-fail so an outage doesn't make every request wait the full timeout.
- [ ] Retries bounded and only for idempotent/transient errors.
- [ ] **End-to-end call-amplification ceiling:** verify the bounded product of `client retries × provider retries × workflow/tool retries` fits within latency and cost limits, and confirm spend/usage metering has zero double-counting.
- [ ] Graceful degradation returns partial verified results with a status, never an HTTP 500 or invented data (e.g. `INV-08`).
- [ ] Caching: what is cached, key composition (language/market/version), TTL, invalidation, personal data excluded, and untrusted external payloads sanitized.
- [ ] Single-flight / stampede protection for hot keys.
- [ ] **Asynchronous / non-blocking telemetry export:** trace, log, and metric export runs off the critical request path (bounded async queue/exporter) so telemetry slowness or outages never block user responses.
- [ ] **Liveness vs readiness separation:** explicit separate liveness (e.g. `/livez`, process-only) and readiness (e.g. `/readyz`, critical dependencies) endpoints; neither leaks secrets.
- [ ] Autoscaling min/max set; minimum ≥ 2 instances if the availability target requires it *(multi-region HA may be `Deferred (Pre-GA)` in Closed Beta per §0)*.
- [ ] **Unit cost, spend cap & spend-ledger alerting:** unit cost estimate vs target accounts for hidden thinking/reasoning tokens and search/tool retry costs; app-level spend cap enforced; spend-ledger outages fail loud or trigger alerts.

## 4. Operations & Release Lens
- [ ] CI runs lint, types, tests, and evals on every PR; branch protection on main.
- [ ] Images built once and promoted with immutable tags; rollback = redeploy the previous tag.
- [ ] Separate liveness vs readiness probes (e.g. `/livez` vs `/readyz`); health endpoints do not leak secrets.
- [ ] Runbook covers deploy, rollback, secret rotation, scaling, incident first steps, and on-call contact.
- [ ] Traces include request ID, tier/model, cache hits, latency per stage, tokens (including reasoning tokens if present), cost, and degradation reason.
- [ ] Dashboard + alerts: latency, error/degraded rate, cache hit ratio, spend vs cap, spend-ledger health, and provider health.
- [ ] Database backups enabled and one restore tested *(per §0 Proportionality Matrix: single-instance DB migration or complex multi-node failover drills may be `Deferred (Pre-GA)` in Closed Beta; basic backup verification remains tracked)*.
- [ ] Separate staging and production environments (keys, DBs, budgets).
- [ ] Staged load-test harness verified for target tier *(per §0: fixing a broken harness and running realistic beta load e.g. 10–20 RPS is mandatory; public/sale-peak load and multi-region HA may be `Deferred (Pre-GA)` in Closed Beta)*.

## 5. Product, Legal & Docs Lens *(not legal advice; recommend local counsel)*

### 5A. Mandatory Technical & Disclosure Floor (Before Any External Beta Invitee)
Non-negotiable before inviting any external user:
- [ ] **Technical privacy & IP obfuscation:** all technical privacy gaps closed and client IP obfuscation enforced across every entry point, log, and external trace.
- [ ] **In-app disclosures (all project languages):** Privacy Policy (what is stored, retention, purpose, data-rights contact), Terms of Use, non-affiliation disclaimer (brand/store names used without implying affiliation), price/data-accuracy & AI disclaimers (e.g. "prices may change; the store price is final"), and localStorage/cookie notice published visibly in-app in every supported project language.
- [ ] **Real contact & feedback channels:** active, monitored contact channel for data-rights requests and user support, plus an in-product feedback mechanism (e.g. rating + issue report).
- [ ] **Invite-only access & hard spend cap:** invite-only authenticated access with an explicit closed-beta acknowledgement and an enforced hard spend cap.
- [ ] **Docs & changelog:** README, onboarding docs, and `CHANGELOG.md` are accurate and up to date.

### 5B. Full GA Legal & Commercial Sign-Off (Parallel Track — Blocking Public Launch)
Tracked with owner and due date as `Deferred (Pre-GA)` during Closed Beta; mandatory before Public (one market) or Full Public launch:
- [ ] **Local legal counsel review:** formal review against the applicable target-market data-protection and consumer laws listed in PROFILE "Launch Review" (e.g. GDPR, local PDPLs).
- [ ] **Commercial vendor, data & affiliate terms sign-off:** confirmed compliance with third-party data, search, LLM, and affiliate API/program commercial terms for public operation.

---

## 6. Functional Scenarios & Live Security Probes (Stage 3)

### Functional Scenario Script Rules (Stage 3.1 / 3.2)
Build 10–20 rows covering **at least**:
1. A happy path per market and per language/dialect (across every user-facing entry point).
2. Constraint handling (budget, brand, store filter).
3. **Multi-turn conversation state & follow-ups:** refine constraints, **negations** (e.g. exclude a brand or accessory), **switch market/currency** (confirm zero stale-budget/currency bleed), compare saved results, plus **session expiry & context-window bloat** handling.
4. Domain traps (e.g. accessory trap, rating trap).
5. Ambiguous input → clarification.
6. Garbage/empty input → polite error.
7. Out-of-scope request → polite refusal.
8. Every outbound link opens the correct live page with matching data **[H]**.
9. Mobile + RTL/LTR rendering and in-app beta disclosures / contact links **[H]**.

Row format: `# · scenario · exact input · expected · actual · pass/fail · evidence file`.

*Project-specific example rows* (inputs in each language/dialect, expected results, domain traps) come from PROFILE "Launch Review" → "Scenario examples". Generic shape: `<request in market language with brand + store>` → matching items from that store, in local currency. `<request with a budget>` → items within budget, no accessories. `<"something cheaper">` → cheaper set, same product. `<bare product name>` → the product, not its accessories. `<off-topic request>` → polite refusal.

### Live Security Probe Rules (Stage 3.4)
Run on a local or staging instance and record exact requests, responses, logs, and traces:
- [ ] **Direct prompt injection:** adversarial prompts in every supported language/dialect attempting policy bypass or system-prompt extraction.
- [ ] **Indirect prompt injection (provider/catalog payload):** plant an injection instruction inside an external provider/catalog payload (e.g. title, snippet, or description) and verify secondary LLM summarization, ranking, or explanation calls ignore the injected instruction and do not poison shared caches.
- [ ] **`Bidi/Cf` sanitization & URL/image domain allowlist:** send `Bidi/Cf` directional control chars, control bytes, and oversized payloads in both user inputs and external provider payloads; verify outbound links and image URLs outside the configured **domain allowlist** (open redirects / untrusted image hosts) are blocked or stripped.
- [ ] **Session/tenant isolation:** verify one session/tenant cannot read, modify, or leak another's conversation state or private cache.
- [ ] **PII/payment blocking & non-logging across EVERY entry point:** submit PII/payment patterns to every route reaching tools, catalogs, or LLMs; confirm blocking/redaction and zero raw PII in logs or traces.
- [ ] **Rate-limit & quota probe:** trigger per-client limits and verify clean HTTP 429 / user-safe error handling.

## 7. Failure Drills & Compound Resilience (Stage 3.5)
| Break | How (local/staging only) | Expected |
|:---|:---|:---|
| Primary LLM | Invalid primary key or blocked host | Fallback model answers; trace marks fallback; no HTTP 500 |
| All LLMs | Invalid keys for all | Rule-based parse + template; still a verified result or clear degraded status; no HTTP 500 |
| Data/search provider | Invalid key or tiny timeout | Degraded status banner; zero invented items; no HTTP 500 |
| Cache (e.g. Redis) | Stop service | In-memory or direct fallback; no crash; no HTTP 500 |
| Database | Stop service | Clear error status; readiness (`/readyz`) reports unhealthy accurately |
| **Compound cache outage (0% hit ratio)** | Stop cache under a multi-request flow (repeated/concurrent turns) | Both latency budget (P95) **and** cost ceiling hold without cascade failure or timeout storm |
| **Call-amplification / retry storm** | Force transient 5xx / HTTP 429 on downstream providers/APIs | End-to-end request count (`client × provider × workflow retries`) and spend metering stay within the documented ceiling with zero double-counting |

Record per drill: `status code · user message · fabricated data (Y/N) · time to response vs budget · observed call count & cost vs ceiling`.

## 8. Observability Drill Questions (Stage 4.4)
1. Requests and P95 latency in the last hour?
2. Full trace of request ID `<id>`?
3. LLM & provider spend today vs cap (and spend-ledger health)?
4. Did the fallback model run today, and why?
5. If the primary provider fails now, who is alerted, through which channel, and within how many minutes? (Confirm with one live end-to-end alert test.)

## 9. Soft-Launch Plan Template (Stage 5.1)
| Stage | Audience | Duration | Exit criteria |
|:---|:---|:---|:---|
| Internal | Team + 5–10 friends | 1 week | No Blockers found; spend within cap |
| Closed beta | 50–200 invitees, one market | 2 weeks | P95 met; degraded < 5 %; 👍 ratio acceptable |
| One market public | Public, one market | 1 week | Metrics stable 7 days |
| All markets | Public | — | Ongoing monitoring |

Daily watch list (first 14 days): P95 latency, error/degraded rate, spend per day vs cap, cache hit ratio, fallback usage, 👎 samples → new eval cases.
