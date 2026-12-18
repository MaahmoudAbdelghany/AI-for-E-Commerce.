---
name: sdd-replan
description: Replanning between features, phases, and post-launch ops. Mode A check; Mode B roadmap (incl. sdd-operate drift/remediation); Mode C constitution, Kill/Pivot criteria, or provider deprecation; Mode D phase close; Mode E process edits.
---

# sdd-replan — Run Slow to Run Fast

Rules: `.agents/skills/sdd-conventions/SKILL.md` (`CONV §0-§9`) + `spec/sdd-profile.md` (PROFILE).

| Mode | Trigger | Branch | Edit first? |
|:---|:---|:---|:---|
| **A** Quick check | Gate 3, start of feature/phase | none | No (read-only) |
| **B** Roadmap | Split/merge/reorder, backlog, `sdd-operate` drift/cost remediation | `replan/<topic>` | No |
| **C** Direction/Constitution | Pivot/Kill (`mission.md`), `sdd-operate` deprecation, stack/profile | `replan/<topic>` | **No.** Impact analysis |
| **D** Phase close | Last feature done (feature mode; phase mode uses `sdd-phase` 5-6) | `phase/...` -> main | No |
| **E** Process | Repeated friction or skill update | `replan/sdd-process-<topic>` | No |

Load: `mission.md`, `tech.md`, `architecture.md` (`system-design.md` optional), `roadmap.md`, `sdd-profile.md`, `deferrals.md` (if any), latest `ops/YYYY-WW-ops-report.md` (if any), `adr/`, `backlog/`.

## A — Quick Check
1. Next item fits `mission.md` metrics & Kill/Pivot criteria? 2. Reviews, `deferrals.md` cap/expiry, backlog, or `sdd-operate` urgent? 3. Clean tree & right branch? -> Continue / B / C / D.

## B — Roadmap Change
Propose diff: phase goals, `Feature X.Y`, order, deps; keep features small. Link scheduled `spec/backlog/` or `sdd-operate` remediations (eval drift, cost spike, expired deferral) and mark `Scheduled`. Commit `docs(roadmap): ...` on approval; ask before merge.

## C — Direction / Constitution / Kill-or-Pivot Trigger
Triggered by pivot, breached **Kill / Pivot Criteria** (`mission.md`), or **`sdd-operate` drift / provider deprecation**. **No edits yet.** Write impact analysis (verified facts + file refs, assumptions, recommendations):
1. Valid decisions vs conflicts. 2. Reusable work vs items to modify/drop (or **Stop/Sunset** plan if Kill criteria met). 3. Risks (arch, data, ToS/legal, security, cost). 4. Constitution edits (`mission.md`, `tech.md`, `architecture.md`, `sdd-profile.md`, ADR). 5. 3-6 questions with recommended answers.
On approval: update constitution, add ADR, propagate to specs/code (small -> now; large -> Mode B), validate, commit on approval.

## D — Phase Close
*(Phase mode runs in `sdd-phase` 5-6.)* 1. Features `- [x]`. 2. Full suite. 3. Retrospective (friction -> Mode E). 4. `sdd-changelog`. 5. Approval -> merge & push. 6. Next phase or `sdd-project-wrapup` -> `launch-review`.

## E — Process Improvement
Cite evidence -> propose profile/skill edits (project-agnostic). Edit on `replan/sdd-process-<topic>` on approval; never silently edit global skills.

## Rules
Constitution edits never ride on feature commits (only roadmap ticks may). Spec updates first.
