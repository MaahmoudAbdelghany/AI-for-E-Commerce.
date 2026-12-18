---
name: sdd-project-wrapup
description: End-of-project wrap-up after all roadmap phases merge and before launch-review. Two gated steps: (1) full architecture via explaining-phase-architecture, (2) all programming and AI concepts via explaining-phase-concepts. Delivers Artifacts and spec/guides/ files.
---

# sdd-project-wrapup — Full Project Architecture & Concepts

Rules: read `.agents/skills/sdd-conventions/SKILL.md` (CONV §0–§3, §8) and `spec/sdd-profile.md` first.

> **Lifecycle (CONV §1):** runs **once** after all phases merge and **before** `launch-review` Confirmation Gate (unless postponed at Stage 0).
> **Golden rule:** 🛑 STOP after every step for approval; never chain Step 1 and Step 2.
> **Fresh-conversation handoff:** After `STOP 1` approval and committing Step 1, start a new conversation via `conversations` (`CreateConversation`, `projectId: "$ANTIGRAVITY_PROJECT_ID"`, title `Project Wrap-Up — Step 2 (Final Concepts Guide)`, prompt with workspace, branch, `spec/guides/project-final-architecture.md`, and Step 2), reply `[<title>](conversation://<new-id>)`, and stop.

```mermaid
flowchart TD
    P["0 Prepare"] --> S1["1 Architecture (explaining-phase-architecture)"] --> G1{{"STOP 1"}}
    G1 --> S2["2 Concepts (explaining-phase-concepts)"] --> G2{{"STOP 2 -> launch-review"}}
```

## Step 0 — Prepare (inside Step 1, no stop)
1. **Clean slate:** check `git status --short` and branch; never silently discard work.
2. **Roadmap check:** verify all phases in `spec/roadmap.md` are done (warn if open).
3. **Load:** `spec/mission.md`, `spec/tech.md`, `spec/architecture.md`, `spec/roadmap.md`, `spec/sdd-profile.md`, `spec/phases/*/phase-overview.md`, `spec/guides/project-kickoff-architecture.md` (if present), `spec/system-design.md` (optional, if present), and real directory tree.

## Step 1 — Full Project Architecture, Then 🛑 STOP 1
1. Run `explaining-phase-architecture` (**Project-End Mode**) on disk: system goal + Mermaid, phase progression, Folders Breakdown, File-by-File Breakdown (`file:///` links).
2. **Dual Delivery:** Artifact + `spec/guides/project-final-architecture.md`.
3. Present brief summary + links, then **🛑 STOP 1**. On approval, apply edits to both, commit `docs(guides): add final project architecture guide`, and hand off Step 2.

## Step 2 — Full Project Concepts, Then 🛑 STOP 2
1. Run `explaining-phase-concepts` (**Project-End Mode**) using real files, `spec/roadmap.md`, and `spec/guides/project-final-architecture.md` with the exact 4-step Arabic order per Programming & AI concept.
2. **Dual Delivery:** Artifact + `spec/guides/project-final-concepts.md`.
3. Present brief summary + links, then **🛑 STOP 2**. On approval, apply edits, commit `docs(guides): add final project concepts guide` (push/merge if branched), and recommend **`launch-review`** in a fresh conversation.

## Rules
- Never modify app code, tests, or `spec/tech.md`; log gaps via `sdd-research-backlog` or `launch-review`.
- Enforce CONV §8 Arabic `RTL` rules.
