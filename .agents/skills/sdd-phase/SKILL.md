---
name: sdd-phase
description: Default Spec-Driven Development workflow for any project, working on an ENTIRE roadmap phase at once with 6 steps and 4 human stops. Use when the user says "work on the next phase", "do phase N", "implement the whole phase", or "next". Runs one interview, writes phase-overview.md plus plan/requirements/validation per feature and stops for spec review; after approval builds every feature with fresh subagents (local commit each, 100% of real failures resolved via problem-solving + sdd-validation), summarizes what/why (+ build walkthrough when problems occurred) and stops; runs phase validation (100% in-stage problem-solving + validation walkthrough when problems occurred) and stops; then changelog, commit, push, and merge. Project-wide architecture and concepts explanations live at project start (sdd-constitution) and project end (sdd-project-wrapup before launch-review), not inside each phase.
---

# sdd-phase — One Phase, Six Steps, Four Stops

Rules: read `.agents/skills/sdd-conventions/SKILL.md` (CONV) and the project's `spec/sdd-profile.md` (PROFILE) first. This skill orchestrates the other skills; it doesn't replace their rules.

> **Golden rule:** after every step, 🛑 STOP and wait for an explicit approval word (CONV §5). Questions or change requests are not approval: apply them (spec first), re-present, wait. Never chain two steps in one turn.
>
> **Fresh-conversation handoff (context window hygiene):** When the user replies with an approval word at `STOP 1`–`STOP 3` to advance to the next step, complete any quick local commit required by that stop (e.g., `STOP 1` → `docs(spec): add Phase N specs`), then **start a new Antigravity conversation** for the next step using the built-in `conversations` skill (`CreateConversation` with `projectId: "$ANTIGRAVITY_PROJECT_ID"`, a clear `title` like `Phase <N> — Step <K> (<Name>)`, and a self-contained initial `prompt` listing the workspace, branch, recent commits, exact files on disk to read, target step, and next STOP gate). Reply in the current thread with `[<title>](conversation://<new-id>)` and stop. (If `ConversationService` is unavailable, give the user a ready-to-paste handoff prompt instead.)

```mermaid
flowchart TD
    P[0 Prepare: clean slate, load context, phase interview] --> S1[1 Specs per feature + phase overview]
    S1 --> G1{{"STOP 1: spec review"}}
    G1 --> S3[3 Build every feature: fresh subagent + local commit]
    S3 -->|red x2 / intent change| H[HALT, ask human]
    S3 --> S4[4 What/why summary + build walkthrough if problems]
    S4 --> G2{{"STOP 2: read what was built"}}
    G2 --> S5[5 Phase validation + problem-solving + walkthrough]
    S5 --> G3{{"STOP 3: validation review"}}
    G3 --> S6[6 Changelog, commit, push, merge]
    S6 --> G4{{"STOP 4: phase closed"}}
```

## Step 0 — Prepare (part of Step 1, no separate stop)
1. **Clean slate**: run the CONV §7 checklist. Branch `phase/<N>-<slug>` from the latest main branch, or continue it if the phase already started. Uncommitted work belonging to this phase is existing code: inspect it and fold it into the relevant feature spec. Never discard it.
2. No `spec/sdd-profile.md` or no constitution? Run `sdd-constitution` first.
3. **Load from disk**: `spec/mission.md`, `spec/tech.md`, `spec/roadmap.md` (target phase), `spec/sdd-profile.md`, `spec/architecture.md`, `spec/adr/`, `spec/security/`, open `spec/backlog/` items, existing feature folders of this phase, and the source files the phase will touch. Never `spec/archive/`.
4. **Phase interview (6–12 questions, in batches)**, each with a recommended answer first (use a question tool if available):
   - Batch 1, phase level: scope in/out, merging/splitting/reordering features, shared technical decisions, validation strategy (manual checks? real external calls?).
   - Batch 2, per feature: only what's genuinely open.
   - Already decided by the constitution, ADRs, or an approved spec → don't ask; record it as a decision with its source.

