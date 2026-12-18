---
name: sdd-implement
description: Implements an approved feature spec in SDD (feature mode after Gate 1, or sdd-phase subagent with no commit/review). Reads specs from disk, builds by group, resolves failures via problem-solving under CONV §6 Risk-Based Rigor, syncs specs, runs sdd-validation Mode B, and reports Problems Solved.
---

# sdd-implement — Build From the Spec

Rules: `.agents/skills/sdd-conventions/SKILL.md` (CONV §0–§9) + `spec/sdd-profile.md` (PROFILE).

## Preconditions (stop if any fail)
- Feature spec approved (feature-mode Gate 1, or phase-mode STOP 1 spec review).
- Branch `phase/<N>-<slug>` checked out; working tree has only expected changes.

## Step 1 — Load From Disk
Read `plan.md`, `requirements.md`, `validation.md`, `spec/tech.md` invariants, `spec/architecture.md` (and `spec/system-design.md` strictly optional if present), PROFILE (commands, Sensitive Areas, invariants), and "Expected Files". The spec is the contract.

## Step 2 — Implement by Execution Group
For each group in order (or human-named groups):
1. Stay in group/requirements (**no scope creep**; ideas → `sdd-research-backlog`).
2. Enforce `tech.md` invariants, `architecture.md` boundaries, and PROFILE invariants.
3. Write real-behaviour tests per `validation.md` (`sdd-validation` Rule 1).
4. Run targeted tests (PROFILE); resolve real failures before advancing:
   - Apply `problem-solving` signal-to-noise bar (skip mid-draft typos fixed before any check).
   - Resolve via `problem-solving` + `sdd-validation` (Mode B + Strict Rules) under **Risk-Based Rigor (CONV §6)**: fix 100% of Zero-Deferral Floor & Majors in-stage; fix Minors unless human-approved in `spec/deferrals.md` (never self-defer). Sync specs (CONV §2).
5. Keep unrelated comments/docstrings. For PROFILE "Sensitive Areas", go one group at a time.

## Step 3 — Spec Sync (CONV §2) & Step 4 — Validate
- Small in-scope edits (paths, helpers) → update spec files and report. Intent/scope/`tech.md` invariant change → **stop** and propose spec edit.
- Run `sdd-validation` **Mode B (Execute)**; resolve any `❌` via `problem-solving` (CONV §6), re-run affected tiers + Strict Rules, sync specs.
- **Feature mode** → `sdd-review` (Gate 2). **Phase subagent** → skip review; return Step 5. Red x2 (two-strike rule) or intent/invariant change → STOP and report.

## Step 5 — Report (conversation language; or return to `sdd-phase`)
- Group summary (R-IDs), files changed, validation evidence, spec edits, manual-check commands.
- **`Problems Solved`** (mandatory, filtered by `problem-solving` signal-to-noise bar):
  - If `>= 1` real problem occurred, per root-cause cluster:
    1. **Symptom & location:** symptom + `file:line`.
    2. **Proven root cause & evidence:** exact failing command/log/repro output.
    3. **Atomic micro-steps (before/after):** repro step, focused edits, why.
    4. **Validation (`sdd-validation`):** executed tiers (+ 1-line technical reason for any `Not Applicable`) + passing output.
    5. **Lesson learned:** 1–2 practical lines.
  - Else: `None (0 real problems)`.
- Never commit, push, or tick `spec/roadmap.md`.
