---
name: explaining-phase-concepts
description: >-
  Extracts and explains the most important programming concepts and AI topics
  for one or more roadmap phases (from spec/roadmap.md) in simplified Arabic
  (RTL). For every concept, it strictly follows 4 ordered steps: (1) what the
  concept is, explained simply with an illustrative example, (2) why we use it
  and when we use it, (3) a concise summary, and (4) key takeaways/lessons
  learned. Use when the user asks for the programming concepts, AI topics, or
  lessons learned of a phase.
---

# Explaining Phase Programming Concepts & AI Topics (Simplified Arabic Guide)

Use this skill whenever the user asks to extract and learn the **most important programming concepts** and **most important AI topics** for a specific phase (or all phases) in `spec/roadmap.md`.

> **Inside `sdd-phase` (Step 6):** this skill runs after the phase is built and validated. Extract concepts only from the code actually committed on the phase branch (`git diff <main>...HEAD --stat` lists the files), and link every example to its real file.

---

## Workflow Steps

### 1. Inspect the Roadmap & Real Phase Implementation First
Never invent generic textbook topics disconnected from the project. Before writing:

1. Read `spec/roadmap.md` (plus `spec/architecture.md` and any matching phase/feature specs under `spec/`) to identify the target phase(s).
2. Inspect the actual source files belonging to that phase on disk (or planned specs if the phase is not yet implemented) to extract the **real, high-value programming concepts and AI topics** practiced in that phase.
   - *Note on phases without direct LLM calls (e.g., deterministic ranking or UI phases)*: Extract the intelligent-systems, ranking/scoring math (such as Bayesian smoothing, min-max normalization, heuristic filtering), or AI-UX patterns (such as conversational state handling, explainable AI score reasons, graceful AI fallback states) present in that phase, while honestly noting how they connect to the broader AI system.

---

### 2. Follow the Mandatory Ordered Structure for Each Phase

For every requested phase, divide the explanation into **two major parts**:
1. **أولاً: أهم المفاهيم البرمجية في المرحلة (Programming Concepts)**
2. **ثانياً: أهم مواضيع ومفاهيم الذكاء الاصطناعي في المرحلة (AI Topics & Concepts)**

Inside **Part 1 (Programming Concepts)**, go through **each extracted programming concept** one by one and **strictly follow this exact 4-step order** for every single concept:

1. **ما هو المفهوم وشرحه بطريقة مبسطة مع مثال للتوضيح:**
   - **تعريف المفهوم وشرحه ببساطة:** Explain clearly **what** this programming concept is (`إيه هو المفهوم`) in plain, beginner-friendly Arabic without heavy jargon.
   - **مثال مبسط للتوضيح:** Give a dedicated, crystal-clear illustrative example (everyday analogy + simple practical/code example) to make the idea effortless to grasp, and link where it appears in this phase (`[filename](file:///...)` when implemented).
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
   - **مثال مبسط للتوضيح:** Provide a dedicated, simple illustrative example so the concept clicks immediately, and show how this phase applies (or plans to apply) it.
2. **لماذا نستخدم هذا المفهوم ومتى نستخدمه؟**
   - **سبب الاستخدام (ليه بنستخدمه؟):** Explain why we use this AI concept (e.g., improving accuracy, lowering token cost, reducing latency, preventing hallucinations, or increasing user trust).
   - **توقيت الاستخدام (إمتى بنستخدمه؟):** Specify when an AI engineer should use this concept in real-world AI systems.
3. **الملخص:**
   - Provide a concise, memorable 2–3 line summary of this AI concept.
4. **الدروس المستفادة من هذا المفهوم:**
   - List actionable lessons learned and engineering takeaways (2–4 bullet points) from this AI concept.

---

### 3. Strict Arabic & Right-to-Left (`RTL`) Formatting Rules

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

### 4. Output Delivery & Self-Check

- **Artifact Delivery**: Save the complete guide as a well-formatted Markdown **Artifact** in the conversation's artifact directory so the user can study and revisit it comfortably in the Artifacts tab (unless the user explicitly asks for the full answer directly in chat), then provide a brief Arabic pointer in chat.
- **Self-Check Before Finishing**:
  - Did you extract both **Programming Concepts** and **AI Topics** grounded in the phase's actual code/specs?
  - Does **every single programming concept** and **every single AI concept** strictly follow the exact 4-step order: **(1) ما هو المفهوم وشرحه بطريقة مبسطة مع مثال للتوضيح**, **(2) ليه بنستخدم المفهوم ده وإمتى بنستخدمه**, **(3) الملخص**, and **(4) الدروس المستفادة من المفهوم ده**?
  - Does every heading, paragraph, and bullet start with an Arabic word with clean `RTL` formatting?