## Step 1 — Write the Specs
1. `spec/phases/phase-<N>-<slug>/phase-overview.md` ← `templates/phase-overview.md` (in sdd-conventions).
2. For each unfinished feature: `plan.md`, `requirements.md`, `validation.md` per `sdd-feature-spec` Step 6 rules and `sdd-validation` spec mode. Update existing specs for consistency; don't rewrite what is still valid.
3. Cross-check: no scope overlap; interfaces between features are defined; every requirement is traced to validation. Roadmap edits stay within this phase's section and are listed for the human.
4. **Sensitive areas**: if any feature touches PROFILE "Sensitive Areas", record those paths in `phase-overview.md` ("Sensitive areas touched") and highlight them clearly in the Step 2 summary along with the extra care planned. They stay in phase mode; feature mode only if the human explicitly asks.

## Step 2 — 🛑 STOP 1: Spec Review
Present briefly (conversation language): phase goal, feature order, key shared and per-feature decisions, risks, stop conditions, any ⚠️ sensitive-area paths touched, and clickable links to `phase-overview.md` and the feature specs. Changes → update the overview and all affected specs consistently, then present again. After approval: local commit `docs(spec): add Phase N specs`.

## Step 3 — Build Every Feature (no stops between features)
For each feature, in order:
1. **Launch a fresh subagent** (same capabilities and workspace) with a prompt like:
   > Implement Feature X.Y with the `sdd-implement`, `problem-solving`, and `sdd-validation` (execute mode) skills. Spec: `spec/features/<folder>/`. Phase context: `spec/phases/<phase>/phase-overview.md`. Profile: `spec/sdd-profile.md`. Read everything from disk. Stay strictly in scope. Fix **100%** of real verified failures/findings (including **Minors**; zero technical deferrals) using `problem-solving` + `sdd-validation` (re-running all applicable tiers + Strict Rules and keeping spec synced with code). Do NOT commit, push, or tick the roadmap. If validation stays red after 2 fix attempts, or the fix needs a change to intent, scope, or a `tech.md` invariant, STOP and report. Return: files changed, R-ID coverage, validation evidence, spec edits, open issues, a 2–4 line "what and why" summary, and a structured **`Problems Solved`** section (applying the `problem-solving` signal-to-noise bar: one entry per real root-cause cluster with symptom + `file:line`, proven root cause + evidence, atomic before/after micro-steps, executed `sdd-validation` tiers + output evidence, and lesson learned; or `None (0 real problems)` if none occurred).
2. **Verify, don't trust**: re-run the targeted tests plus lint (PROFILE commands), compare `git diff --stat` against `plan.md` "Expected Files", and confirm validation results and the **`Problems Solved`** section are filled in. Resolve any failure exposed during verification via `problem-solving` + `sdd-validation` and include it in the phase build problem log.
3. **Green** → tick the roadmap box, set `plan.md` Status to Committed, local commit (no push): `feat(<scope>): implement Feature X.Y <title>`. Log it in the overview Execution Log.
4. **Red after 2 attempts, or intent/scope/invariant change needed** → 🛑 HALT the phase. Report the options, each with a recommendation. Committed features stay. Resume after the human decides (spec first).
5. Out-of-scope ideas → `sdd-research-backlog`.

## Step 4 — 🛑 STOP 2: What Was Built and Why
1. **Aggregate all real problems solved across the phase's features** (from every Step 3 subagent return and any orchestrator verification fixes, applying the `problem-solving` signal-to-noise bar):
   - **If `>= 1` real problem was solved during Step 3:** invoke **`problem-solving` Step 5** to generate the 4-part micro-step walkthrough (using `.agents/skills/problem-solving/templates/stage-walkthrough-ar.md` when Arabic is configured in PROFILE) delivered as **BOTH**:
     - An **Artifact** (`UserFacing: true`, `RequestFeedback: false`), AND
     - A permanent repo file at `spec/phases/phase-<N>-<slug>/walkthrough-build-ar.md`, linked in `phase-overview.md`, PLUS a concise summary table and clickable link in chat.
   - **If `0` real problems occurred across all features in Step 3:** do **not** create an empty walkthrough file — state cleanly in the Build Summary that zero real problems occurred.
