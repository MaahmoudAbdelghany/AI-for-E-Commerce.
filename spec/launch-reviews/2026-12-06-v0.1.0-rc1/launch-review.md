# Launch Review — AI for E-Commerce

- **Date**: 2026-12-06
- **Release candidate**: `v0.1.0-rc1` (annotated, local only — not pushed) @ `009f74b4801aa8733470e1b114ce6d86b6613987`
- **Launch type**: Closed beta — invite-only, Egypt `EG` + Saudi Arabia `SA` + UAE `AE`, ≤ 200 testers (changed from Full public on 2026-12-06 by the project owner after war room 0.W). Full public is the **beta exit gate**, not today's target.
- **Review mode**: Full (no previous report under `spec/launch-reviews/`)
- **Reviewer(s)**: Antigravity agent + project owner
- **Verdict**: _pending_

> Every check in this report refers to commit `009f74b` exactly. Closed beta ⇒ "GO (closed beta only)" is possible with 0 Blockers *except* those the human explicitly accepts as beta risks with compensating controls, owner, and deadline (§4). Any unaccepted Blocker, any ⏭️ in Steps 1/4/5/6, or a failing automated gate ⇒ NO-GO (Step 11). Review depth stays **Full**.

**Inputs read**: `spec/mission.md`, `spec/tech.md`, `spec/sdd-profile.md` (incl. "Launch Review" section), `spec/system-design.md`, `spec/architecture.md`, `spec/roadmap.md`, `infra/aws/RUNBOOK.md`, `.github/workflows/ci.yml`, `CHANGELOG.md`. Missing inputs: none.

---

## 1. Scorecard

Legend: ✅ Pass · ⚠️ Pass with findings · ❌ Fail · ⏭️ Not run (reason required) · N/A (justification required)

| Step | Area | Executor | Result | Evidence |
|:---|:---|:---|:---|:---|
| 0.W | War room: launch type (optional) | A | ✅ Run — 8 hypotheses (H-01…H-08), recommends Closed beta → **adopted by owner** | `evidence/war-room-0W.md` |
| 0 | Preconditions (clean tree, RC tag, CI green) | A/H | ✅ Clean tree ✅ · RC tag ✅ · CI green on `009f74b` ✅ (confirmed by owner [H], 2026-12-06) | `evidence/00-preconditions.md` |
| 1 | Automated quality gates | A | | `evidence/01-gates.log` |
| 2 | Static review lenses (5) | A | | §3 |
| 3 | Functional scenario script | A+/H | | `evidence/03-scenarios.md` |
| 4 | AI quality on live primary + fallback | A+ | | `evidence/04-live-evals.log` |
| 5 | Security probes | A+ | | `evidence/05-security.md` |
| 6 | Failure drills | A+ | | `evidence/06-failure-drills.md` |
| 7 | Performance & load | A+/H | | `evidence/07-perf.md` |
| 8 | Cost review & money guards | A/H | | `evidence/08-cost.md` |
| 9 | Staging rehearsal (deploy, rollback, rotation) | H | | `evidence/09-staging.md` |
| 10 | Observability & alerting drill | H/A | | `evidence/10-observability.md` |

## 2. Targets vs Measured

| Target (source) | Threshold | Measured | Status |
|:---|:---|:---|:---|
| P95 latency, cache miss (`mission.md`) | ≤ 3.0 s | | |
| P95 latency, cache hit (`mission.md`) | ≤ 300 ms | | |
| Unit cost per uncached request (`mission.md`) | ≤ $0.002 | | |
| Relevance / eval pass rate (`mission.md`) | ≥ 90 % | | |
| Hallucinated facts (`mission.md`) | 0 % | | |
| Availability target (`system-design.md`) | 99.9 % monthly (proposed, unconfirmed) | | |

## 3. Findings

| ID | Severity | Step / Lens | Area / file:line | Finding | Evidence | Suggested fix | Gap ID | Status |
|:---|:---|:---|:---|:---|:---|:---|:---|:---|

### 3.1 War-Room Hypotheses (optional units 0.W, 3.W, 5.W, 8.W, 11.W, 12.W)

Hypotheses are not findings. Promote one to §3 only after real evidence confirms it.

