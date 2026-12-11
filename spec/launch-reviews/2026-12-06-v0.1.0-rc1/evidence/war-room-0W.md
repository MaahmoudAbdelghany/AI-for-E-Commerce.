# War Room 0.W — Launch Type Challenge (2026-12-06)

> **Unit**: 0.W (optional, [A] only — reading files and debating; no live calls).
> **Goal under debate**: The human chose **Full public launch (EG + SA + AE)** for RC `v0.1.0-rc1` @ `009f74b`. Is that the right launch type given real risk, cost, and readiness?
> **Inputs (from disk)**: `spec/mission.md`, `spec/tech.md`, `spec/system-design.md` (§6 checklist, §7 gaps G1–G12, §8 open questions), PROFILE "Launch Review", `infra/aws/RUNBOOK.md`, `infra/aws/apprunner-*.yaml`, `backend/src/commerce_ai/config/settings.py`, `backend/src/commerce_ai/api/schemas.py`, `frontend/src/**`.
> **Status of output**: Everything below is **hypotheses (H-xx)**, not findings. They become findings only when a later unit confirms them with evidence.

## Facts read from disk before the debate (agent, static grep at `009f74b`)

| # | Fact | Source |
|:---|:---|:---|
| K1 | `llm_timeout_seconds = 8.0`, `serper_timeout_seconds = 2.0` vs 3.0 s P95 target | `backend/src/commerce_ai/config/settings.py:196,206` |
| K2 | `session_id` is client-supplied (only length/control-char validated) | `backend/src/commerce_ai/api/schemas.py:42-62` |
| K3 | No `spend_cap`, `daily_quota`, or circuit-breaker symbol anywhere in `backend/src` | grep, empty result |
| K4 | No `out_of_scope` / scope guardrail symbol in `backend/src` | grep, empty result |
| K5 | No privacy-policy, terms, or cookie page/strings in `frontend/src` or `frontend/public` (only guardrail "privacy" labels) | grep `i18n.ts:386,388,544` |
| K6 | App Runner `minSize: 1`, `maxSize: 5` (backend + frontend) vs 99.9 % availability target needing ≥ 2 instances | `infra/aws/apprunner-backend.yaml:16-17` |
| K7 | `mission.md` and `tech.md` headers still say *"Draft (Pending Human Constitution Approval)"* | `spec/mission.md:3`, `spec/tech.md:3` |
| K8 | System-design self-assessment: checklist item 11 (load test + streaming) ❌; items 3,4,5,6,7,9,10,12,13 ⚠️; gaps G1, G2, G3, G5 rated **High** and not scheduled | `spec/system-design.md:281-317` |
| K9 | Live catalog comes from a third-party SERP API (Serper) pointed at Noon/Amazon domains | `spec/mission.md:35`, `spec/system-design.md` FR-2 |

---

## Transcript

