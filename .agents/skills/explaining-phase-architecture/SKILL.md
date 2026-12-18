---
name: explaining-phase-architecture
description: >-
  Explains the architecture of the ENTIRE project (at kickoff in sdd-constitution
  or wrap-up in sdd-project-wrapup) or specific roadmap phases (spec/roadmap.md)
  in simplified Arabic (RTL). Covers goal, step-by-step architecture with Mermaid
  diagrams, every folder's responsibility, and every file inside each folder.
---

# Explaining Project & Phase Architecture (Simplified Arabic)

Follow `.agents/skills/sdd-conventions/SKILL.md` (CONV §2, §8). Explain **architecture, folders, and files** in plain Arabic (`RTL`) across three modes:

## Execution Modes

1. **Mode A — Project-Start (`sdd-constitution` kickoff — Whole Project, Planned):**
   - **Grounded in:** `spec/mission.md`, `spec/tech.md`, `spec/architecture.md`, `spec/roadmap.md` (plus existing files in brownfield repos).
   - **Cover:** All 4 parts below for planned layers/folders/modules; mark unbuilt items **مخطط له** (backticks for planned paths; `file:///` links for existing files).
   - **Delivery:** **Artifact** + `spec/guides/project-kickoff-architecture.md`.

2. **Mode B — Project-End (`sdd-project-wrapup` Step 1 — Whole Project, Implemented):**
   - **Grounded in:** Real codebase on disk, `spec/roadmap.md`, `spec/architecture.md`, `spec/phases/*/phase-overview.md`, and `spec/guides/project-kickoff-architecture.md` (if present, noting evolutions). Inspect every real directory/file—never guess or skip.
   - **Cover:** Phase progression + all 4 parts across real folders/files with `file:///` links and phase origin.
   - **Delivery:** **Artifact** + `spec/guides/project-final-architecture.md`.

3. **Mode C — Single-Phase (On-Demand):**
   - **Grounded in:** `spec/roadmap.md`, `spec/architecture.md`, `spec/phases/<phase>/phase-overview.md`, and real folders (or planned specs marked **مخطط له**).
   - **Delivery:** **Artifact** (save in `spec/guides/` only if asked).

---

## Mandatory 4-Part Structure

Use simple, jargon-free Arabic and everyday analogies:

1. **القسم الأول: الفكرة العامة والهدف:** In 2–4 simple sentences, explain what the project/phase builds, why it matters, and a quick analogy (plus phase roles in Mode B).
2. **القسم الثاني: شرح المعمارية خطوة بخطوة:** Walk through the end-to-end flow (`1 -> 2 -> 3 ...`) from input to output, plus a `mermaid` diagram (`flowchart TD` or `sequenceDiagram`, quoting labels with parentheses/special chars).
3. **القسم الثالث: شرح المجلدات:** List **every** owned folder with:
   - **مسؤول عن إيه؟** (architectural role/layer)
   - **بيعمل إيه؟** (overall job and why files live together)
4. **القسم الرابع: شرح كل ملف داخل كل مجلد بالتفصيل المبسط:** Group by folder without skipping files (`__init__.py` may be 1 line). For **each file**, cover:
   - **مسؤول عن إيه؟** (single core purpose)
   - **بيعمل إيه خطوة بخطوة؟** (plain Arabic flow + neighbor interactions)
   - Clickable `[basename](file:///<abs/forward/path>)` (`%20` for spaces) if on disk, or backticks if planned.

---

## Arabic RTL Rules (CONV §8) & Self-Check

- **RTL Isolation:** Wrap Arabic prose in `<div dir="rtl">...</div>`; place code/`mermaid` fences **outside** `<div dir="rtl">`.
- **Arabic Start:** Every heading, paragraph, numbered item, and bullet starts with an Arabic word (e.g., `- **مجلد \`config/\`:** ...`).
- **No Interleaving:** Put English names/paths in backticks preceded by an Arabic descriptor (`مجلد`, `ملف`, `فئة`, `دالة`, `طبقة`); never place two un-isolated English phrases in one Arabic clause.
- **Self-Check:** Deliver Artifact + repo file (per mode) with a brief Arabic pointer. Verify: (1) disk/specs inspected without skipping/hallucinating files, (2) all 4 parts + Mermaid included, (3) CONV §8 RTL rules clean on every line.