| ID | Unit | Hypothesis | Check to confirm/refute | Result | Promoted to |
|:---|:---|:---|:---|:---|:---|
| H-01 | 0.W | No app-level daily quota or global LLM/search spend cap → unbounded cost path | Step 2.3 + Step 8 (code + provider console caps [H]) | Open | — |
| H-02 | 0.W | No published privacy notice, terms, or cookie notice in the UI (EG/SA/AE PDPL) | Step 2.5 + Step 3.3 [H] | Open | — |
| H-03 | 0.W | Client-supplied `session_id` allows cross-session history reads | Step 2.1 + Step 5.2 | Open | — |
| H-04 | 0.W | 8 s LLM timeout + no circuit breaker → P95 > 3 s when primary degrades | Step 6.1 + Step 7.1 | Open | — |
| H-05 | 0.W | No scope guardrail → off-topic requests consume spend / off-brand output | Step 3.2 + Step 5.1 | Open | — |
| H-06 | 0.W | App Runner `minSize: 1` cannot meet proposed 99.9 % availability | Step 2.4 + [H] confirm availability target | Open | — |
| H-07 | 0.W | SERP-based redisplay of Noon/Amazon prices may conflict with provider ToS / brand terms at public scale | Step 2.5 + [H] ToS read | Open | — |
| H-08 | 0.W | `mission.md` / `tech.md` still Draft → launch targets not formally approved | [H] constitution approval | Open | — |

War-room 0.W recommendation — **adopted 2026-12-06 by the project owner**: launch type is now **Closed beta (invite-only, EG/SA/AE, ≤ 200 testers)** with edge access gate, provider-side spend caps, and privacy/beta notice; Full public is the beta exit gate (§6). Dialogue: `evidence/war-room-0W.md`.

## 4. Accepted Risks (closed beta only)

Launch type is Closed beta, so the human may accept Blockers as beta risks at Step 11 **only** with a compensating control, owner, deadline, and explicit approval. No risk is accepted yet. Candidate compensating controls (from war room 0.W, no new app code needed):

| Compensating control | Owner | Type | Status |
|:---|:---|:---|:---|
| Edge access gate (WAF IP allow-list or invite token / basic auth at the edge), not a secret URL | Human (infra) | [H] | Pending |
| Hard provider spend caps: Google Cloud budget + Gemini API quota limit; Groq limit; Serper prepaid credits / plan cap | Human (consoles) | [H] | Pending |
| Short privacy notice + beta terms page linked from the UI (stored data, receiving providers, 24 h retention) | Human + counsel | [H] | Pending |
| Beta banner (beta status, prices up to 30 min old, purchase happens on Noon/Amazon) + feedback channel | Feature work | backlog | Pending |
| Approve `mission.md` / `tech.md` (remove Draft status) | Human | [H] | Pending |

| Finding | Why accepted | Compensating control | Owner | Deadline | Approved by |
|:---|:---|:---|:---|:---|:---|

## 5. Pending Human Items

- [x] [H] Confirm the latest GitHub Actions CI run on `009f74b` (`main`) is green — **confirmed green by the project owner on 2026-12-06** (agent could not verify: private repo, API 404, no `gh` CLI).
- [ ] [H] Set up the closed-beta compensating controls in §4 (edge gate, provider spend caps, privacy/beta notice) before any tester is invited.

## 6. Soft-Launch Plan

| Stage | Audience | Duration | Exit criteria |
|:---|:---|:---|:---|
| Internal | Project owner + team | ≥ 2 days | Scenario script passes on staging; §4 controls live |
| Closed beta | Invite-only, EG/SA/AE, ≤ 200 testers | ≥ 14 days | **Exit gate (proposed):** live eval ≥ 90 % on primary **and** fallback · 0 hallucinated prices/links in sampled outputs · measured P95 ≤ 3.0 s miss / ≤ 300 ms hit · measured unit cost ≤ $0.002 · G1, G2, G3, G5 shipped (Phase 5) · privacy notice + terms reviewed by local counsel · `minSize ≥ 2` if 99.9 % confirmed · launch-review rerun in Re-check mode → GO for public |
| One market public | _to be decided at beta exit_ | | |
| All markets | _to be decided at beta exit_ | | |

**Daily watch list (first 14 days)**: _to be filled at Step 11_

## 7. Decision Record

- **Decision**: _pending_
- **Decided by**: _pending_
- **Next actions**: _pending_
