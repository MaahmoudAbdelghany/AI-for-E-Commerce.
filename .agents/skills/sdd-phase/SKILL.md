---
name: sdd-phase
description: Default Spec-Driven Development workflow for any project, working on an ENTIRE roadmap phase at once with 7 steps and a human stop after every step. Use when the user says "work on the next phase", "do phase N", "implement the whole phase", or "next". Runs one interview, writes phase-overview.md plus plan/requirements/validation per feature, explains the phase architecture (explaining-phase-architecture) and stops; after approval builds every feature with fresh subagents (local commit each), summarizes what/why and stops; runs phase validation and stops; explains programming and AI concepts (explaining-phase-concepts) and stops; then changelog, commit, push, and merge. No per-phase deep review: the project uses launch-review once all phases are done.
---

# sdd-phase — One Phase, Seven Steps, a Stop After Each

Rules: read `.agents/skills/sdd-conventions/SKILL.md` (CONV) and the project's `spec/sdd-profile.md` (PROFILE) first. This skill orchestrates the other skills; it doesn't replace their rules.

> **Golden rule:** after every step, 🛑 STOP and wait for an explicit approval word (CONV §5). Questions or change requests are not approval: apply them (spec first), re-present, wait. Never chain two steps in one turn.
>
> **Fresh-conversation handoff (context window hygiene):** When the user replies with an approval word at `STOP 1`–`STOP 4` to advance to the next step, complete any quick local commit required by that stop (e.g., `STOP 1` → `docs(spec): add Phase N specs`), then **start a new Antigravity conversation** for the next step using the built-in `conversations` skill (`CreateConversation` with `projectId: "$ANTIGRAVITY_PROJECT_ID"`, a clear `title` like `Phase <N> — Step <K> (<Name>)`, and a self-contained initial `prompt` listing the workspace, branch, recent commits, exact files on disk to read, target step, and next STOP gate). Reply in the current thread with `[<title>](conversation://<new-id>)` and stop. (If `ConversationService` is unavailable, give the user a ready-to-paste handoff prompt instead.)

```mermaid
flowchart TD
    P[0 Prepare: clean slate, load context, phase interview] --> S1[1 Specs per feature + architecture explanation]
    S1 --> G1{{"STOP 1: architecture review"}}
    G1 --> S3[3 Build every feature: fresh subagent + local commit]
    S3 -->|red x2 / intent change| H[HALT, ask human]
    S3 --> S4[4 Short what/why summary]
    S4 --> G2{{"STOP 2: read what was built"}}
    G2 --> S5[5 Phase validation + short results]
    S5 --> G3{{"STOP 3: validation review"}}
    G3 --> S6[6 Programming + AI concepts explanation]
    S6 --> G4{{"STOP 4: concepts read"}}
    G4 --> S7[7 Changelog, commit, push, merge]
    S7 --> G5{{"STOP 5: phase closed"}}
```

## Step 0 — Prepare (part of Step 1, no separate stop)
1. **Clean slate**: run the CONV §7 checklist. Branch `phase/<N>-<slug>` from the latest main branch, or continue it if the phase already started. Uncommitted work belonging to this phase is existing code: inspect it and fold it into the relevant feature spec. Never discard it.
2. No `spec/sdd-profile.md` or no constitution? Run `sdd-constitution` first.
3. **Load from disk**: `spec/mission.md`, `spec/tech.md`, `spec/roadmap.md` (target phase), `spec/sdd-profile.md`, optional `spec/architecture.md`, `spec/adr/`, `spec/security/`, open `spec/backlog/` items, existing feature folders of this phase, and the source files the phase will touch. Never `spec/archive/`.
4. **Phase interview (6–12 questions, in batches)**, each with a recommended answer first (use a question tool if available):
   - Batch 1, phase level: scope in/out, merging/splitting/reordering features, shared technical decisions, validation strategy (manual checks? real external calls?).
   - Batch 2, per feature: only what's genuinely open.
   - Already decided by the constitution, ADRs, or an approved spec → don't ask; record it as a decision with its source.

## Step 1 — Write the Specs, Then Explain the Architecture
1. `spec/phases/phase-<N>-<slug>/phase-overview.md` ← `templates/phase-overview.md` (in sdd-conventions).
2. For each unfinished feature: `plan.md`, `requirements.md`, `validation.md` per `sdd-feature-spec` Step 6 rules and `sdd-validation` spec mode. Update existing specs for consistency; don't rewrite what is still valid.
3. Cross-check: no scope overlap; interfaces between features are defined; every requirement is traced to validation. Roadmap edits stay within this phase's section and are listed for the human.
4. **Explain the architecture** with the `explaining-phase-architecture` skill (planned-phase mode: grounded in the specs just written plus the existing code they touch). Deliver it as an artifact.
5. **Sensitive areas**: if any feature touches PROFILE "Sensitive Areas", add a clearly marked warning section to the explanation listing those files and the extra care taken. They stay in phase mode; feature mode only if the human explicitly asks.