2. **Reply briefly in the conversation**, per feature: what was done, why (linked to R-IDs / decisions), the most important files as clickable links, spec edits made during the build, a ⚠️ line for any sensitive-area files touched, and either the concise solved-problems summary table + clickable walkthrough link or the zero-problems statement. End with `git log --oneline <main>..HEAD`. Then stop so the human can read the code and the summary. Changes requested → `fix(...)` commits (spec first if intent changes), re-verify, present again.

## Step 5 — Phase Validation, Then 🛑 STOP 3
1. Run overview §5 Phase-Level Integration Validation in full: end-to-end scenarios across features, the full test suite, lint / format / type / build, and PROFILE extra gates. Use only real PROFILE commands; an unavailable tier is `Not Applicable` with a technical justification (`sdd-validation` Rule 2).
2. **Solve 100% of failures in-stage via `problem-solving`:** any failure encountered during phase validation (full test suite, integration, build, lint, typecheck, extra gates, or manual checks) MUST be solved **100%** in-stage (including **Minors**; zero technical deferrals) via **`problem-solving`** — enforcing **`sdd-validation` Mode B + Strict Rules** on every `fix(...)` commit (spec first if intent changes), plus **Level 2 regression** (full offline PROFILE gates) and a fresh read-only subagent **architecture & invariant diff check** against `spec/tech.md`, `spec/architecture.md`, and PROFILE. Red after 2 attempts or an intent/scope/invariant change → HALT as in Step 3.4.
3. **Post-validation walkthrough:**
   - **If `>= 1` real problem was solved during Step 5:** invoke **`problem-solving` Step 5** to generate the 4-part micro-step walkthrough (using `.agents/skills/problem-solving/templates/stage-walkthrough-ar.md` when Arabic is configured in PROFILE) delivered as **BOTH** an **Artifact** (`UserFacing: true`, `RequestFeedback: false`) **AND** a permanent repo file at `spec/phases/phase-<N>-<slug>/walkthrough-validation-ar.md`, linked in `phase-overview.md §5`, PLUS a concise summary table and clickable link in chat.
   - **If `0` real problems occurred during Step 5:** skip creating an empty walkthrough file and state cleanly in `phase-overview.md §5` and chat that zero problems occurred.
4. Record results (command, counts, pass/fail, and walkthrough link or `None (0 problems)`) in `phase-overview.md §5` and set Status to `Validated`.
5. Present briefly: what was checked, the results, concise solved-problems summary table + clickable walkthrough link (or zero-problems statement), and the exact manual-check commands for the human. Stop.

## Step 6 — Changelog, Commit, Push, Merge, Then 🛑 STOP 4
1. `sdd-changelog` (per feature + phase summary) → commit `docs(changelog): add Phase N release notes`.
2. Make sure the tree is clean and every phase change is committed (the roadmap ticks, overview Status, spec edits, and any walkthrough files).
3. `git push -u origin phase/<N>-<slug>` (skip if there is no remote; report it).
4. Merge per PROFILE merge style (PR preferred; otherwise `git merge --no-ff`, then push the main branch). Set the overview Status to `Merged` (commit + push).
5. Short retrospective in the reply (what went well, spec gaps, process friction → `sdd-replan` mode E candidates) plus a quick `sdd-replan` mode A check of the next phase.
6. If this was the **last roadmap phase**, recommend running **`sdd-project-wrapup`** (full project architecture and programming/AI concepts guides) **before** `launch-review`. Otherwise recommend a fresh context for the next phase. Stop.

## Not in This Workflow
- No per-phase architecture explanation (`explaining-phase-architecture`) or per-phase concepts explanation (`explaining-phase-concepts`): project-wide explanations run at project start (`sdd-constitution` Step 6) and after the last phase (`sdd-project-wrapup` before `launch-review`). Both `explaining-phase-*` skills remain available anytime on explicit request for any single phase.
- No per-feature or per-phase deep review: quality is covered by verification in Step 3, phase validation in Step 5, and `launch-review` after all phases. `sdd-review` runs only if the human explicitly asks.
- No `phase-review.md`: validation evidence lives in overview §5 and the Execution Log (plus `walkthrough-build-ar.md` / `walkthrough-validation-ar.md` when real problems occurred).
