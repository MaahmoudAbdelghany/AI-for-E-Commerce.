---
name: explaining-phase-concepts
description: >-
  Extracts and explains the most important programming concepts and AI topics
  for the ENTIRE project (at project start in sdd-constitution or after all
  phases in sdd-project-wrapup) or for one or more specific roadmap phases
  (from spec/roadmap.md) in simplified Arabic (RTL). For every concept, it
  strictly follows 4 ordered steps: (1) what the concept is, explained simply
  with an illustrative example, (2) why we use it and when we use it, (3) a
  concise summary, and (4) key takeaways/lessons learned. Use at project start,
  at project wrap-up before launch-review, or whenever the user asks for
  programming concepts, AI topics, or lessons learned.
---

# Explaining Project & Phase Programming Concepts & AI Topics (Simplified Arabic Guide)

Use this skill whenever extracting and teaching the **most important programming concepts** and **most important AI topics** for:
- **The entire project at kickoff** (`sdd-constitution` Step 6 — core concepts the project is built on before Phase 1),
- **The entire implemented project across all phases** (`sdd-project-wrapup` Step 2 — right before `launch-review`), or
- **One or more specific phases** on explicit user request (on-demand single-phase mode).

---

## Execution Modes

### Mode A — Project-Start Mode (`sdd-constitution` Step 6 — Whole Project, Foundational Concepts)
- **Grounded in:** `spec/mission.md`, `spec/tech.md`, `spec/architecture.md`, and `spec/roadmap.md` (plus existing files in brownfield projects).
- **What to extract:** All foundational **Programming Concepts** (architectural patterns, stack paradigms, data/concurrency/API/testing/reliability patterns the project depends on) and all foundational **AI Topics & Concepts** (LLM patterns, prompting/grounding, retrieval/search, ranking/scoring, guardrails, evaluation, observability, cost/latency controls planned in the project).
- **Grounding rule:** Tie every concept's illustrative example directly to how *this project* plans to use it (referencing `spec/tech.md`, `spec/architecture.md`, and the relevant roadmap phase). Never invent unrelated textbook filler.
- **Delivery:** Deliver as an **Artifact** in the Artifacts tab **AND** save a permanent copy to `spec/guides/project-kickoff-concepts.md`.

### Mode B — Project-End Mode (`sdd-project-wrapup` Step 2 — Whole Project, All Phases Implemented)
- **Grounded in:** The **entire real implemented codebase on disk**, `spec/roadmap.md`, `spec/tech.md`, `spec/architecture.md`, and `spec/guides/project-final-architecture.md` (if present).
- **What to extract:** Every high-value **Programming Concept** and **AI Topic/Concept** actually implemented across **all roadmap phases**. Group clearly so there are no duplicate concepts across phases, mention which phase(s) use each concept, and link every practical example to its real file(s) on disk (`[filename](file:///...)`).
- **Delivery:** Deliver as an **Artifact** in the Artifacts tab **AND** save a permanent copy to `spec/guides/project-final-concepts.md`.

### Mode C — Single-Phase Mode (On-Demand)
- Runs whenever the user explicitly asks to learn the programming concepts and AI topics for a specific phase (or subset of phases) in `spec/roadmap.md`.
- Inspect the actual source files belonging to that phase on disk (or planned specs if unimplemented), extract only real concepts practiced in that phase, and deliver as an **Artifact** (save under `spec/guides/` only if asked).

*Note on non-LLM modules/phases (e.g., deterministic ranking, security, performance, or UI):* Extract the intelligent-systems math (such as Bayesian smoothing, min-max normalization, heuristic filtering), AI-ops/reliability concepts (rate limiting, spend caps, streaming/SSE, caching, circuit breakers), or AI-UX patterns (conversational state handling, explainable AI score reasons, graceful AI fallback states) present in the system, while honestly noting how they connect to the broader AI system.

---

## Mandatory Ordered Structure

Divide the explanation into **two major parts**:
1. **أولاً: أهم المفاهيم البرمجية (Programming Concepts)**
2. **ثانياً: أهم مواضيع ومفاهيم الذكاء الاصطناعي (AI Topics & Concepts)**

Inside **Part 1 (Programming Concepts)**, go through **each extracted programming concept** one by one and **strictly follow this exact 4-step order** for every single concept:

1. **ما هو المفهوم وشرحه بطريقة مبسطة مع مثال للتوضيح:**
   - **تعريف المفهوم وشرحه ببساطة:** Explain clearly **what** this programming concept is (`إيه هو المفهوم`) in plain, beginner-friendly Arabic without heavy jargon.
   - **مثال مبسط للتوضيح:** Give a dedicated, crystal-clear illustrative example (everyday analogy + simple practical/code example) to make the idea effortless to grasp, and link where it appears in the project (`[filename](file:///...)` when implemented, or the target phase/spec when planned).