## Step 2 — 🛑 STOP 1: Architecture & Spec Review
Present briefly (conversation language): phase goal, feature order, key shared and per-feature decisions, risks, stop conditions, links to the specs and the architecture artifact. Changes → update the overview, all affected specs, and the architecture explanation consistently, then present again. After approval: local commit `docs(spec): add Phase N specs`.

## Step 3 — Build Every Feature (no stops between features)
For each feature, in order:
1. **Launch a fresh subagent** (same capabilities and workspace) with a prompt like:
   > Implement Feature X.Y with the `sdd-implement` skill and `sdd-validation` execute mode. Spec: `spec/features/<folder>/`. Phase context: `spec/phases/<phase>/phase-overview.md`. Profile: `spec/sdd-profile.md`. Read everything from disk. Stay strictly in scope. Do NOT commit, push, or tick the roadmap. If validation stays red after 2 fix attempts, or the fix needs a change to intent, scope, or a `tech.md` invariant, STOP and report. Return: files changed, R-ID coverage, validation evidence, spec edits, open issues, and a 2–4 line "what and why" summary.
2. **Verify, don't trust**: re-run the targeted tests plus lint (PROFILE commands), compare `git diff --stat` against `plan.md` "Expected Files", and confirm validation results are filled in.
3. **Green** → tick the roadmap box, set `plan.md` Status to Committed, local commit (no push): `feat(<scope>): implement Feature X.Y <title>`. Log it in the overview Execution Log.
4. **Red after 2 attempts, or intent/scope/invariant change needed** → 🛑 HALT the phase. Report the options, each with a recommendation. Committed features stay. Resume after the human decides (spec first).
5. Out-of-scope ideas → `sdd-research-backlog`.

## Step 4 — 🛑 STOP 2: What Was Built and Why
Reply **in the conversation, briefly** (no artifact), per feature: what was done, why (linked to R-IDs / decisions), the most important files as clickable links, spec edits made during the build, and a ⚠️ line for any sensitive-area files touched. End with `git log --oneline <main>..HEAD`. Then stop so the human can read the code and the summary. Changes requested → `fix(...)` commits (spec first if intent changes), re-verify, present again.

## Step 5 — Phase Validation, Then 🛑 STOP 3
1. Run overview §5 Phase-Level Integration Validation in full: end-to-end scenarios across features, the full test suite, lint / format / type / build, and PROFILE extra gates. Use only real PROFILE commands; an unavailable tier is `Not Applicable` with a justification.
2. Fix failures as `fix(...)` commits (spec first if intent changes) and re-run until green. Red after 2 attempts or an intent change → HALT as in Step 3.4.
3. Record results (command, counts, pass/fail) in overview §5 and set Status to `Validated`.
4. Present briefly: what was checked, the results, fixes made, and the exact manual-check commands for the human. Stop.

## Step 6 — Concepts Explanation, Then 🛑 STOP 4
Run the `explaining-phase-concepts` skill on the implemented phase: the programming concepts and AI topics actually used in this phase's code, each with the 4 mandatory parts. Deliver it as an artifact, point the human to it briefly, and stop.

## Step 7 — Changelog, Commit, Push, Merge, Then 🛑 STOP 5
1. `sdd-changelog` (per feature + phase summary) → commit `docs(changelog): add Phase N release notes`.
2. Make sure the tree is clean and every phase change is committed (the roadmap ticks, overview Status, spec edits).
3. `git push -u origin phase/<N>-<slug>` (skip if there is no remote; report it).
4. Merge per PROFILE merge style (PR preferred; otherwise `git merge --no-ff`, then push the main branch). Set the overview Status to `Merged` (commit + push).
5. Short retrospective in the reply (what went well, spec gaps, process friction → `sdd-replan` mode E candidates) plus a quick `sdd-replan` mode A check of the next phase.
6. If this was the **last roadmap phase**, recommend running `launch-review` before going live. Otherwise recommend a fresh context for the next phase. Stop.

## Not in This Workflow
- No per-feature or per-phase deep review: quality is covered by verification in Step 3, phase validation in Step 5, and `launch-review` after all phases. `sdd-review` runs only if the human explicitly asks.
- No `phase-review.md`: validation evidence lives in overview §5 and the Execution Log.
