# launch-review: Detailed Checklists

Use these lists in each step. Adapt the project-specific examples to the project's `mission.md`, `tech.md`, and `system-design.md`. Don't add checks for features that don't exist; mark them N/A with a reason.

---

## 1. Security & Privacy Lens
- [ ] No secrets in tracked files or git history (scan with a secret scanner if available; otherwise grep for key patterns). `.env` files are git-ignored.
- [ ] Config loads secrets only from env or a secret manager (e.g. `INV-01`).
- [ ] Identity: session/tenant IDs are issued or verified server-side, never trusted raw from the client. Identity is enforced in tools/ports, not in prompts.
- [ ] Input guardrails: prompt injection (every supported language/dialect), PII/payment detection, control/bidi characters, length limits.
- [ ] Output guardrails: no unverified URLs/prices/facts, no system-prompt or secret leakage.
- [ ] Sensitive data is never logged (check log statements and trace payloads).
- [ ] Rate limits per client + daily quotas; behavior and message at the limit.
- [ ] CORS restricted to real origins; security headers set; outbound links `rel="noopener noreferrer"`.
- [ ] Dependency audit: `uvx pip-audit` (Python), `npm audit --omit=dev` (Node). Record critical/high findings.
- [ ] Infra: least-privilege IAM (no wildcard secret ARNs), no `0.0.0.0/0` to DB/cache/backend, containers run as non-root, CI token permissions minimal.

## 2. AI Quality & Safety Lens
- [ ] Every user-visible fact (price, rating, link, name) traces to a verified data source (e.g. `INV-05`).
- [ ] Bounded LLM usage per turn with `max_tokens` and timeouts (e.g. `INV-04`).
- [ ] Scope guardrail for out-of-scope requests, plus a documented "Never Say" list with an owner.
- [ ] Eval set covers each language/dialect, each market, traps (accessory, 1-review 5-star), ambiguity, out-of-scope, injection.
- [ ] Fallback model is evaluated on the same set as the primary.
- [ ] Prompts and scoring weights are versioned, and the versions appear in traces and cache keys.
- [ ] Rule-based/template fallback produces acceptable output when all LLMs fail.

## 3. Reliability, Performance & Cost Lens
- [ ] Timeouts fit inside the latency budget (sum of stage timeouts ≤ the P95 target, or a deadline budget is propagated).
- [ ] Circuit breakers or fast-fail so an outage doesn't make every request wait the full timeout.
- [ ] Retries bounded and only for idempotent/transient errors.
- [ ] Graceful degradation returns partial verified results with a status, never a 500 or invented data (e.g. `INV-08`).
- [ ] Caching: what is cached, key composition (language/market/version), TTL, invalidation, and personal data excluded.
- [ ] Single-flight / stampede protection for hot keys.
- [ ] Autoscaling min/max set; minimum ≥ 2 instances if the availability target requires it.
- [ ] Unit cost estimate vs target, and app-level spend cap.

## 4. Operations & Release Lens
- [ ] CI runs lint, types, tests, and evals on every PR; branch protection on main.
- [ ] Images built once and promoted with immutable tags; rollback = redeploy the previous tag.
- [ ] Separate liveness vs readiness probes; health endpoint doesn't leak secrets.
- [ ] Runbook covers deploy, rollback, secret rotation, scaling, incident first steps, and on-call contact.
- [ ] Traces include request ID, tier/model, cache hits, latency per stage, tokens, cost, degradation reason.
- [ ] Dashboard + alerts: latency, error/degraded rate, cache hit ratio, spend vs cap, provider health.
- [ ] Database backups enabled and one restore tested.
- [ ] Separate staging and production (keys, DBs, budgets).

## 5. Product, Legal & Docs Lens *(not legal advice; recommend local counsel)*
- [ ] Privacy policy: what is stored (sessions, IP-derived keys, logs), retention, purpose, contact. Check the applicable data-protection laws listed in PROFILE "Launch Review" for each target market (e.g. GDPR if EU users).
- [ ] Terms of use and a data-accuracy disclaimer (e.g. "prices may change; the store price is final").
- [ ] Cookie notice if cookies are set.
- [ ] Third-party data/API terms permit commercial use. Brand names are used without implying affiliation. Affiliate program rules if monetized.
- [ ] Feedback channel (in-product rating + contact).
- [ ] README/onboarding accurate; changelog up to date.

---

## 6. Functional Scenario Script Rules (Step 3)
Build 10–20 rows covering **at least**:
1. A happy path per market and per language/dialect.
2. Constraint handling (budget, brand, store filter).
3. Multi-turn follow-ups (refine, switch market, compare saved results).
4. Domain traps (e.g. accessory trap, rating trap).
5. Ambiguous input → clarification.
6. Garbage/empty input → polite error.
7. Out-of-scope request → polite refusal.
8. Every outbound link opens the correct live page with matching data **[H]**.
9. Mobile + RTL/LTR rendering **[H]**.

Row format: `# · scenario · exact input · expected · actual · pass/fail · evidence file`.

*Project-specific example rows* (inputs in each language/dialect, expected results, domain traps) come from PROFILE "Launch Review" → "Scenario examples". Generic shape: `<request in market language with brand + store>` → matching items from that store, in local currency. `<request with a budget>` → items within budget, no accessories. `<"something cheaper">` → cheaper set, same product. `<bare product name>` → the product, not its accessories. `<off-topic request>` → polite refusal.

## 7. Failure Drill Table (Step 6)
| Break | How (local/staging only) | Expected |
|:---|:---|:---|
| Primary LLM | Invalid primary key or blocked host | Fallback model answers; trace marks fallback |
| All LLMs | Invalid keys for all | Rule-based parse + template; still a result |
| Data/search provider | Invalid key or tiny timeout | Degraded status banner; zero invented items |
| Cache (e.g. Redis) | Stop service | In-memory fallback; no crash |
| Database | Stop service | Clear error status; health reports it |

Record: status code · user message · fabricated data (Y/N) · time to response vs budget.

## 8. Observability Drill Questions (Step 10)
1. Requests and P95 latency in the last hour?
2. Full trace of request ID `<id>`?
3. LLM spend today?
4. Did the fallback model run today, and why?
5. If the primary provider fails now, who is alerted, through which channel, and within how many minutes?

## 9. Soft-Launch Plan Template (Step 11)
| Stage | Audience | Duration | Exit criteria |
|:---|:---|:---|:---|
| Internal | Team + 5–10 friends | 1 week | No Blockers found; spend within cap |
| Closed beta | 50–200 invitees, one market | 2 weeks | P95 met; degraded < 5 %; 👍 ratio acceptable |
| One market public | Public, one market | 1 week | Metrics stable 7 days |
| All markets | Public | — | Ongoing monitoring |

Daily watch list (first 14 days): P95 latency, error/degraded rate, spend per day vs cap, cache hit ratio, fallback usage, 👎 samples → new eval cases.
