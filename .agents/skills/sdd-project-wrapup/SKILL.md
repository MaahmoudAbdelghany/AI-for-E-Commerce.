---
name: sdd-project-wrapup
description: End-of-project comprehensive learning wrap-up that runs once after ALL roadmap phases are merged and BEFORE launch-review. Runs in two gated steps with a human stop after each: (1) explains the full implemented architecture across all phases, folders, and files using explaining-phase-architecture, and (2) extracts and explains all major programming concepts and AI topics implemented across the entire project using explaining-phase-concepts. Saves every guide both as an Artifact and permanently under spec/guides/. Use when all roadmap phases are complete, before running launch-review, or when the user asks for the final full-project architecture and concepts wrap-up.
---

# sdd-project-wrapup — Full Project Architecture & Concepts (Before Launch Review)

Rules: read `.agents/skills/sdd-conventions/SKILL.md` (CONV) and the project's `spec/sdd-profile.md` (PROFILE) first.

> **Place in the SDD lifecycle:** runs **once**, after the **last roadmap phase** is merged (`sdd-phase` Step 6) and **before** `launch-review`. It gives the human complete end-to-end mastery of the entire implemented codebase—every phase, folder, file, programming concept, and AI topic—before moving to pre-launch verification.
>
> **Golden rule:** after every step, 🛑 STOP and wait for an explicit approval word (CONV §5). Never chain Step 1 and Step 2 in one turn.
>
> **Fresh-conversation handoff (context window hygiene):** When the user replies with an approval word at `STOP 1` to advance to Step 2, complete the Step 1 commit (`docs(guides): add final project architecture guide`), then **start a new Antigravity conversation** for Step 2 using the built-in `conversations` skill (`CreateConversation` with `projectId: "$ANTIGRAVITY_PROJECT_ID"`, title `Project Wrap-Up — Step 2 (Final Concepts Guide)`, and a self-contained initial prompt pointing to the workspace, branch, `spec/guides/project-final-architecture.md`, and Step 2 instructions). Reply with `[<title>](conversation://<new-id>)` and stop.

```mermaid
flowchart TD
    P["0 Prepare: verify clean tree + load specs & codebase map"] --> S1["1 Full Project Architecture (all phases, folders, files)<br/>via explaining-phase-architecture"]
    S1 --> G1{{"STOP 1: architecture guide reviewed"}}
    G1 --> S2["2 Full Project Programming & AI Concepts (all phases)<br/>via explaining-phase-concepts"]
    S2 --> G2{{"STOP 2: concepts guide reviewed → ready for launch-review"}}
```

## Step 0 — Prepare (part of Step 1, no separate stop)
1. **Clean slate**: check `git status --short` and current branch (typically the latest main branch after all roadmap phases are merged, or a dedicated `docs/project-wrapup` branch if preferred by PROFILE). Never discard uncommitted work.
2. **Verify roadmap completion**: read `spec/roadmap.md` to confirm all in-scope phases are implemented (if some phases are still open, warn the human and confirm whether to cover completed phases only or wait).
3. **Load from disk**: `spec/mission.md`, `spec/tech.md`, `spec/architecture.md`, `spec/roadmap.md`, `spec/sdd-profile.md`, `spec/phases/*/phase-overview.md`, `spec/guides/project-kickoff-architecture.md` (if present), and map the real repository directory tree. Never rely on chat memory.

## Step 1 — Full Project Architecture Across All Phases, Then 🛑 STOP 1
1. Run `explaining-phase-architecture` in **Project-End Mode (Whole Project, All Phases Implemented)** grounded strictly in the real codebase on disk:
   - Cover the **entire system goal & end-to-end architecture** (how every layer and phase connects from user input to final output, with a system-wide Mermaid diagram).
   - Walk through **every roadmap phase** and how it fits into the complete system (and briefly note key evolutions from `spec/architecture.md` / kickoff plan if applicable).
   - Provide a complete **Folders Breakdown** and **File-by-File Breakdown** across the real project codebase with clickable `file:///` links (inspect every relevant folder and file on disk—never guess or skip).
2. **Dual Delivery**:
   - Deliver as a formatted Markdown **Artifact** in the Artifacts tab.
   - Save a permanent copy to `spec/guides/project-final-architecture.md`.
3. Present a brief summary in the conversation language with clickable links to the saved guide, and **🛑 STOP 1**.
4. Apply any requested clarifications or fixes to both the Artifact and `spec/guides/project-final-architecture.md`. After approval: commit `docs(guides): add final project architecture guide`, then hand off Step 2 to a fresh conversation.

## Step 2 — Full Project Programming & AI Concepts Across All Phases, Then 🛑 STOP 2
1. Run `explaining-phase-concepts` in **Project-End Mode (Whole Project, All Phases Implemented)** grounded strictly in the real implemented code across all phases (read `spec/roadmap.md`, `spec/guides/project-final-architecture.md`, and inspect the actual source files on disk):
   - Extract **all major Programming Concepts** and **all major AI Topics & Concepts** practiced across the entire project (organizing clearly by concept, noting which phase(s) and real files implement each one with clickable `file:///` links).
   - Strictly follow the mandatory **4-step ordered structure** for **every single concept** (1. ما هو المفهوم وشرحه ببساطة مع مثال للتوضيح ← 2. لماذا نستخدم هذا المفهوم ومتى نستخدمه؟ ← 3. الملخص ← 4. الدروس المستفادة من هذا المفهوم).
2. **Dual Delivery**:
   - Deliver as a formatted Markdown **Artifact** in the Artifacts tab.
   - Save a permanent copy to `spec/guides/project-final-concepts.md`.
3. Present a brief summary in the conversation language with clickable links to the saved guide, and **🛑 STOP 2**.
4. Apply any requested additions or clarifications to both the Artifact and `spec/guides/project-final-concepts.md`. After approval: commit `docs(guides): add final project concepts guide` (and push/merge if on a separate branch).
5. Recommend running **`launch-review`** in a fresh conversation as the next step before going live. Stop.

## Rules
- Never modify application code, tests, or `spec/tech.md` invariants inside this skill. If reading the codebase reveals a real bug or gap, note it for `sdd-research-backlog` or `launch-review`.
- Always preserve strict Arabic `RTL` formatting rules from `explaining-phase-architecture` and `explaining-phase-concepts`.