2. **لماذا نستخدم هذا المفهوم ومتى نستخدمه؟**
   - **سبب الاستخدام (ليه بنستخدمه؟):** Explain clearly why we use this concept, what benefit it gives us, and what problem happens without it.
   - **توقيت الاستخدام (إمتى بنستخدمه؟):** Specify the exact situations and engineering scenarios where we should use this concept.
3. **الملخص:**
   - Provide a concise, memorable 2–3 line summary of this programming concept for quick revision.
4. **الدروس المستفادة من هذا المفهوم:**
   - List clear, practical lessons learned and takeaways (2–4 bullet points) from this programming concept.

---

Inside **Part 2 (AI Topics & Concepts)**, go through **each extracted AI topic/concept** one by one and **strictly follow the exact same 4-step order** for every single concept:

1. **ما هو المفهوم وشرحه بطريقة مبسطة مع مثال للتوضيح:**
   - **تعريف المفهوم وشرحه ببساطة:** Explain clearly **what** this AI topic or concept is (`إيه هو المفهوم`) in simple, easy-to-understand Arabic.
   - **مثال مبسط للتوضيح:** Provide a dedicated, simple illustrative example so the concept clicks immediately, and show how this project applies (or plans to apply) it, with clickable file links when implemented.
2. **لماذا نستخدم هذا المفهوم ومتى نستخدمه؟**
   - **سبب الاستخدام (ليه بنستخدمه؟):** Explain why we use this AI concept (e.g., improving accuracy, lowering token cost, reducing latency, preventing hallucinations, or increasing user trust).
   - **توقيت الاستخدام (إمتى بنستخدمه؟):** Specify when an AI engineer should use this concept in real-world AI systems.
3. **الملخص:**
   - Provide a concise, memorable 2–3 line summary of this AI concept.
4. **الدروس المستفادة من هذا المفهوم:**
   - List actionable lessons learned and engineering takeaways (2–4 bullet points) from this AI concept.

---

## Strict Arabic & Right-to-Left (`RTL`) Formatting Rules

1. **Enforce `RTL` Direction Cleanly**:
   - Wrap Arabic prose sections inside `<div dir="rtl">...</div>`.
   - Keep any fenced code blocks or `mermaid` diagrams **outside** `<div dir="rtl">` (close `</div>` before the code block and reopen `<div dir="rtl">` right after) so code renders cleanly `LTR`.
2. **Start Every Line with an Arabic Word**:
   - Every heading (`#`, `##`, `###`, `####`), paragraph, numbered item, and bullet point **must start with an Arabic word**.
   - Example: write `### المفهوم الأول: نمط الواجهات البديلة `Adapter Pattern`` rather than starting the heading with English.
3. **Prevent English-Arabic Interleaving**:
   - Write in smooth, natural Arabic and avoid scattering unnecessary English words in the middle of sentences.
   - When an English technical term, class name, library, or file name is needed, isolate it inside inline backticks (`` `...` ``) and precede it with an Arabic descriptor (`مفهوم`, `نمط`, `مبدأ`, `مكتبة`, `ملف`, `تقنية`).
   - Never place two separate un-isolated English phrases in the same Arabic clause without clear Arabic words separating them.

---

## Output Delivery & Self-Check

- **Artifact + Repo Copy**:
  - In **Project-Start Mode** (`sdd-constitution` Step 6): deliver as an **Artifact** AND save to `spec/guides/project-kickoff-concepts.md`.
  - In **Project-End Mode** (`sdd-project-wrapup` Step 2): deliver as an **Artifact** AND save to `spec/guides/project-final-concepts.md`.
  - In **Single-Phase Mode** (on-demand): deliver as an **Artifact** (unless the user explicitly asks for the full answer directly in chat).
  - Always provide a brief Arabic pointer in chat linking the artifact and saved file.
- **Self-Check Before Finishing**:
  - Did you extract both **Programming Concepts** and **AI Topics** grounded in the real project specs/code?
  - Does **every single programming concept** and **every single AI concept** strictly follow the exact 4-step order: **(1) ما هو المفهوم وشرحه بطريقة مبسطة مع مثال للتوضيح**, **(2) لماذا نستخدم هذا المفهوم ومتى نستخدمه؟**, **(3) الملخص**, and **(4) الدروس المستفادة من هذا المفهوم**?
  - Does every heading, paragraph, and bullet start with an Arabic word with clean `RTL` formatting?
