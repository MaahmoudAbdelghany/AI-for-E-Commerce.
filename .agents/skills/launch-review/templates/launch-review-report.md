# Launch Review — <Project Name>

- **Date**: <YYYY-MM-DD>
- **Starting release candidate**: `<rc-tag>` @ `<commit-sha>`
- **Fix branch**: `launch-fix/<version>` · **Final release candidate**: `<new-rc-tag>` @ `<commit-sha>` (Stage 5.1)
- **Launch type**: <Closed beta | Public (one market) | Full public>
- **Review mode**: <Full | Full, imported findings from <previous report> | Re-check of <previous report>>
- **Pre-authorized Live Test Wallet**: `$<cap>` (enforced via `LIVE_EVAL_MAX_COST_USD` or equivalent) · **Spent**: `$<actual>`
- **`sdd-project-wrapup` status**: <Completed | Deferred: <reason & target milestone>>
- **Reviewer(s)**: <agent + human names>
- **Verdict**: <GO | GO (closed beta only) | NO-GO>

> Method: 6-stage review (`0`–`5`) governed by the Stage 0 Proportionality Matrix (`Deferred (Pre-GA)` separated from the mandatory beta floor), Dual Prelude Gate (`1B` mini security & spend guard → `1C` live semantic & burst pulse), parallel static lenses (`2.1`–`2.5`) remediated in homogeneous waves (`<= 10` issues, triage mode `> 12`, layer-isolated commits of `1`–`5` issues, `3`–`4` `[A!]` decision bundles), platform-grouped `[H]` verification checklists, and 3-level regression (see `launch-review` SKILL and `problem-solving` SKILL).

---

## 1. Scorecard

Legend: ✅ Pass · ⚠️ Pass with deferred Minors / Pre-GA items · ❌ Fail · ⏭️ Not run (reason required; auto NO-GO in mandatory stages) · N/A (justification required)

> **Proportionality note:** Items marked `Deferred (Pre-GA)` under the Stage 0 Proportionality Matrix (with documented technical rationale, owner, and deadline in §5) track GA blockers for Public launch and do **not** count as `⏭️ Not run` for Closed Beta Go/No-Go.

| Stage | Area | Executor | Inspected commit | Found (B/M/m) | Fixed | Deferred (Pre-GA / Other) | Regression | Result | Evidence |
|:---|:---|:---|:---|:---|:---|:---|:---|:---|:---|
| 0 | Scope, Proportionality Matrix, Live Wallet & Preconditions | A/H | | | | | — | | `evidence/00-preconditions.md` |
| 1A | Automated quality gates | A | | | | | | | `evidence/01a-gates.log` |
| 1B | Mini security & spend guard | A | | | | | | | `evidence/01b-mini-guard.md` |
| 1C | Live semantic & burst pulse | A+ | | | | | | | `evidence/01c-live-pulse.md` |
| 2 | Parallel static lenses (2.1–2.5) & wave remediation | A | | | | | | | §3, §4 |
| 3.1 | Functional scenario script | A | | | | | | | `evidence/03-scenarios-script.md` |
| 3.2 | Live functional scenarios & UI checklist | A+/H | | | | | | | `evidence/03-scenarios-run.md` |
| 3.3 | Live AI quality & production-parity evals | A+ | | | | | | | `evidence/03-live-evals.log` |
| 3.4 | Live security probes | A+ | | | | | | | `evidence/03-security-probes.md` |
| 3.5 | Failure drills & compound resilience | A+ | | | | | | | `evidence/03-failure-drills.md` |
| 4.1 | Staged performance & load | A+/H | | | | | | | `evidence/04-perf.md` |
| 4.2 | Cost review & money guards | A/H | | | | | | | `evidence/04-cost.md` |
| 4.3 | Staging rehearsal | H | | | | | | | `evidence/04-staging.md` |
| 4.4 | Observability & alerting drill | H/A | | | | | | | `evidence/04-observability.md` |
| 5.1 | New RC, final regression & Go/No-Go | A/A+ | | | | | | | `evidence/05-final-regression.log` |

