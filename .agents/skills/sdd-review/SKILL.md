---
name: sdd-review
description: OPTIONAL review for feature mode or explicit requests (phase mode runs sdd-phase Step 5 Mini-Launch-Gate). Checks validation, 5 diff questions, deep review (cross-family reviewer), review.md, Gate 2, commit/push, Gate 3.
---

# sdd-review — Review, Gate 2, Commit, Gate 3

Rules: `.agents/skills/sdd-conventions/SKILL.md` (CONV §0–§9) + `spec/sdd-profile.md` (PROFILE).

## Step 1 — Validation Evidence
Verify `validation.md §4` filled, checks `✅` (+ CONV §7 CI Arbiter on SHA if configured), `N/A` has tech reasons, extra gates ran. Red/missing → **HALT** (`sdd-implement`).

## Step 2 — Diff Review: 5 Core Questions
Check `git status --short`, `git diff --stat`, `git diff`, `git diff --staged`, and **spec sync** (`plan.md` "Expected Files" ↔ diff; spec items have code):
1. **Works?** No stubs, TODOs, placeholders, mock illusions, unrun paths.
2. **Matches spec?** No missing R/NFR, altered logic, **scope creep**.
3. **Respects arch?** No `tech.md`/`architecture.md`/ADR/PROFILE breach, bad deps, cycles.
4. **Clean diff?** No churn, unrelated files, debug output, deleted comments.
5. **Regression-free?** Full suite green; no breaking signature changes.

## Step 3 — Deep Review (conditional)
If human asks, Medium/Big, or PROFILE Sensitive Areas: launch **parallel read-only subagents** per PROFILE lenses (Security & privacy · Arch & invariants · Spec drift · Test quality); use **Cross-Family Model Reviewer** (CONV §7) for Security/Cost/Arch if configured (`severity · file:line · issue · fix`).
Apply **Risk-Based Rigor (CONV §6):** fix 100% of Floor & Majors (spec first on intent change); fix Minors unless human-approved in `spec/deferrals.md` (ideas → `sdd-research-backlog`).

## Step 4 — `review.md` & Step 5 — 🛑 GATE 2
Write `spec/features/<feature>/review.md` (`templates/review-report.md`; statuses: `Open (imported) · Open · Fixed · Deferred (human-approved) · Legal/Commercial Track [H] · Invalid`). Any `❌` → fix → re-validate → repeat.
Present what/why, validation, 5 verdicts, deep review, spec edits, manual checks, commit msg. Revisions → spec first, code, re-validate, re-review.

## Step 6 — Commit & Step 7 — 🛑 GATE 3
Tick `spec/roadmap.md`, set `plan.md` `Committed`, run `sdd-changelog`. On `phase/<N>-<slug>`: stage feature files, commit `feat(<scope>): implement Feature X.Y <title>`, push per CONV §4 (no merge). **GATE 3:** `sdd-replan` mode A, fresh context; stop.
