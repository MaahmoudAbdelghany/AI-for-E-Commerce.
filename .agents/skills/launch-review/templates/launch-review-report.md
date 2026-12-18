# Launch Review — <Project Name>

- **Date**: <YYYY-MM-DD> · **Risk Tier**: <Lightweight | Standard | Critical>
- **Start RC**: `<rc-tag>` @ `<sha>` · **Fix branch**: `launch-fix/<version>` · **Final RC**: `<new-rc-tag>` @ `<sha>`
- **Launch**: <Closed beta | Public (one market) | Full public> · **Mode**: <Full | Imported | Re-check>
- **Wallet**: `$<cap>` (`LIVE_EVAL_MAX_COST_USD`) · **Spent**: `$<actual>` · **Wrapup**: <Done | Postponed: <why>>
- **Reviewers**: <agent + human> · **Verdict**: <GO | GO (closed beta only) | NO-GO>

> 6-stage gate (`0`–`5`) under CONV §6 Risk-Based Rigor (`spec/deferrals.md` human-approved Minors within cap; `§5B` `Legal/Commercial Track [H]`), `1B`->`1C`, lenses (`2.1`–`2.5` + Cross-Family Reviewer) in waves (`<=10`), continuous `[A]` via `problem-solving` + `sdd-validation`, live drills, scoped Stage 4, consolidated `evidence/walkthrough-ar.md`.

## 1. Scorecard
✅ Pass · ⚠️ Pass w/ `Deferred (human-approved)` / `Legal/Commercial Track [H]` · ❌ Fail · ⏭️ Not run (NO-GO if mandatory) · N/A (scope/tech)

| Stage | Area | Exec | SHA | B/M/m | Fixed | Def./Legal | Regr. | Result | Evidence |
|:---|:---|:---|:---|:---|:---|:---|:---|:---|:---|
| 0 | Scope, Matrix, Wallet, Precond. | A/H | | | | | — | | `evidence/00-preconditions.md` |
| 1A | Automated gates | A | | | | | | | `evidence/01a-gates.log` |
| 1B | Mini security & spend guard | A | | | | | | | `evidence/01b-mini-guard.md` |
| 1C | Live semantic & burst pulse | A+ | | | | | | | `evidence/01c-live-pulse.md` |
| 2 | Static lenses (2.1–2.5) & waves | A | | | | | | | §3, §4 |
| 3.1 | Scenario script | A | | | | | | | `evidence/03-scenarios-script.md` |
| 3.2 | Live scenarios & UI | A+/H | | | | | | | `evidence/03-scenarios-run.md` |
| 3.3 | Live AI & prod-parity evals | A+ | | | | | | | `evidence/03-live-evals.log` |
| 3.4 | Live security probes | A+ | | | | | | | `evidence/03-security-probes.md` |
| 3.5 | Failure & compound drills | A+ | | | | | | | `evidence/03-failure-drills.md` |
| 4.1 | Staged perf & load | A+/H | | | | | | | `evidence/04-perf.md` |
| 4.2 | Cost & money guards | A/H | | | | | | | `evidence/04-cost.md` |
| 4.3 | Staging rehearsal | H | | | | | | | `evidence/04-staging.md` |
| 4.4 | Observability & alert drill | H/A | | | | | | | `evidence/04-observability.md` |
| 5.1 | RC, CI arbiter, deferral gate | A/A+ | | | | | | | `evidence/05-final-regression.log` |

## 2. Targets vs Measured
| Target (source) | Threshold | Measured | Status |
|:---|:---|:---|:---|
| P95 latency, miss / hit (`mission.md`) | | | |
| Unit cost (`mission.md`) · Eval pass rate | | | |
| Hallucinated facts (`mission.md`) | 0 % | | |
| Availability (`architecture.md` / opt. `system-design.md`) | | | |
| Live Test Wallet spend | ≤ `$<cap>` | `$<actual>` | |

## 3. Findings
| ID | Sev | Lens | Wave | file:line | Finding | Root cause | Exec | Fix SHA | Gap | Status |
|:---|:---|:---|:---|:---|:---|:---|:---|:---|:---|:---|
| F-01 | B/M/m | | | | | | A/A!/H | | G? | `Open (imported)` · `Open` · `Fixed` · `Deferred (human-approved)` · `Legal/Commercial Track [H]` · `Invalid` |

Tier 2 cards (`evidence/issues/<ID>.md`) for `[A!]`, `[H]`, 2-strike only.

## 4. Fix Log
| Wave/Stage | Layer | Issue(s) | Root Cause | Commit | Summary | sdd-validation | L2 / Regr. |
|:---|:---|:---|:---|:---|:---|:---|:---|

## 5. Deferral Gate, `Legal/Commercial Track [H]` & `[A!]` Exceptions
- **Deferrals (`spec/deferrals.md`):** `<count>/<cap>` · **`check_skills_consistency.py --deferrals spec/deferrals.md --cap <N>`**: `<✅ Pass | ❌ Fail | N/A>`

| Item | Track/Cat. | Sev | Reason / Control | Blocks Tier | Owner | Expiry/Due | Approved by |
|:---|:---|:---|:---|:---|:---|:---|:---|

## 6. Pending Human Items (`[H]` by Platform)
### <Platform>
- [ ] **<ID — action>** — <step & expected> · **Verify**: `<automated cmd>`

## 7. Soft-Launch Plan
| Stage | Audience | Duration | Exit criteria |
|:---|:---|:---|:---|
| Internal / Beta / 1-Market / All | | | |

**Daily watch (14 days)**: <metrics + thresholds>

## 8. Stage & Wave Summaries
### <Stage / Wave> — <YYYY-MM-DD>
- **Checked / Found / Fixed**: <summary + SHAs> · **Deferrals / Legal `[H]`**: <updates or None>
- **Regr. & arch**: <L1/L2/L3> · **Wallet**: `$<stage>` (`$<total>/$<cap>`) · **Next**: <scope + est. cost>

**Walkthrough (AR):** <[walkthrough-ar.md](<evidence/walkthrough-ar.md>) (+ Artifact) | None (0 problems or Lightweight)>

## 9. Decision Record
- **Decision**: <GO | GO (closed beta only) | NO-GO> · **By**: <name> on <YYYY-MM-DD>
- **`§5A` Floor**: <Yes/No> · **CI Arbiter (RC SHA)**: <Yes/No> · **Deferral Gate**: <Yes/No>
- **Next (5.2)**: <merge/push/tag, `sdd-changelog`, deploy, `sdd-operate` handoff, or Re-check>