## 2. Targets vs Measured

| Target (source) | Threshold | Measured | Status |
|:---|:---|:---|:---|
| P95 latency, cache miss (`mission.md`) | | | |
| P95 latency, cache hit (`mission.md`) | | | |
| Unit cost per uncached request (`mission.md`) | | | |
| Relevance / eval pass rate (`mission.md`) | | | |
| Hallucinated facts (`mission.md`) | 0 % | | |
| Availability target (`system-design.md`) | | | |
| Live Test Wallet spend (Stage 0 cap) | ≤ `$<cap>` | `$<actual>` | |

## 3. Findings

| ID | Severity | Stage / Lens | Cluster / Wave | Area / file:line | Finding | Root cause | Executor | Fix commit(s) | Gap ID | Status |
|:---|:---|:---|:---|:---|:---|:---|:---|:---|:---|:---|
| F-01 | Blocker / Major / Minor | | | | | | A / A! / H | | G? | Open (imported) / Open / Fixed / Deferred (Pre-GA) / Deferred / Accepted risk / Invalid |

Standard `[A]` fixes live directly in this compact table; full issue cards under `evidence/issues/<ID>.md` (template: `problem-solving/templates/issue-card.md`) are required **only** for `[A!]`, `[H]`, and 2nd-attempt escalations.

## 4. Fix Log

Wave & layer-isolated commit log (`1`–`5` closely related issues per single-language/single-layer commit; Level 2 gates + read-only architecture diff review at the close of each wave `<= 10` issues):

| Wave | Cluster / Layer | Issue(s) | Commit | What changed (plain language) | Level 1 (targeted tests) | Level 2 (wave gates + arch) |
|:---|:---|:---|:---|:---|:---|:---|

## 5. Deferred Items, Pre-GA Track & Accepted Risks

Includes all `Deferred (Pre-GA)` items authorized by the Stage 0 Proportionality Matrix (such as the parallel local legal counsel & commercial vendor-terms track blocking Public launch), deferred Minors, and explicitly accepted beta risks:

| Finding | Severity | Track / Status | Technical rationale & non-exploitability / compensating control | Blocks later stage? | Owner | Deadline | Approved by |
|:---|:---|:---|:---|:---|:---|:---|:---|

## 6. Pending Human Items

Grouped by external platform/console. Every item includes an independent automated verification command (never paste secrets in chat):

### <Platform / Console (e.g. Cloud Console, LLM Provider, Search Provider, GitHub/CI, Legal/Docs)>
- [ ] **<ID — short action>** — <concise exact step & expected observable result>
  - **Verify**: `<independent automated verification command>`

## 7. Soft-Launch Plan

| Stage | Audience | Duration | Exit criteria |
|:---|:---|:---|:---|
| Internal | | | |
| Closed beta | | | |
| One market public | | | |
| All markets | | | |

**Daily watch list (first 14 days)**: <metrics + alert thresholds>

## 8. Stage & Wave Summaries

One short entry per closed stage or wave (checked · found · fixed & commits · deferred/Pre-GA · regression & arch · wallet spend · next stage).

### <Stage / Wave> — <YYYY-MM-DD>
- **Checked**:
- **Found**:
- **Fixed & commits**:
- **Deferred / Pre-GA**:
- **Regression & arch**:
- **Wallet spend**: `$<stage>` (cumulative `$<total>` / `$<cap>`)
- **Next stage**:

## 9. Decision Record

- **Decision**: <GO | GO (closed beta only) | NO-GO>
- **Technical & Beta-Disclosure Legal Floor confirmed**: <Yes | No>
- **Decided by**: <name> on <YYYY-MM-DD>
- **Next actions (Stage 5.2)**: <merge of launch-fix branch, final release tag, changelog via `sdd-changelog`, Pre-GA / deferred items, or Re-check plan>
