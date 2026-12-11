---
name: explaining-phase-architecture
description: >-
  Explains the architecture of the ENTIRE project (at project start in sdd-constitution
  or after all phases in sdd-project-wrapup) or one or more specific roadmap phases
  (from spec/roadmap.md) in simplified Arabic (RTL). Covers the system/phase goal,
  step-by-step architecture flow with Mermaid diagrams, every folder and its
  responsibility, and every file inside each folder in simple terms. Use at project
  start, at project wrap-up before launch-review, or whenever the user asks to explain
  the project's or a phase's architecture, folders, or files.
---

# Explaining Project & Roadmap Phase Architecture (Simplified Arabic Guide)

Use this skill whenever explaining the **architecture**, **folders**, and **files** of:
- **The entire project at kickoff** (`sdd-constitution` Step 6 — planned architecture before Phase 1),
- **The entire implemented project across all phases** (`sdd-project-wrapup` Step 1 — right before `launch-review`), or
- **One or more specific phases** on explicit user request (on-demand single-phase mode).

---

## Execution Modes

### Mode A — Project-Start Mode (`sdd-constitution` Step 6 — Whole Project, Planned)
- **Grounded in:** `spec/mission.md`, `spec/tech.md`, `spec/architecture.md`, and `spec/roadmap.md` (plus existing source files in brownfield projects).
- **What to cover:**
  1. **الفكرة العامة والهدف من المشروع:** What the product does, the problem it solves, and a simple everyday analogy.
  2. **المعمارية الشاملة للمشروع خطوة بخطوة:** Full end-to-end flow across all planned layers/components from user input to final output, with a clean system-wide `mermaid` diagram, plus how the roadmap phases build this architecture progressively.
  3. **المجلدات والطبقات المخطط لها:** Every planned top-level folder/layer from `spec/architecture.md` and `spec/tech.md` — what it owns and why it exists.
  4. **أهم المكونات والملفات الرئيسية المخطط لها:** Major modules/files planned inside each folder (clearly marked as **مخطط له** unless already present in a brownfield repo, with clickable links for existing files and backticks for planned paths).
- **Delivery:** Write as an **Artifact** in the Artifacts tab **AND** save a permanent copy to `spec/guides/project-kickoff-architecture.md`.

### Mode B — Project-End Mode (`sdd-project-wrapup` Step 1 — Whole Project, All Phases Implemented)
- **Grounded in:** The **real implemented codebase on disk**, `spec/roadmap.md`, `spec/architecture.md`, and `spec/phases/*/phase-overview.md`. Inspect every real directory and file on disk—never guess or skip.
- **What to cover:**
  1. **الفكرة العامة للمشروع الكامل وخريطة المراحل:** The big picture of the finished system and how every roadmap phase contributes a piece of the final product (plus a short note on any notable architecture evolutions since kickoff, if `spec/guides/project-kickoff-architecture.md` exists).
  2. **شرح المعمارية الشاملة للمشروع خطوة بخطوة:** Complete end-to-end journey of a request/workflow across all implemented phases and layers, reinforced with a clean system-wide `mermaid` diagram (and phase-level mini-diagrams where helpful).
  3. **شرح مجلدات المشروع بالكامل (Folders Breakdown):** Every real folder in the codebase (grouped cleanly by layer/domain/phase), explaining **مسؤول عن إيه؟** and **بيعمل إيه؟**.
  4. **شرح كل ملف داخل كل مجلد بالتفصيل المبسط (File-by-File Breakdown):** Organized folder by folder, covering every relevant source/config/infra file in the project with **مسؤول عن إيه؟**, **بيعمل إيه خطوة بخطوة؟**, which phase introduced/extended it, and a clickable `file:///` Markdown link.
- **Delivery:** Write as an **Artifact** in the Artifacts tab **AND** save a permanent copy to `spec/guides/project-final-architecture.md`.

### Mode C — Single-Phase Mode (On-Demand)
- Runs whenever the user explicitly asks to explain a specific phase (or subset of phases) from `spec/roadmap.md`.
- Ground in `spec/roadmap.md`, `spec/architecture.md`, `spec/phases/<phase>/phase-overview.md`, and either the real directories on disk (**implemented phase**) or the planned specs (**planned phase**, clearly marked as not yet implemented).
- Follow the 4-part pedagogical structure below for each requested phase, and deliver as an **Artifact** (save under `spec/guides/` only if the user asks).

---

