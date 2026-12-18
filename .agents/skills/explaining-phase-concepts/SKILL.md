---
name: explaining-phase-concepts
description: >-
  Extracts and explains programming concepts and AI topics for the ENTIRE project
  (kickoff in sdd-constitution or wrap-up in sdd-project-wrapup) or specific
  phases (spec/roadmap.md) in simplified Arabic (RTL). Strictly follows 4 ordered
  steps per concept: what + example, why/when, summary, lessons learned.
---

# Explaining Programming Concepts & AI Topics (Simplified Arabic)

Follow `.agents/skills/sdd-conventions/SKILL.md` (CONV §2, §8). Teach real **Programming Concepts** and **AI Topics** in plain Arabic (`RTL`) across three modes:

## Execution Modes

1. **Mode A — Project-Start (`sdd-constitution` kickoff — Foundational):**
   - **Grounded in:** `spec/mission.md`, `spec/tech.md`, `spec/architecture.md`, `spec/roadmap.md` (plus brownfield code).
   - **Extract:** Core programming patterns (stack, data, concurrency, API, tests, reliability) and AI topics (LLM patterns, prompting/grounding, retrieval/ranking, guardrails, evals, cost/latency). Tie examples to *this* project.
   - **Delivery:** **Artifact** + `spec/guides/project-kickoff-concepts.md`.

2. **Mode B — Project-End (`sdd-project-wrapup` Step 2 — All Phases):**
   - **Grounded in:** Full codebase, `spec/roadmap.md`, `spec/tech.md`, `spec/architecture.md`, `spec/guides/project-final-architecture.md` (if present).
   - **Extract:** Key Programming & AI concepts across all phases (no duplicates; note phase(s); link real files `[filename](file:///...)`).
   - **Delivery:** **Artifact** + `spec/guides/project-final-concepts.md`.

3. **Mode C — Single-Phase (On-Demand):**
   - **Grounded in:** Specific phase(s) in `spec/roadmap.md` and real files (or planned specs).
   - **Delivery:** **Artifact** (`spec/guides/` only if asked).

*Non-LLM modules:* Extract intelligent-systems math (Bayesian smoothing, normalization, heuristics), AI-ops (rate limits, spend caps, streaming/SSE, caching, circuit breakers), or AI-UX (state, explainable scores, fallbacks) and link to the AI system.

---

## Mandatory Ordered Structure

Divide into: **أولاً: أهم المفاهيم البرمجية (Programming Concepts)** and **ثانياً: أهم مواضيع ومفاهيم الذكاء الاصطناعي (AI Topics & Concepts)**.

For **EVERY** concept in **BOTH** parts, follow this exact **4-step order**:

1. **ما هو المفهوم وشرحه بطريقة مبسطة مع مثال للتوضيح:**
   - **تعريف المفهوم وشرحه ببساطة:** Plain Arabic (`إيه هو المفهوم`) without heavy jargon.
   - **مثال مبسط للتوضيح:** Everyday analogy + practical/code example grounded in this project (`[filename](file:///...)` or planned phase/spec).
2. **لماذا نستخدم هذا المفهوم ومتى نستخدمه؟**
   - **سبب الاستخدام (ليه بنستخدمه؟):** Benefits (accuracy, cost/latency, reliability, maintainability) and failure without it.
   - **توقيت الاستخدام (إمتى بنستخدمه؟):** Exact engineering scenarios for using it.
3. **الملخص:** Concise 2–3 line revision summary.
4. **الدروس المستفادة من هذا المفهوم:** 2–4 actionable engineering takeaways.

---

## Arabic RTL Rules (CONV §8) & Self-Check

- **RTL Isolation:** Wrap Arabic prose in `<div dir="rtl">...</div>`; place code/`mermaid` fences **outside**.
- **Arabic Start:** Every heading, paragraph, numbered item, and bullet starts with an Arabic word (e.g., `### المفهوم الأول: نمط \`Adapter\``).
- **No Interleaving:** Put English names/paths in backticks preceded by an Arabic descriptor (`مفهوم`, `نمط`, `مبدأ`, `مكتبة`, `ملف`, `تقنية`); never two un-isolated English phrases in one Arabic clause.
- **Self-Check:** Deliver Artifact + repo file + brief Arabic pointer; verify both parts grounded in real specs/code, exact 4-step order per concept, and CONV §8 RTL compliance.
