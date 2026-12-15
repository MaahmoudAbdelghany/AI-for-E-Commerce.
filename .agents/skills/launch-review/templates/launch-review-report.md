# Launch Review — <Project Name>

- **Date**: <YYYY-MM-DD>
- **Starting release candidate**: `<rc-tag>` @ `<commit-sha>`
- **Fix branch**: `launch-fix/<version>` · **Final release candidate**: `<new-rc-tag>` @ `<commit-sha>` (Step 11)
- **Launch type**: <Closed beta | Public (one market) | Full public>
- **Review mode**: <Full | Full, imported findings from <previous report> | Re-check of <previous report>>
- **Reviewer(s)**: <agent + human names>
- **Verdict**: <GO | GO (closed beta only) | NO-GO>

> Method: every unit runs Inspect → Agent fixes → Guided human fixes → Regression & architecture check → Summary (see `launch-review` SKILL "The Step Cycle"). No unit starts while an earlier unit has an open Blocker or Major.

---

## 1. Scorecard

Legend: ✅ Pass · ⚠️ Pass with deferred Minors · ❌ Fail · ⏭️ Not run (reason required) · N/A (justification required)

| Step | Area | Executor | Inspected commit | Found (B/M/m) | Fixed | Deferred | Regression | Result | Evidence |
|:---|:---|:---|:---|:---|:---|:---|:---|:---|:---|
| 0 | Preconditions & fix branch | A | | | | | — | | `evidence/00-preconditions.md` |
| 1 | Automated quality gates | A | | | | | | | `evidence/01-gates.log` |
| 2 | Static review lenses (2.1–2.5) | A | | | | | | | §3 |
| 3 | Functional scenario script | A+/H | | | | | | | `evidence/03-scenarios.md` |
| 4 | AI quality on live primary + fallback | A+ | | | | | | | `evidence/04-live-evals.log` |
| 5 | Security probes | A+ | | | | | | | `evidence/05-security.md` |
| 6 | Failure drills | A+ | | | | | | | `evidence/06-failure-drills.md` |
| 7 | Performance & load | A+/H | | | | | | | `evidence/07-perf.md` |
| 8 | Cost review & money guards | A/H | | | | | | | `evidence/08-cost.md` |
| 9 | Staging rehearsal (deploy, rollback, rotation) | H | | | | | | | `evidence/09-staging.md` |
| 10 | Observability & alerting drill | H/A | | | | | | | `evidence/10-observability.md` |
| 11 | New RC + final whole-project regression | A/A+ | | | | | | | `evidence/11-final-regression.log` |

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

| ID | Severity | Step / Lens | Area / file:line | Finding | Root cause | Executor | Fix commit(s) | Gap ID | Status |
|:---|:---|:---|:---|:---|:---|:---|:---|:---|:---|
| F-01 | Blocker / Major / Minor | | | | | A / A! / H | | G? | Open (imported) / Open / Fixed / Deferred / Accepted / Invalid |

Full issue cards (problem, root cause, solutions, chosen fix, regression evidence) live in `evidence/issues/<ID>.md` (template: `problem-solving/templates/issue-card.md`).

## 4. Fix Log

| Unit | Issue(s) | Commit | What changed (plain language) | Per-fix test | Regression level 2 | Architecture check |
|:---|:---|:---|:---|:---|:---|:---|

## 5. Deferred Items & Accepted Risks

| Finding | Severity | Why deferred / accepted | Compensating control | Blocks later unit? | Owner | Deadline | Approved by |
|:---|:---|:---|:---|:---|:---|:---|:---|

## 6. Pending Human Items

- [ ] <[H] check or guided fix not yet confirmed>

## 7. Soft-Launch Plan

| Stage | Audience | Duration | Exit criteria |
|:---|:---|:---|:---|
| Internal | | | |
| Closed beta | | | |
| One market public | | | |
| All markets | | | |

**Daily watch list (first 14 days)**: <metrics + alert thresholds>

## 8. Step Summaries

One short entry per closed unit (what we checked · what we found · what we fixed and how · what was deferred and why · regression & architecture result · live cost · next unit).

### <unit> — <date>
- 

## 9. Decision Record

- **Decision**: <GO / GO (closed beta) / NO-GO>
- **Decided by**: <name> on <date>
- **Next actions**: <merge of launch-fix branch, release tag, deferred items, re-check date>
