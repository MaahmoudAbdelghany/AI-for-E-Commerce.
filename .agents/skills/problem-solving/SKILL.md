---
name: problem-solving
description: Issue diagnosis & resolution under CONV §6 Risk-Based Rigor (Zero-Deferral Floor in-stage; spec/deferrals.md for human-approved Minors within cap; Legal/Commercial Track [H]). Covers signal-to-noise bar, cross-lens clustering, waves (>12 -> <=10), two-tier diagnosis, isolated commits (1-5), sdd-validation Mode B + 4 Strict Rules, L1/L2/L3 regression + arch diff, two-strike escalation, and consolidated walkthroughs. Triggers: "solve this problem", "fix this issue", "why is X failing", "حل المشكلة", "اصلح الخطأ".
---

# problem-solving: Diagnose -> Fix -> Prove -> Document

> **Rigor (CONV §6):** Fix 100% of **Zero-Deferral Floor** items in-stage (Blockers; Security/Privacy/PII/Secrets; Exploitable/High/Critical CVEs; Unbounded Cost; AI Hallucination/Grounding; HTTP 500 on outage / Failing CI; `§5A` Legal Floor). Agents never self-defer; non-floor Minors fix in-stage or enter `spec/deferrals.md` (`Deferred (human-approved)`) ONLY by human approval <= cap (`Standard=10`, `Critical=5`, `Lightweight=20`). Only `§5B` external counsel/vendor terms sit on `Legal/Commercial Track [H]`. Ideas -> `spec/backlog/` (`sdd-research-backlog`).

**Inputs:** issue source, `spec/sdd-profile.md`, `spec/tech.md`, `spec/architecture.md`, feature specs (`plan.md`, `requirements.md`, `validation.md`), target files.
**Outputs:** Two-tier records ([issue-card.md](templates/issue-card.md)); isolated commits (`1`–`5` issues); `sdd-validation` + L1/L2/L3 & arch diff evidence; consolidated 4-part walkthrough ([stage-walkthrough-ar.md](templates/stage-walkthrough-ar.md)) as Artifact + repo file if `>= 1` problem solved & tier != `Lightweight` (CONV §3, RTL CONV §8).

## Step 1 — Collect, Filter, Cluster & Wave
1. **Signal-to-Noise:** Track, fix, verify, and include in walkthrough every verified defect (`Blocker`/`Major`/`Minor`), failing gate (test/eval/build/lint/type), runtime/provider error, regression, and `[H]` blocker. Exclude mid-draft typos fixed before any check.
2. **Re-verify & Cluster:** Reuse IDs (`F-07`). Re-run/re-read `file:line` on current SHA (`Invalid` w/ evidence if non-repro). Merge findings sharing one root cause across lenses into one cluster.
3. **Triage & Wave Mode (`> 12` open):** Partition into dependency-ordered waves (`<= 10` issues OR 1 layer cluster), fixing upstream foundations (redaction, auth, quotas, timeouts, eval harness) before downstream symptoms. Route `§5B` to `Legal/Commercial Track [H]`, approved Minors to `spec/deferrals.md`.

## Step 2 — Two-Tier Diagnosis & Executors
**No fix without a proven root cause** (`file:line`, log, repro):
- **Tier 1 (Format A row):** clear `[A]` issues — symptom, root cause, fix, `sdd-validation` tiers/N/A reasons, walkthrough ref (no standalone file).
- **Tier 2 (Format B card, `evidence/issues/<ID>.md`):** `[A!]`, `[H]`, and 2-strike escalations — symptom, root cause (+ tried/failed/learned on 2nd strike), 2–3 options w/ pros/cons/risk & recommended pick, auto-verify cmd (`[H]`), `sdd-validation`, L1–L3 regression, walkthrough ref, status.

**Executors & Mid-Stage Pauses (ONLY 3 triggers):**
- **`[A]` Agent:** outside `tech.md` invariants, `architecture.md` boundaries, contracts, or Sensitive Areas -> **continuous** (no pause).
- **`[A!]` High-impact:** touches invariants/contracts/boundaries/Sensitive Areas or material trade-offs -> 3–4 bundles (`§3b`) + pause.
- **`[H]` Human-only:** consoles, keys, quotas, Docker, GitHub, legal/vendor -> checklists (`§3c`). (Mixed: ordered `[H]` + `[A]`.)
Pause ONLY for: (1) `[A!]` bundles, (2) `[H]` checklists, (3) Two-strike escalations.

