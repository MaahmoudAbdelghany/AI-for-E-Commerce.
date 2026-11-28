---
name: explaining-phase-architecture
description: >-
  Explains the architecture of one or more roadmap phases (from spec/roadmap.md)
  in simplified Arabic (RTL). Covers the phase goal, step-by-step architecture
  flow, every folder belonging to the phase and its responsibility, and every
  file inside each folder and what it does in simple terms. Use when the user
  asks to explain a phase's architecture, folders, or files from the roadmap.
---

# Explaining Roadmap Phase Architecture (Simplified Arabic Guide)

Use this skill whenever the user asks for an explanation of the **architecture**, **folders**, and **files** of a specific phase (or all phases) in `spec/roadmap.md`.

> **Inside `sdd-phase` (Step 1):** this skill runs right after the phase specs are written and before any code. Treat the phase as **planned**: ground the explanation in `spec/phases/<phase>/phase-overview.md` and each feature's `plan.md` ("Expected Files") and `requirements.md`, plus the existing files the phase will modify. Clearly mark which files are **new** and which are **modified**, and add a warning section (`تنبيه: ملفات حساسة`) listing any files that match `spec/sdd-profile.md` "Sensitive Areas". Link the artifact from the phase overview.

---

## Workflow Steps

### 1. Ground the Explanation in the Real Codebase & Specs
Never guess folder names or file responsibilities from memory. Before writing the explanation:

1. Read `spec/roadmap.md` (and `spec/architecture.md` plus any matching phase documentation under `spec/` if available) to determine the exact scope and features of the requested phase(s).
2. Check whether the phase is **already implemented** or **still planned**:
   - **Implemented phase**: List the actual directories belonging to that phase and inspect every file inside them so you know its exact responsibility, key components, and how it connects to other files.
   - **Planned (unimplemented) phase**: Explicitly tell the user that this phase is not yet implemented in code, and explain its planned step-by-step architecture, target folders, and planned files based on `spec/roadmap.md` and `spec/architecture.md`.

---

### 2. Follow the Mandatory 4-Part Pedagogical Structure (Per Phase)

Explain each requested phase in **simple, clear, jargon-free Arabic** using relatable mental models so the reader understands the big picture and every moving piece without confusion:

#### القسم الأول: الفكرة العامة والهدف من المرحلة
- Explain in 2–4 simple sentences what this phase builds, why the project needs it at this point in the roadmap, and give a quick everyday analogy if helpful.

#### القسم الثاني: شرح معمارية المرحلة خطوة بخطوة (Step-by-Step Architecture)
- Walk through how the phase works **step by step from start to finish** (numbered steps `1 -> 2 -> 3 ...`).
- Show how an input, request, or data item enters this phase's components, what happens at each station along the way, and what the final output looks like.
- Include a clean `mermaid` diagram (`flowchart TD` or `sequenceDiagram`, quoting any node labels that contain parentheses or special characters) to visually reinforce the step-by-step flow.

#### القسم الثالث: شرح المجلدات الخاصة بالمرحلة (Folders Breakdown)
- List **every folder** introduced or owned by this phase.
- For each folder, explain in simple words:
  - **مسؤول عن إيه؟** (What role/layer it represents in the architecture).
  - **بيعمل إيه؟** (Why its files are grouped together and what overall job this folder handles).

#### القسم الرابع: شرح كل ملف داخل كل مجلد بالتفصيل المبسط (File-by-File Breakdown)
- Organize this section **folder by folder**.
- Under each folder, list **every relevant file** inside it (do not skip files; if `__init__.py` only re-exports symbols or marks a package, explain that briefly in one simple line).
- For **each file**, explain clearly and simply:
  - **مسؤول عن إيه؟** (Its core responsibility and single purpose).
  - **بيعمل إيه خطوة بخطوة؟** (What happens inside it in plain Arabic, plus how it interacts with neighboring files).
  - Include a clickable Markdown link to the file using its basename and an absolute `file:///` forward-slash path with spaces encoded as `%20` (e.g., `[models.py](file:///<absolute/path/to/repo>/src/domain/models.py)`) whenever the file exists on disk. For planned files, write the path in backticks without a link.

---

### 3. Strict Arabic & Right-to-Left (`RTL`) Formatting Rules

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

### 4. Output Delivery & Validation Checklist

- **Artifact Delivery**: Because a full phase architecture + folder + file-by-file breakdown is comprehensive, write the guide as a well-structured Markdown **Artifact** in the conversation's artifact directory (unless the user explicitly asks for the full text directly in chat), then reply briefly in Arabic pointing the user to the artifact.
- **Self-Check Before Finishing**:
  - Did you inspect the actual directory contents on disk so no file in the phase's folders was missed or hallucinated?
  - Does every phase cover all 4 sections: **(1) Phase Goal**, **(2) Step-by-Step Simplified Architecture**, **(3) Every Folder's Responsibility**, and **(4) Every File Inside Each Folder**?
  - Does every heading, paragraph, and list item start with an Arabic word, with code/Mermaid fences isolated outside `<div dir="rtl">`?