**Members**: **Rami** (The Architect) · **Nadia** (The Devil's Advocate) · **Abu Khaled** (The Clueless User, a shopper in Riyadh) · **Dr. Layla Haddad** (Subject Matter Expert, summoned: *former head of launch & trust-and-safety for a MENA consumer marketplace, with experience in PDPL compliance and LLM product rollouts*) · **The Maestro** (silent).

**Dr. Layla:** Before anyone pitches, first principles. A "launch type" is a bet on three things: *how many strangers can hurt you* (abuse, cost), *how many strangers you can hurt* (wrong prices, privacy), and *how fast you can see and undo damage*. Full public in three countries maximises all three exposures at once. So the question is not "is the code good" — the four phases are merged and the offline tests pass — it's "are the guards in place for strangers at scale?"

**Rami:** My pitch: go full public in EG, SA and AE on day one. Rationale: the product is read-only — no checkout, no accounts, no payments (zero PCI). Prices come only from the catalog (INV-05), ranking is deterministic, guardrails cover injection, PII, cards, bidi. WAF caps 300 req / 5 min per IP and Redis caps 60 RPM. App Runner is capped at 5 instances, so compute can't run away. Launching in one market only wastes the multi-market work we already built.

**Nadia:** Fatal flaw number one: **there is no money ceiling on the expensive part.** Your caps protect *compute*, not *LLM and Serper spend*. K3 — there is no daily quota and no global spend cap in the code. 60 RPM per IP × a few hundred rotating IPs from a cheap proxy pool is tens of thousands of uncached Gemini + Serper calls per hour. AWS Budgets alerts at 50/80/100 % are *alerts*, not *brakes*, and they lag by hours. Full public means anyone on the internet can find your endpoint on day one.

**Rami:** WAF rate rules plus 60 RPM make that expensive for an attacker.

**Nadia:** Expensive for *you*. And the system-design doc agrees with me — G2 is rated **High** and isn't built. Fatal flaw number two: **sessions are client-chosen** (K2). If IDs leak in a screenshot, a shared link, or a predictable frontend generator, someone reads another shopper's history. For a stranger-facing public app in three PDPL jurisdictions, that's a privacy incident, not a bug.

**Abu Khaled:** I don't care about your sessions. I care that I type *"أبي جوال سامسونج تحت ١٥٠٠ ريال"* and wait. You said 3 seconds? K1 says your LLM timeout is **8 seconds**. If Gemini is slow on a Friday night, I stare at a spinner for 8 seconds, then maybe Groq, then maybe the rule parser. I'll close the tab after 4 and tell my cousins it's broken. Also — where does it tell me what you do with my messages? I don't see any privacy page (K5). In Saudi, apps that hide that look like scams.

**Rami:** The degraded path is honest — it shows a banner rather than inventing data.

**Abu Khaled:** Honest and slow is still slow. And if I ask it to write my son's homework essay, what happens? You have no scope guard (K4). It'll either try and fail weirdly, or the LLM will happily write it — on your bill.

**Dr. Layla:** Second-order effects, because this is where launches actually die:
1. **Legal first, not tech.** Egypt PDPL (151/2020), Saudi PDPL and UAE Decree-Law 45/2021 all expect a published privacy notice, a lawful basis, and in some cases data-residency or cross-border-transfer conditions. You store conversation text in a session DB and send it to Gemini (US) and Groq (US) and Langfuse. Full public with **no privacy notice and no terms** (K5) is the single fastest route to a regulator complaint or an app-store/ads rejection. That alone disqualifies "full public" today.
2. **Data-source terms.** K9 — live prices come from a SERP API scraping Google Shopping results for Noon and Amazon pages. At closed-beta scale nobody notices. At public scale, a brand-new site displaying Amazon/Noon prices and logos invites a takedown or trademark complaint, and the SERP provider's own ToS may restrict commercial redisplay. That's not an engineering fix; it's a business-terms check.
3. **Availability promise vs. reality.** K6 — `minSize: 1`. One instance, one AZ. The 99.9 % target is "proposed, confirm" in system design. A public launch implies an availability promise you can't keep.
4. **Reputational asymmetry.** A wrong price in a closed beta is a bug report. A wrong price in public across three markets is a screenshot on X with the Amazon logo next to your brand name.
5. **The constitution isn't even approved** (K7). Mission and tech are still marked Draft. Launching publicly against unapproved targets means nobody signed off on what "good enough" is.

**Rami:** Fine — then one market public. Egypt, Arabic-only, smallest bill.

**Nadia:** Rejected as the *first* step. One market reduces cost but not any of the fatal flaws: still no spend brake, still client sessions, still no privacy notice, still 8 s timeouts. A smaller audience doesn't make an unbounded-cost path bounded — it just makes it slower to hit. And Egypt PDPL applies to Egypt exactly as much.

**Rami:** Then I'll evolve the plan. **Closed beta, invite-only**, across all three markets but with a capped population — say 50–200 testers — with compensating controls that don't need new code: the frontend behind an access gate (App Runner/WAF IP allow-list or a basic-auth/invite token at the edge), **hard provider-side spend caps** set in the Gemini/Google Cloud and Serper consoles, a beta notice and a short privacy notice page. We use the beta to measure real P95, cache hit ratio, and unit cost — numbers we can't get from offline tests.

**Nadia:** Better, but I still reject "all three markets" in beta. Three markets triple your eval surface — Egyptian, Gulf, MSA, English — with zero live-model evidence yet. Steps 4.1 and 4.2 haven't run. Start beta where you can actually judge quality.

**Dr. Layla:** I'll disagree with Nadia on that one. Dialect coverage is exactly what a beta is for — and the testers are hand-picked, so the blast radius is small. The thing I'd insist on is different: **closed beta is only acceptable if the money brake exists outside the app**. Provider console caps (Google Cloud budget with quota limits, Serper plan limits / prepaid credits) are real brakes; AWS Budgets is not. And the access gate must be at the edge, not a hidden URL — "security by obscurity" lasts until the first tester shares the link in a WhatsApp group.

**Abu Khaled:** If I'm a beta tester, tell me it's a beta, tell me prices may be up to 30 minutes old, and give me a button to complain. Otherwise I'll assume your prices are wrong when Noon changes them.

**Nadia:** Last fatal flaw on the beta plan: **the review skill's verdict rules.** Under "Full public", any Blocker = NO-GO with no acceptance allowed. Based on K3 + K5 alone, the review is almost certain to end in NO-GO for full public. Under "Closed beta", the human may accept Blockers *with compensating controls, owner, and deadline*. So choosing full public now doesn't make the product more ready — it just guarantees a NO-GO at Step 11 and wastes the live-spend steps.

**Rami:** Then the review should still be run at full depth, but judged against closed beta, and the full-public bar becomes the **exit criterion** of the beta — i.e. Phase 5 hardening (G1, G2, G3, G5 at minimum) plus legal pages before going public.

**Dr. Layla:** Agreed, with one addition: don't let "closed beta" become permanent. Put a date and numeric exit criteria on it: 14 days, ≥ 90 % live eval pass on primary *and* fallback, 0 hallucinated prices in sampled outputs, P95 ≤ 3 s measured, unit cost ≤ $0.002 measured, privacy notice and terms published and reviewed by counsel, G1/G2/G3/G5 shipped.

**Nadia:** I accept that, as long as the human understands the hypotheses here are unproven until Step 1, Step 2 lenses and Steps 4–6 confirm them.

---

## The Maestro — Comprehensive Final Answer

### 1. Recommendation
**Change the launch type from "Full public" to "Closed beta (invite-only, all three markets, ≤ 200 testers)", and keep the review mode Full.** Treat "Full public" as the exit gate of the beta, not as today's target.

Why: the evidence already on disk (K3, K5, K2, K1, K6, K7) points to at least two likely Blockers for a public launch — an **unbounded LLM/search spend path** and **no published privacy notice/terms in three PDPL jurisdictions** — that cannot be accepted as risks under the Full-public rules. Choosing Full public now would make a NO-GO at Step 11 near-certain while still spending money on live Steps 3–7. Closed beta lets the review produce a real, conditional GO with explicit compensating controls, while collecting the live metrics (P95, cost, cache ratio, dialect quality) that offline tests can't give.

> The human decides. If you keep Full public, the review continues unchanged; expect NO-GO unless H-01 and H-02 are refuted.

### 2. Minimum compensating controls for a closed beta (no new app code needed)
| Control | Owner | Type |
|:---|:---|:---|
| Edge access gate (WAF IP allow-list or invite token / basic auth at the edge), not a secret URL | Human (infra) | [H] |
| Hard provider spend caps: Google Cloud budget + API quota limit for Gemini; Groq limit; Serper prepaid credits / plan cap | Human (consoles) | [H] |
| Short privacy notice + beta terms page linked from the UI (what is stored, which providers receive text, retention = `session_ttl_seconds` 24 h) | Human + counsel | [H] |
| Beta banner: "beta, prices may be up to 30 min old, purchases happen on Noon/Amazon" + feedback channel | Feature work | backlog |
| Approve `mission.md` / `tech.md` (remove Draft status) so targets are signed | Human | [H] |

### 3. Beta exit criteria → Full public (proposed)
14 days minimum · live eval ≥ 90 % on primary **and** fallback · 0 hallucinated prices/links in sampled outputs · measured P95 ≤ 3.0 s miss / ≤ 300 ms hit · measured unit cost ≤ $0.002 · G1, G2, G3, G5 shipped (Phase 5) · privacy notice + terms reviewed by local counsel · `minSize ≥ 2` if 99.9 % is confirmed · launch-review rerun in Re-check mode → GO.

### 4. New hypotheses (to confirm or refute in later units)
| ID | Hypothesis | Why it matters | Exact check |
|:---|:---|:---|:---|
| H-01 | No app-level daily quota or global LLM/search spend cap → unbounded cost path | Blocker for public launch (Step 8 rule) | Step 2.3 lens + Step 8: grep `backend/src` for quota/spend logic; read `api/` middleware; confirm provider console caps [H] |
| H-02 | No published privacy notice, terms, or cookie notice in the UI | Legal exposure in EG/SA/AE PDPL → Blocker | Step 2.5 lens: inspect `frontend/src/app/**` routes and footer; Step 3.3 [H] visual check |
| H-03 | Client-supplied `session_id` allows cross-session history reads if an ID leaks or is guessable | Privacy hole → likely Blocker | Step 2.1 lens (how the frontend generates IDs in `storage.ts`); Step 5.2 isolation probe |
| H-04 | 8 s LLM timeout + no circuit breaker → P95 > 3 s during primary-provider degradation | NFR miss → Major | Step 6.1 drill (time-to-response with primary LLM broken); Step 7.1 |
| H-05 | No scope guardrail → off-topic requests (essays, homework) consume LLM spend or produce off-brand output | Reputation + cost → Major | Step 3.2 scenario `اكتبلي مقال عن الفضاء`; Step 5.1 |
| H-06 | `minSize: 1` single instance cannot meet the proposed 99.9 % availability | NFR miss → Major (if 99.9 % confirmed) | Step 2.4 lens + human confirms availability target (system-design §8 Q1) |
| H-07 | Redisplaying Noon/Amazon prices via a SERP provider may conflict with provider ToS / marketplace brand terms at public scale | Legal/business → Blocker or Major | Step 2.5 lens + [H] read Serper ToS and Amazon/Noon brand usage terms |
| H-08 | `mission.md` / `tech.md` still Draft → launch targets not formally approved | Governance → Minor/Major | [H] human approves constitution or records why not |

### 5. Rejected and why
- **"Full public now"** — rejected: likely un-acceptable Blockers (H-01, H-02) make NO-GO near-certain under Full-public rules.
- **"One market public first"** — rejected as the *first* step: smaller audience does not bound cost, fix privacy, or add legal pages; it delays the same Blockers.
- **"Closed beta in Egypt only"** (Nadia) — rejected: dialect coverage across EG/Gulf is what the beta must measure; hand-picked testers keep blast radius small.
- **"Hidden URL as the beta gate"** — rejected: obscurity is not access control; the gate must be at the edge.
- **"AWS Budgets alerts as the cost brake"** — rejected: alerts lag and don't stop spend; provider-side caps are required.
