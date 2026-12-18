---
name: sdd-phase
description: Default SDD workflow for a roadmap phase (6 steps, 4 stops): specs (STOP 1), builds + demo & sensitive diff (STOP 2), validation + Mini-Launch-Gate + walkthrough (STOP 3), metric check, Early Internal Launch & merge (STOP 4).
---

# sdd-phase — One Phase, Six Steps, Four Stops

Rules: `.agents/skills/sdd-conventions/SKILL.md` (CONV §0–§9) + `spec/sdd-profile.md` (PROFILE).

> **Golden rule:** 🛑 STOP after each step for approval (CONV §5); revisions update specs first (CONV §2). Never chain steps.
> **Fresh handoff:** On `STOP 1`–`STOP 3` approval, do any stop commit, start a conversation via `conversations` (`CreateConversation`, `$ANTIGRAVITY_PROJECT_ID`, title `Phase <N> — Step <K>`, prompt with workspace/branch/commits/files/step/STOP), link `[<title>](conversation://<id>)`, stop (or pasteable prompt).

## Step 0 — Prepare (part of Step 1)
1. **Clean slate (CONV §9):** checkout `phase/<N>-<slug>` from main (CONV §4); fold uncommitted phase work into specs. Missing profile/constitution → `sdd-constitution`.
2. **Load:** `spec/mission.md`, `spec/tech.md`, `spec/architecture.md` (`spec/system-design.md` strictly optional if present), `spec/roadmap.md`, PROFILE, `spec/deferrals.md` (if present), `spec/adr/`, `spec/security/`, `spec/backlog/`, phase folders, touched files (never `spec/archive/`).
3. **Interview (6–12 batched questions, rec first; CONV §8 RTL if Arabic):** Batch 1 (scope, order, shared decisions, canary); Batch 2 (open feature items).

## Step 1 — Specs & Step 2 — 🛑 STOP 1: Spec Review
1. Write `spec/phases/phase-<N>-<slug>/phase-overview.md` (`templates/phase-overview.md`) + `plan.md`, `requirements.md`, `validation.md` per unfinished feature (`sdd-feature-spec` Step 6 + `sdd-validation` Mode A).
2. Cross-check: no overlap, interfaces, R/NFR ↔ checks, `INV-XX` → fitness tests (CONV §7); list Sensitive Areas in `phase-overview.md`. Roadmap edits stay in-phase.
3. **STOP 1:** present goal, order, decisions, risks, stops, ⚠️ sensitive areas, links. Approval → `docs(spec): add Phase N specs`.

## Step 3 — Build Every Feature (no stops between)
1. **Fresh subagent** per feature (`sdd-implement`, `problem-solving`, `sdd-validation` Mode B):
   > Build Feature X.Y from `spec/features/<folder>/`, `phase-overview.md`, PROFILE, `spec/tech.md`, `spec/architecture.md`. Stay in scope. Under CONV §6 Risk-Based Rigor, fix 100% of Floor & Majors via `problem-solving` + `sdd-validation` (Mode B + Strict Rules), sync specs, never self-defer Minors. No commit/push/tick. Red x2 / intent change → STOP. Return: files, R-IDs, validation, spec edits, open issues, summary, `Problems Solved` (`None (0 real problems)` if none).
2. **Verify:** run targeted tests + lint (PROFILE), check `git diff --stat` vs `plan.md`, check `Problems Solved`; fix gaps via `problem-solving`.
3. **Green** → tick roadmap, `plan.md` `Committed`, commit `feat(<scope>): implement Feature X.Y <title>`, update Execution Log. Red x2 / intent → 🛑 HALT. Out-of-scope → `sdd-research-backlog`.

## Step 4 — 🛑 STOP 2: Build Summary, Live Demo & Sensitive Diff
1. Log build `Problems Solved` in `phase-overview.md` (consolidated at STOP 3 if `>= 1` problem across Step 3+5 and tier != `Lightweight`).
2. **Live Demo:** runnable stakeholder prompt/script (UI or CLI/API).
3. **Human Diff Sample (`Standard`/`Critical`):** if Sensitive Areas changed, show diff snippet (`git diff <base>..<sha> -- <path>` + link) for >= 1 Sensitive Area file.
4. Present per-feature what/why (R-IDs), links, spec edits, ⚠️ sensitive areas, problem count, `git log --oneline <main>..HEAD`; stop.

## Step 5 — Phase Validation + Phase Mini-Launch-Gate, Then 🛑 STOP 3
1. Run `phase-overview.md §4` validation (full suite, lint/type/build, extra gates; N/A needs technical reason, `sdd-validation` Rule 2).
2. **Phase Mini-Launch-Gate (`Standard`/`Critical`; skipped/abbreviated on `Lightweight`, CONV §0):**
   - **(a) Scoped 5-Lens Check:** run all 5 read-only lenses (`launch-review/references/review-checklists.md`: Security/Privacy, AI Quality/Safety, Reliability/Perf/Cost, Operations/Release, Product/Legal/Docs) on `git diff <main>..HEAD` (untouched `N/A` + 1-line reason; Cross-Family Model Reviewer CONV §7 for Security/Cost/Arch if configured).
   - **(b) Live Canary Pulse:** if touching LLM/search/APIs, run 3–5 real requests within PROFILE `Phase Canary Wallet` (default `$0.50`); log latency/cost/grounding.
   - **(c) CI Arbiter & Fitness (CONV §7):** confirm green remote CI on commit SHA (if configured), run `INV-XX` Fitness Tests + Mutation Testing on touched Sensitive Areas (rec `Standard`, req `Critical`).
3. **Remediate (CONV §6):** fix via `problem-solving` (`sdd-validation` Mode B + Strict Rules per `fix(...)` commit, L2 regression + arch diff). Fix 100% of Floor & Majors in-stage; Minors need human approval in `spec/deferrals.md` (`uv run --no-project python .agents/skills/sdd-conventions/scripts/check_skills_consistency.py --deferrals spec/deferrals.md --cap <N>`). Red x2 / intent → HALT.
4. **Consolidated Walkthrough (<= 1/phase):** if `>= 1` problem in Step 3+5 AND tier != `Lightweight`, run `problem-solving` Step 5 once → Artifact + `spec/phases/phase-<N>-<slug>/walkthrough-ar.md` (linked in `phase-overview.md §4`) + chat table; else skip (`None (0 problems)`).
5. Update `phase-overview.md §4`, Status `Validated`, present results + walkthrough + manual checks; stop.

## Step 6 — Changelog, Metric, Early Launch, Merge, Then 🛑 STOP 4
1. `sdd-changelog` → `docs(changelog): add Phase N release notes`.
2. **Business Metric & Kill/Pivot:** record >= 1 business/user metric vs `spec/mission.md` hypothesis; check Kill/Pivot Criteria (`sdd-replan` Mode C if breached).
3. **Early Internal Launch:** right after first value phase (not final phase), launch to 5–10 internal testers under closed-beta controls.
4. Clean tree; push `phase/<N>-<slug>` & merge per PROFILE (with approval, CONV §4/§5); Status `Merged`.
5. Retrospective + `sdd-replan` Mode A. Last phase → `sdd-project-wrapup` before `launch-review` (`sdd-operate` post-launch); else fresh context; stop.

## Not in This Workflow
- Project-wide explanations (`explaining-phase-*`) run at start (`sdd-constitution`) and end (`sdd-project-wrapup`), or on request.
- `sdd-review` is feature/explicit only; phase quality uses Step 5 Phase Mini-Launch-Gate (no `phase-review.md`).
