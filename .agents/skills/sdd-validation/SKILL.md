---
name: sdd-validation
description: Defines and executes Spec-Driven Development validation for any project. SPEC mode writes validation.md; EXECUTE mode runs checks, enforces CONV §7 Independent Verification Signals (CI arbiter, fitness tests, mutation testing, cross-family review, human diff sampling), binds bidirectionally to problem-solving, forbids fabricated tests, and requires technical justifications for Not Applicable tiers.
---

# sdd-validation — Prove Success With Real Evidence

Rules: `.agents/skills/sdd-conventions/SKILL.md` (CONV §0–§9) + `spec/sdd-profile.md` (PROFILE).

> Validation proves requirements were met with real evidence.
> **Bidirectional binding:** Mode B invokes [`problem-solving`](../problem-solving/SKILL.md) on any `❌`, and `problem-solving` runs Mode B + Strict Rules on every codebase fix (Level 1 per commit).

`Requirement → Success definition → Evidence → Tests / Manual / API / CLI / Build / Lint / Regression / CI`

## Mode A — SPEC (write `validation.md`)

### A1. Real capabilities only
Use PROFILE "Commands" verified against the repo (manifests, lockfiles, CI, scripts). Never require an uninstalled tool; adding one requires `sdd-replan`.

### A2. Tiers (when applicable)
| Tier | Use when | Focus |
|:---|:---|:---|
| 1 Unit | Isolated logic (parsers, schemas, pure functions) | Known input → expected output, no I/O |
| 2 Integration | Components collaborate (route → service → store, UI → API) | Data flow and state across boundaries |
| 3 Error & Edge | Always consider | Abnormal input, outages, timeouts, limits, fallbacks |
| 4 Regression | **Mandatory** when existing files, schemas, or core services change | Full suite green |
| 5 Build/Lint/Type | Always, as configured | PROFILE lint / type / build |
| 6 Manual/Visual | UI, UX, audio, responsive layouts, copy/i18n | Exact launch command, steps, expected result |
| 7 API/CLI/App | Exposed entry points | Real command or request → live output |
| Extra gates | PROFILE "Extra gates" apply | e.g. evals, e2e, security scans, fitness/mutation tests |

### A3. Write the file
Use `.agents/skills/sdd-conventions/templates/validation.md`. Include a **traceability table** (R/NFR/INV ↔ check IDs), concrete commands/inputs/expected outputs, and measurable performance/cost NFR checks when touched.

## Mode B — EXECUTE
1. Run targeted tests, full suite, lint, type check, build, and applicable extra gates / fitness tests.
2. Run non-interactive Tier 7 commands. Ask before contacting real users or spending unapproved budget.
3. Tier 6: prepare exact human steps; never claim manual checks as passed.
4. Fill `validation.md §4` (`✅` / `❌` / `⏭ N/A` + evidence); tick only genuinely passing checks.
5. `❌` → resolve via `problem-solving` under **Risk-Based Rigor (CONV §6)**: fix 100% of Zero-Deferral Floor & Major findings in-stage (and Minors unless human-approved in `spec/deferrals.md`), sync specs (CONV §2), re-run affected tiers + Strict Rules, update `validation.md §4`, and record the structured problem entry.

## Independent Verification Signals (CONV §7)
1. **CI as Arbiter:** local runs are advisory; **Verified Green** requires passing remote CI on the **exact same commit SHA** whenever CI is configured.
2. **Executable Architecture Fitness Tests:** map every `spec/tech.md` `INV-XX` invariant to an automated runnable test (e.g. boundary/import rules, grounding, spend/timeout guards) that fails CI on breach.
3. **Mutation Testing on Sensitive Areas:** run mutation testing on touched PROFILE "Sensitive Areas" to catch hollow tests (recommended on `Standard`, mandatory on `Critical`).
4. **Cross-Family Model Reviewer:** use a different model family from the implementer for Security, Cost, and Architecture lenses when configured in PROFILE.
5. **Human Diff Sampling:** surface at least one Sensitive Area diff per phase (`sdd-phase` STOP 2) for direct human review.

## Strict Rules ⚖️
1. **Never fabricate a tier:** no hollow, contrived, or over-mocked tests just to fill a checklist.
2. **Not Applicable needs a technical justification** (e.g. `"isolated regex utility: no I/O, no inter-component calls, no state"`). `"Not needed"` is forbidden.
3. **Only real, discovered commands:** never invent scripts; fix the spec if a command is missing.
4. **Evidence or it didn't happen:** never report a check as passed unless run in this session (or verified on remote CI SHA).
