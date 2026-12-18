---
name: sdd-feature-spec
description: FEATURE MODE planning for one feature (explicit request or ad-hoc idea; sdd-phase is default and sensitive areas stay in phase mode unless asked). Clean-slate check, size estimate, 3-6 question interview, writes plan.md, requirements.md, validation.md, stops at Gate 1. Never writes code.
---

# sdd-feature-spec — Plan a Feature (ends at Gate 1)

Rules: `.agents/skills/sdd-conventions/SKILL.md` (CONV §0–§9) + `spec/sdd-profile.md` (PROFILE). Templates: `sdd-conventions/templates/`.

> Produce the spec brain; never write application code.

## Inputs
- **`next`** (default): first unchecked `- [ ] Feature X.Y` in `spec/roadmap.md`.
- **`new`**: item not yet on `spec/roadmap.md`.

## Step 1 — Clean Slate (CONV §9) & Step 2 — Load Context
Dirty tree or wrong branch → ask (never stash/discard/switch). Missing constitution/profile → `sdd-constitution`.
Load: `spec/mission.md`, `spec/tech.md` (`INV-XX`), `spec/architecture.md` (and `spec/system-design.md` strictly optional if present), `spec/roadmap.md`, PROFILE, `spec/deferrals.md` (if present), `spec/adr/`, `spec/security/`, 1–2 recent feature folders, source files, `spec/backlog/`. Never `spec/archive/`.

## Step 3 — Prerequisites & Step 4 — Size (agent proposes; human overrides)
Verify prerequisites are ticked and code exists; else stop.

| Size | Signals | Action |
|:---|:---|:---|
| Small | 1–2 groups, 1 module, no new dep/invariant | 1 folder (`new`: append to phase) |
| Medium | 3–5 groups, few modules | 1 folder, build group by group |
| Big | >5 groups, new subsystem, constitution edit | Break down (`sdd-replan` mode B) → spec first or `sdd-phase` |

## Step 5 — Interview (3–6 questions, recommended first; CONV §8 RTL if Arabic)
Cover open points: scope, trade-offs, conflicts, validation, size. Pre-decided items → `plan.md` with source; never guess.

## Step 6 — Write Three Files (CONV §3 / PROFILE)
Write `plan.md`, `requirements.md`, `validation.md` (`sdd-validation` Mode A) from templates.
Quality: R/NFR ↔ checks; touched `INV-XX` → fitness tests (CONV §7); small testable groups; right detail (CONV §8). `new` Small/Medium → add roadmap line only.

## Step 7 — Self-Check & Step 8 — 🛑 GATE 1
Check: no code touched, 3 files consistent, open questions resolved/listed, roadmap edits limited to this feature.
Present size, decisions, risks, links. Changes → update specs, re-present. Approval unlocks `sdd-implement`; recommend `docs(spec): add Feature X.Y spec` + fresh context.