## Mandatory 4-Part Pedagogical Structure

Explain in **simple, clear, jargon-free Arabic** using relatable mental models so the reader understands the big picture and every moving piece without confusion:

#### القسم الأول: الفكرة العامة والهدف
- Explain in 2–4 simple sentences what the project (or phase) builds, why it is needed, and give a quick everyday analogy if helpful.

#### القسم الثاني: شرح المعمارية خطوة بخطوة (Step-by-Step Architecture)
- Walk through how the system (or phase) works **step by step from start to finish** (numbered steps `1 -> 2 -> 3 ...`).
- Show how an input, request, or data item enters the components, what happens at each station along the way, and what the final output looks like.
- Include a clean `mermaid` diagram (`flowchart TD` or `sequenceDiagram`, quoting any node labels that contain parentheses or special characters) to visually reinforce the step-by-step flow.

#### القسم الثالث: شرح المجلدات (Folders Breakdown)
- List **every folder** owned by the project (or phase).
- For each folder, explain in simple words:
  - **مسؤول عن إيه؟** (What role/layer it represents in the architecture).
  - **بيعمل إيه؟** (Why its files are grouped together and what overall job this folder handles).

#### القسم الرابع: شرح كل ملف داخل كل مجلد بالتفصيل المبسط (File-by-File Breakdown)
- Organize this section **folder by folder**.
- Under each folder, list **every relevant file** inside it (do not skip files; if `__init__.py` only re-exports symbols or marks a package, explain that briefly in one simple line).
- For **each file**, explain clearly and simply:
  - **مسؤول عن إيه؟** (Its core responsibility and single purpose).
  - **بيعمل إيه خطوة بخطوة؟** (What happens inside it in plain Arabic, plus how it interacts with neighboring files).
  - Include a clickable Markdown link to the file using its basename and an absolute `file:///` forward-slash path with spaces encoded as `%20` (e.g., `[models.py](file:///<absolute/path/to/repo>/src/domain/models.py)`) whenever the file exists on disk. For planned files that do not exist yet, write the path in backticks without a link.

---

## Strict Arabic & Right-to-Left (`RTL`) Formatting Rules

1. **Enforce `RTL` Direction Cleanly**:
   - Wrap Arabic prose sections inside `<div dir="rtl">...</div>`.
   - Place fenced code blocks and `mermaid` diagrams **outside** `<div dir="rtl">` blocks (close `</div>` before the fence and reopen `<div dir="rtl">` after it) so diagrams and code remain cleanly `LTR`.
2. **Start Every Line with an Arabic Word**:
   - Every heading (`#`, `##`, `###`), paragraph, numbered step, and bullet point **must begin with an Arabic word**.
   - Write `- **مجلد `config/`:** ...` or `- **ملف [settings.py](file:///...):** ...` — never start a bullet or heading directly with an English identifier or backtick.
3. **Prevent English-Arabic Interleaving**:
   - Use natural Arabic words wherever possible, and explain technical concepts in plain Arabic.
   - Whenever an English file name, folder path, class, or tool name is needed, wrap it in inline backticks (`` `...` ``) and precede it with an Arabic descriptor (`مجلد`, `ملف`, `فئة`, `دالة`, `واجهة`, `طبقة`).
   - Never place two separate un-isolated English phrases in the same Arabic clause without clear Arabic words separating them.

---

## Output Delivery & Validation Checklist

- **Artifact + Repo Copy**:
  - In **Project-Start Mode** (`sdd-constitution` Step 6): deliver as an **Artifact** AND save to `spec/guides/project-kickoff-architecture.md`.
  - In **Project-End Mode** (`sdd-project-wrapup` Step 1): deliver as an **Artifact** AND save to `spec/guides/project-final-architecture.md`.
  - In **Single-Phase Mode** (on-demand): deliver as an **Artifact** (unless the user explicitly asks for the full text directly in chat).
  - Always reply briefly in Arabic pointing the user to the artifact and saved file link.
- **Self-Check Before Finishing**:
  - Did you inspect the actual directory contents and specs on disk so no folder or file was missed or hallucinated?
  - Does the guide cover all 4 sections: **(1) Goal**, **(2) Step-by-Step Simplified Architecture + Mermaid**, **(3) Every Folder's Responsibility**, and **(4) Every File Inside Each Folder**?
  - Does every heading, paragraph, and list item start with an Arabic word, with code/Mermaid fences isolated outside `<div dir="rtl">`?
