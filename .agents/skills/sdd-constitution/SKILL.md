---
name: sdd-constitution
description: Creates or regenerates a project's Spec-Driven Development constitution (spec/mission.md, spec/tech.md, spec/roadmap.md, spec/sdd-profile.md, and mandatory spec/architecture.md), then explains the full project architecture and foundational programming/AI concepts in simplified Arabic (RTL) before Phase 1 begins. Greenfield mode interviews the human; brownfield mode reverse-engineers the existing codebase, README, TODOs, git history, and old plans. Use when the user says "create the constitution", "adopt SDD in this project", "set up SDD", or "regenerate the specs", or when spec/ or spec/sdd-profile.md is missing.
---

# sdd-constitution — Mission, Tech Stack, Architecture, Roadmap, Profile & Kickoff Guides

Rules: `.agents/skills/sdd-conventions/SKILL.md` (CONV).

> The constitution captures agreement between the human and the agent, and among the humans. It is a living document; later changes go through `sdd-replan`.
>
> **Fresh-conversation handoff:** After Step 5 is approved and committed, advance to Step 6 (Project Kickoff Architecture & Core Concepts) in a fresh conversation if context is heavy, pointing to the exact constitution files on disk.

## Modes
- **Greenfield** (little or no code): interview-driven.
- **Brownfield** (existing code): discover first, then interview only for gaps.
- **Refresh** (`spec/` exists but has drifted): discover, write a drift report, then apply it via `sdd-replan` mode C.

Work on `replan/constitution` if git is available. **Never refactor application code in this skill.**

## Step 1 — Discover (brownfield / refresh)
Separate **verified facts** (with file references) from **assumptions**:
- README, manifests and lockfiles, `.env.example` (variable names only), CI workflows, Dockerfiles.
- Source layout, entry points, tests, scripts, and lint/format/type configs → the commands for the profile.
- `git log --oneline -50`, TODO/FIXME comments, issue lists, old plan documents (input only; afterwards move them to `spec/archive/` with a README note, if the human agrees).

## Step 2 — Interview (3–8 questions, each with a recommended answer)
Only what the code can't tell you: mission tone, audience, problem, out-of-scope items; stack constraints (company standards, hosting, budget, compliance); non-negotiable invariants; high-level architecture & key boundaries; sensitive areas; roadmap granularity (recommended: small phases with small features); default execution mode (phase recommended); conversation language and approval words.

## Step 3 — Write
| File | Content |
|:---|:---|
| `spec/mission.md` | Product (what), Problem (why), Target users (who), Core goal, Scope in/out, success metrics, tone |
| `spec/tech.md` | Stack table (layer · tech · version · role), numbered **testable invariants**, folder conventions, testing stack, deployment |
| `spec/architecture.md` | **Mandatory**: system architecture overview, component diagram (Mermaid), end-to-end data flows, planned folder/module structure, key boundaries & failure/fallback paths, ADR links |
| `spec/roadmap.md` | Living-document header, phases with goals, `- [ ] **Feature X.Y**: title (main paths)` in small steps; brownfield: built work is `- [x]` |
| `spec/sdd-profile.md` | From `sdd-conventions/templates/sdd-profile.md`: real commands, main branch and remote, mode, sensitive areas, review lenses, key invariants, folder pattern, language, changelog |

Also create `spec/backlog/README.md` (an empty index table). Don't add extra documents unless asked.

## Step 3.5 — Optional War Room (🛑 ask first)
After the draft is written and before the self-check, **always ask** whether to stress-test the draft with the `devils-advocate` skill, with a recommendation based on project size and risk. If accepted, run up to three sessions, **one per turn with a stop after each**: (1) Mission & Scope, (2) Tech, Architecture & Invariants, (3) Roadmap. Save each Maestro decision to `spec/decisions/NNNN-constitution-<slug>.md` and the full dialogue next to it as `...-transcript.md`. **Propose** edits to the drafted files and apply them only after the human approves. Details: [references/war-room.md](references/war-room.md).

## Step 4 — Self-Check
- [ ] The stack and commands match the repo (or the human's choices); every profile command was run once, or marked unverified.
- [ ] `spec/architecture.md` is complete, matches `tech.md` and `roadmap.md`, and defines the planned layers, folders, and end-to-end flows.
- [ ] Invariants are concrete and verifiable.
- [ ] The next roadmap item is small, with clear prerequisites.
- [ ] Facts vs assumptions are marked; assumptions are listed for the human.
- [ ] If the war room ran: every decision record has a status, and approved edits are applied consistently across files.

## Step 5 — 🛑 STOP 1: Constitution Review
Present a summary, assumptions, and open questions (conversation language). Apply corrections through the agent, keeping all constitution files (`mission.md`, `tech.md`, `architecture.md`, `roadmap.md`, `sdd-profile.md`) consistent. After approval: commit `docs(spec): establish project constitution`, then proceed to Step 6 (do not skip Step 6).

## Step 6 — Project Kickoff Architecture & Core Concepts, Then 🛑 STOP 2
Runs **after** Step 5 is approved and committed (so the guides reflect the final approved constitution, including any War Room or human-review edits):
1. **Explain the full project architecture in detail** using `explaining-phase-architecture` in **Project-Start Mode** (grounded in `spec/mission.md`, `spec/tech.md`, `spec/architecture.md`, and `spec/roadmap.md`, plus existing code in brownfield repos):
   - Deliver as an **Artifact** in the Artifacts tab.
   - Save a permanent copy to `spec/guides/project-kickoff-architecture.md`.
2. **Extract and explain all foundational programming concepts and AI topics** the project is built on using `explaining-phase-concepts` in **Project-Start Mode** (strictly following the 4-step methodology per concept):
   - Deliver as an **Artifact** in the Artifacts tab.
   - Save a permanent copy to `spec/guides/project-kickoff-concepts.md`.
3. Present brief clickable links to both guides in the conversation language and **🛑 STOP** so the human can read and absorb the project's architecture and core concepts before starting Phase 1.
4. After approval: commit `docs(guides): add project kickoff architecture and concepts guides` and ask before merging `replan/constitution` into main. Next: `sdd-phase` (default) or `sdd-feature-spec`.
