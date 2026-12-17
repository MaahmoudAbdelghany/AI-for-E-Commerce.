---
name: sdd-implement
description: Implements an approved feature spec in Spec-Driven Development for any project. Used in feature mode after Gate 1 ("implement", "go ahead", or the approval word on a feature spec, or "implement group N of Feature X.Y"), and by the sdd-phase orchestrator inside each fresh per-feature subagent (no commit, no review, report back). Re-reads the spec from disk, implements execution group by execution group, resolves every real failure via problem-solving (100% including Minors, zero technical deferrals), keeps spec and code in sync, runs sdd-validation execute mode (and in feature mode, sdd-review), and reports structured Problems Solved evidence.
---

# sdd-implement — Build From the Spec

Rules: `.agents/skills/sdd-conventions/SKILL.md` (CONV) + `spec/sdd-profile.md` (PROFILE).

## Preconditions (stop if any fail)
- The feature spec exists and was explicitly approved (feature-mode Gate 1, or phase-mode STOP 1 architecture review).
- The correct `phase/<N>-<slug>` branch is checked out.
- The working tree contains only expected changes.

## Step 1 — Load From Disk
The feature's `plan.md`, `requirements.md`, `validation.md`; `spec/tech.md` invariants; PROFILE (commands, key invariants); the source files listed in "Expected Files". The spec is the contract, not the conversation.

## Step 2 — Implement by Execution Group
For each group, in order (or only the groups the human named):
1. Implement only what the group and the requirements ask. **No scope creep**; extra ideas go to `sdd-research-backlog`.
2. Respect every constraint, `tech.md` invariant, and PROFILE "Key Invariants" item.
3. Write the tests that `validation.md` lists for the group. They must exercise real behaviour (see `sdd-validation` Rule 1).
4. Run the targeted tests (PROFILE) and resolve any real failure or finding before moving on (failing test, eval, lint, typecheck, build, runtime, integration, or contract error):
   - Apply the **`problem-solving`** signal-to-noise bar: log every real verified failure/finding; exclude trivial mid-draft typing typos fixed before running any check.
   - Resolve via **`problem-solving`**: diagnose the proven root cause, fix **100%** of real findings (including **Minors**; zero technical deferrals), re-run all applicable **`sdd-validation`** tiers + Strict Rules, and keep spec (`plan.md`, `requirements.md`, `validation.md`) synced with code (Step 3).
5. Preserve existing comments and docstrings you didn't intentionally change.

For PROFILE "Sensitive Areas", prefer one group at a time with a short report between groups.

## Step 3 — Keep Spec and Code in Sync
- Small, obvious spec corrections (paths, helpers within scope) → update the spec files and list the change in the report.
- A change to intent, scope, or an invariant → stop, explain, propose the spec change, and wait.
Never leave code that the spec doesn't describe, or spec items that were silently skipped.

## Step 4 — Validate (and Review)
1. Run `sdd-validation` **execute mode**. Whenever any check fails or exposes a real finding (applying the `problem-solving` signal-to-noise bar), resolve it via **`problem-solving`**: diagnose the proven root cause, fix **100%** of real findings (including **Minors**; zero technical deferrals), re-run all applicable **`sdd-validation`** tiers + Strict Rules, and keep `plan.md`, `requirements.md`, and `validation.md` synced with code.
2. **Feature mode** → `sdd-review` (ends at Gate 2).
   **Phase-mode subagent** → no review; return the Step 5 report (including a 2–4 line "what and why" summary and the structured **`Problems Solved`** section) to the orchestrator. If still red after 2 fix attempts (two-strike rule), or an intent/scope/invariant change is needed, stop and report.

## Step 5 — Report (conversation language; or structured return to `sdd-phase`)
Include:
- What was done per group and why (R-IDs), files changed, validation evidence, spec changes, and the manual checks the human must run (exact commands).
- **`Problems Solved`** (mandatory in every per-feature subagent return to `sdd-phase` and every feature-mode report, applying the `problem-solving` signal-to-noise bar):
  - If `>= 1` real verified failure/finding occurred, include one structured entry per real root-cause cluster:
    1. **Symptom & location:** plain symptom + `file:line`.
    2. **Proven root cause & evidence:** root cause backed by exact failing command, log, or reproduction output.
    3. **Atomic micro-steps (before/after):** reproducing step, focused before/after edits, and why.
    4. **Validation evidence (`sdd-validation`):** every applicable tier executed (plus a one-line technical justification for any `Not Applicable` tier) and passing output evidence.
    5. **Lesson learned:** 1–2 practical lines to prevent recurrence.
  - If no real verified failure/finding occurred, state explicitly: `None (0 real problems)`.
- No commit, push, or roadmap tick here.