## Step 3a — Continuous `[A]` Fixes (Isolated Commits + `sdd-validation` L1)
1. **Reproduce first:** write/run failing test or check before editing code (docs/runbook: lint/schema/template check).
2. **Smallest fix & No-Drift Sync:** honor `spec/tech.md` & `spec/architecture.md`; update `validation.md`/`plan.md`/`requirements.md` in **same commit** when behavior/contracts/criteria change.
3. **Isolated commits:** group `1`–`5` related issues in **same language & architectural layer** into one local Conventional Commit (`fix(scope): summary (F-30, F-48)`). Never mix languages/layers or push/merge/tag.
4. **Level 1 (`sdd-validation` Mode B):** run applicable tiers (`T1` Unit repro + modules, `T2` Integration, `T3` Error/Edge, `T6` Manual/Visual steps, `T7` API/CLI) obeying **4 Strict Rules**: (1) never fabricate/hollow tests; (2) 1-line technical reason per `N/A` tier (`"Not needed"` forbidden); (3) only real PROFILE/repo commands; (4) evidence or it didn't happen.
5. **Two-strike rule:** 2 failed attempts -> **stop**, write Tier 2 card (tried/failed/learned), ask human.

## Step 3b — `[A!]` Bundles & Step 3c — `[H]` Checklists
- **`3b` (`[A!]`):** Bundle into 3–4 domain/layer groups (root cause, recommended option, files/invariants, test + rollback). Pause for approval word, then run per `§3a`.
- **`3c` (`[H]`):** Group by platform as concise numbered checklists ordered by dependency: action, expected result, **independent automated verification command** (never paste secrets; store in `.env`/secret manager/CI). Verify after human confirms before marking `Fixed`. Auto-expand micro-steps **only** on request or failure. Ask before irreversible/paid actions.

## Step 4 — Three-Level Regression & Architecture Cadence
1. **Level 1 (per commit):** `sdd-validation` Mode B + No-Drift sync (`§3a`).
2. **Level 2 (end of stage/wave):** offline PROFILE gates (`T4` Regression, `T5` Build/Lint/Type/Extra), fresh **read-only subagent** diff review (`git diff <wave-start>..HEAD` vs `architecture.md`, `tech.md`, `sdd-profile.md`), + affected earlier checks.
3. **Level 3 (live/paid):** re-run live calls/probes only if runtime changed, within **Live Test Wallet** (`LIVE_EVAL_MAX_COST_USD`) or explicit approval for stated calls/cost (required for overage or paid load tests). Breakage loops to Step 2.

## Step 5 — Close & Consolidated 4-Part Walkthrough
1. **Status:** `Open (imported)` · `Open` · `Fixed` · `Deferred (human-approved)` · `Legal/Commercial Track [H]` · `Invalid`.
2. **Walkthrough (CONV §3):** If `>= 1` problem (incl. verified `[H]`) solved & tier != `Lightweight`, write **one** consolidated walkthrough ([stage-walkthrough-ar.md](templates/stage-walkthrough-ar.md)) as Artifact (`UserFacing: true`, `RequestFeedback: false`) + repo file (`sdd-phase`: `spec/phases/phase-<N>-<slug>/walkthrough-ar.md` at STOP 3; `launch-review`: `spec/launch-reviews/<dir>/evidence/walkthrough-ar.md`). Skip if 0 problems or `Lightweight`.
3. **Summary:** clusters, commits, deferrals/legal, L1–L3, wallet spend, walkthrough link, next step.

## Safety Rules
Never push/merge/tag/deploy/change cloud/rotate secrets without approval; never log/commit/ask for secrets; enforce `sdd-validation` 4 Strict Rules & CONV §6 Risk-Based Rigor (agents never self-defer); respect `LIVE_EVAL_MAX_COST_USD`; never weaken tests/guardrails/evals/invariants; never stash/discard human work.
