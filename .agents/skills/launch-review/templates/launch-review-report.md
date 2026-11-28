# Launch Review — <Project Name>

- **Date**: <YYYY-MM-DD>
- **Release candidate**: `<rc-tag>` @ `<commit-sha>`
- **Launch type**: <Closed beta | Public (one market) | Full public>
- **Review mode**: <Full | Re-check of <previous report>>
- **Reviewer(s)**: <agent + human names>
- **Verdict**: <GO | GO (closed beta only) | NO-GO>

---

## 1. Scorecard

Legend: ✅ Pass · ⚠️ Pass with findings · ❌ Fail · ⏭️ Not run (reason required) · N/A (justification required)

| Step | Area | Executor | Result | Evidence |
|:---|:---|:---|:---|:---|
| 0 | Preconditions (clean tree, RC tag, CI green) | A | | |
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
| P95 latency, cache miss (`mission.md`) | | | |
| P95 latency, cache hit (`mission.md`) | | | |
| Unit cost per uncached request (`mission.md`) | | | |
| Relevance / eval pass rate (`mission.md`) | | | |
| Hallucinated facts (`mission.md`) | 0 % | | |
| Availability target (`system-design.md`) | | | |

## 3. Findings

| ID | Severity | Step / Lens | Area / file:line | Finding | Evidence | Suggested fix | Gap ID | Status |
|:---|:---|:---|:---|:---|:---|:---|:---|:---|
| F-01 | Blocker / Major / Minor | | | | | | G? | Open / Accepted / Fixed |

### 3.1 War-Room Hypotheses (optional units 0.W, 3.W, 5.W, 8.W, 11.W, 12.W)

Hypotheses are not findings. Promote one to §3 only after real evidence confirms it.

| ID | Unit | Hypothesis | Check to confirm/refute | Result | Promoted to |
|:---|:---|:---|:---|:---|:---|
| H-01 | | | | Open / Confirmed / Refuted | F-?? / — |

## 4. Accepted Risks (closed beta only)

| Finding | Why accepted | Compensating control | Owner | Deadline | Approved by |
|:---|:---|:---|:---|:---|:---|

## 5. Pending Human Items

- [ ] <[H] check not yet confirmed>

## 6. Soft-Launch Plan

| Stage | Audience | Duration | Exit criteria |
|:---|:---|:---|:---|
| Internal | | | |
| Closed beta | | | |
| One market public | | | |
| All markets | | | |

**Daily watch list (first 14 days)**: <metrics + alert thresholds>

## 7. Decision Record

- **Decision**: <GO / GO (closed beta) / NO-GO>
- **Decided by**: <name> on <date>
- **Next actions**: <specs/backlog items created, re-check date, release tag>
