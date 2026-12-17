# Launch Review — <Project Name>

- **Date**: <YYYY-MM-DD>
- **Starting release candidate**: `<rc-tag>` @ `<commit-sha>`
- **Fix branch**: `launch-fix/<version>` · **Final release candidate**: `<new-rc-tag>` @ `<commit-sha>` (Stage 5.1)
- **Launch type**: <Closed beta | Public (one market) | Full public>
- **Review mode**: <Full | Full, imported findings from <previous report> | Re-check of <previous report>>
- **Pre-authorized Live Test Wallet**: `$<cap>` (enforced via `LIVE_EVAL_MAX_COST_USD` or equivalent) · **Spent**: `$<actual>`
- **`sdd-project-wrapup` status**: <Completed | Postponed: <reason & target milestone>>
- **Reviewer(s)**: <agent + human names>
- **Verdict**: <GO | GO (closed beta only) | NO-GO>

> Method: 6-stage review (`0`–`5`) with zero technical deferrals (100% of verified technical, security, AI-quality, operational, performance, cost, test, doc, dependency CVE, and Minor findings fixed in-stage), Stage 0 Scope & In-Stage Resolution Matrix (Launch Type scopes Stage 4 scale/HA checks; only `§5B` external Legal Counsel & Commercial Vendor/Affiliate Terms sign-offs sit on `Legal/Commercial Track [H]`), Dual Prelude Gate (`1B` mini security & spend guard → `1C` live semantic & burst pulse), parallel static lenses (`2.1`–`2.5`) remediated in homogeneous waves (`<= 10` issues, triage mode `> 12`, layer-isolated commits of `1`–`5` issues) via streamlined continuous `[A]` execution (mid-stage pauses ONLY for `[A!]` high-impact decision bundles, platform-grouped `[H]` verification checklists, or 2-strike escalations), `sdd-validation` Mode B + Strict Rules enforced per commit via `problem-solving`, 3-level regression + fresh read-only architecture diff review, and mandatory post-stage/wave 4-part walkthroughs (`evidence/walkthrough-<stage-or-wave>-ar.md` + Artifact whenever `>= 1` real problem was solved).

---

## 1. Scorecard

Legend: ✅ Pass (100% of in-stage findings fixed) · ⚠️ Pass with `Legal/Commercial Track [H]` (Closed Beta only) · ❌ Fail · ⏭️ Not run (reason required; auto NO-GO in mandatory stages) · N/A (Launch-Type scope or technical justification required)

> **Zero-deferral & scope note:** 100% of technical, security, AI-quality, operational, performance, cost, test, doc, CVE, and Minor findings discovered in any stage are fixed in-stage before advancing. Launch Type scopes which Stage 4 operational/scale/HA checks execute (out-of-tier public-scale checks are marked `N/A (Closed Beta scope)`). Only `§5B` external Legal Counsel & Commercial Vendor/Affiliate Terms sign-offs sit on `Legal/Commercial Track [H]` in `§5` (non-blocking for Closed Beta; mandatory blocker for Public launches; never counts as `⏭️ Not run`).

| Stage | Area | Executor | Inspected commit | Found (B/M/m) | Fixed | Legal/Commercial Track `[H]` | Regression | Result | Evidence |
|:---|:---|:---|:---|:---|:---|:---|:---|:---|:---|
| 0 | Scope, Launch-Type Matrix, Live Wallet & Preconditions | A/H | | | | | — | | `evidence/00-preconditions.md` |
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
| F-01 | Blocker / Major / Minor | | | | | | A / A! / H | | G? | Open (imported) · Open · Fixed · Legal/Commercial Track [H] · Invalid |

Allowed `Status` values: `Open (imported)` · `Open` · `Fixed` · `Legal/Commercial Track [H]` · `Invalid`. **Zero technical deferrals:** every verified technical, security, AI-quality, operational, performance, cost, test, doc, CVE, and Minor finding must reach `Fixed` in-stage. Standard `[A]` fixes live directly in this compact table; full issue cards under `evidence/issues/<ID>.md` (template: `problem-solving/templates/issue-card.md`) are required **only** for `[A!]`, `[H]`, and 2nd-attempt escalations.

## 4. Fix Log

Wave & layer-isolated commit log (`1`–`5` closely related issues per single-language/single-layer commit; `sdd-validation` Mode B + Strict Rules at Level 1 per commit via `problem-solving`; Level 2 full offline PROFILE gates + fresh read-only subagent architecture diff review at the close of each stage/wave `<= 10` issues):

| Wave / Stage | Cluster / Layer | Issue(s) | Root Cause | Commit | What changed (plain language) | sdd-validation Tiers | Level 2 / Regression Evidence | Walkthrough Ref |
|:---|:---|:---|:---|:---|:---|:---|:---|:---|

## 5. Legal & Commercial Track [H] & Explicitly Escalated Exceptions

> **Strict Zero Technical Deferrals:** **Zero** technical, security, AI-quality, operational, performance, cost, test, documentation, dependency CVE, or Minor findings — and none of the 4 points of the Technical & Beta-Disclosure Legal Floor (`§5A`) — may ever be placed in this section. This section tracks **ONLY**:
> 1. External non-technical **Local Legal Counsel review** and **Commercial Vendor/Affiliate Terms sign-offs** (`Legal/Commercial Track [H]`, `launch-review/references/review-checklists.md` §5B — non-blocking for Closed Beta, mandatory blocker for Public launches).
> 2. Any rare **human-explicitly-approved `[A!]` exception** following Tier 2 issue-card review (with compensating control, owner, deadline, and approver).

| Finding / Item | Track / Category | Severity | Rationale & Compensating Control | Blocks Launch Tier | Owner | Deadline | Approved by |
|:---|:---|:---|:---|:---|:---|:---|:---|

## 6. Pending Human Items

Grouped by external platform/console as concise numbered checklists. Every item includes an independent automated verification command (never paste secrets in chat); beginner micro-steps expand **only** on human request or verification failure:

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

One short entry per closed stage or wave (checked · found · fixed & commits · `Legal/Commercial Track [H]` · regression & arch · wallet spend · walkthrough · next stage).

### <Stage / Wave> — <YYYY-MM-DD>
- **Checked**:
- **Found**:
- **Fixed & commits**:
- **Legal/Commercial Track [H]**: <items logged in §5, or None>
- **Regression & arch**:
- **Wallet spend**: `$<stage>` (cumulative `$<total>` / `$<cap>`)
- **Walkthrough (AR)**: <[walkthrough-<stage-or-wave>-ar.md](evidence/walkthrough-<stage-or-wave>-ar.md) (also published as Artifact) | None (0 problems)>
- **Next stage**:

## 9. Decision Record

- **Decision**: <GO | GO (closed beta only) | NO-GO>
- **Technical & Beta-Disclosure Legal Floor confirmed**: <Yes | No>
- **Decided by**: <name> on <YYYY-MM-DD>
- **Next actions (Stage 5.2)**: <merge of launch-fix branch, final release tag, changelog via `sdd-changelog`, `Legal/Commercial Track [H]` follow-up, or Re-check plan>
