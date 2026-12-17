---
name: problem-solving
description: Structured method to diagnose and resolve any project issue (bug, failing gate, broken integration, provider/LLM/cloud/CI problem, review finding) and prove the fix didn't break anything else. Enforces zero technical deferrals (100% of real technical, security, AI-quality, operational, performance, cost, test, doc, dependency CVE, and Minor findings are fixed in-stage; only external non-technical Legal Counsel review and Commercial Vendor/Affiliate Terms sign-off belong in Legal/Commercial Track [H]). Applies a strict signal-to-noise bar, clusters findings by shared root cause across lenses, and organizes >12 open issues into dependency-ordered homogeneous waves (<=10 issues). Uses two-tier diagnosis (compact table rows for clear [A] fixes; full issue cards with 2–3 options for [A!] high-impact decision bundles, [H] human-guided fixes, and 2nd-attempt escalations), continuous streamlined [A] execution inside a stage/wave, layer- and language-isolated local commits (1–5 related issues), formal sdd-validation Mode B tiers and strict rules bound into Level 1 plus a three-level regression and architecture cadence, platform-grouped [H] verification checklists (expanding to beginner micro-steps only on demand or failure), and a mandatory 4-part micro-step walkthrough (Artifact + repo file) whenever >=1 real problem is solved. Used by launch-review, sdd-phase, and standalone when the user says "solve this problem", "fix this issue", "why is X failing", "حل المشكلة", or "اصلح الخطأ".
---

# problem-solving: Diagnose → Fix → Prove Nothing Else Broke → Document

> **Project-agnostic.** Commands, sensitive areas, invariants, approval words, and language come from `spec/sdd-profile.md` (PROFILE) when it exists; otherwise discover them from the repo and confirm uncertain ones with the human.

> **Zero Technical Deferrals Policy:** **100%** of real technical, security, AI-quality, operational, performance, cost, test, documentation, dependency CVE, and **Minor** findings are fixed in-stage. Agent-initiated deferrals of any real technical or Minor finding are **forbidden**. Only external non-technical **Legal Counsel review** and **Commercial Vendor/Affiliate Terms sign-off** belong in **`Legal/Commercial Track [H]`**. Genuinely out-of-scope product enhancement ideas (not defects) go to `spec/backlog/` via `sdd-research-backlog`.

**Inputs (from disk, not chat memory):** the issue source (review report findings, failing log, user description), PROFILE (`spec/sdd-profile.md`), `spec/tech.md` (invariants), `spec/architecture.md`, affected feature specs (`plan.md`, `requirements.md`, `validation.md`), and the code/config involved.

**Output:**
- Two-tier issue records using [templates/issue-card.md](templates/issue-card.md) — **Format A** compact rows in the caller's unified Findings table for clear `[A]` issues, and **Format B** full issue cards (`evidence/issues/<ID>.md` when the caller keeps an `evidence/` folder) for `[A!]`, `[H]`, and 2nd-attempt escalations.
- Layer- and language-isolated local Conventional Commits (`1–5` related issues per commit).
- Formal `sdd-validation` Mode B tier evidence + three-level regression and architecture diff review evidence.
- A **4-part micro-step walkthrough** built from [templates/stage-walkthrough-ar.md](templates/stage-walkthrough-ar.md) whenever **`>= 1` real problem** is solved (delivered to **both** an Artifact and the caller's permanent repo path; skipped cleanly when 0 real problems occur).

**Language:** talk to the human and write walkthroughs in the conversation language (PROFILE). For Arabic: wrap prose in `<div dir="rtl">...</div>`, keep fenced code blocks outside `<div dir="rtl">`, start every heading, paragraph, and list item with an Arabic word, and precede any required English identifier/path/command with an Arabic descriptor in backticks. Code, commits, and English spec files stay in the artifact language.

---

## 1. The Loop (per stage, wave, or standalone batch)

```mermaid
flowchart LR
  A["1. Collect, filter, cluster & order"] --> B["2. Two-tier diagnosis"]
  B --> C{"Executor?"}
  C -->|"Agent [A] (continuous)"| D["3a. Isolated commits + sdd-validation L1"]
  C -->|"High-impact [A!]"| E["3b. Decision bundles → approval → 3a"]
  C -->|"Human [H]"| F["3c. Platform checklists + auto-verify"]
  D --> G["4. L2/L3 regression & arch check"]
  E --> G
  F --> G
  G -->|"new breakage"| B
  G -->|"green"| H["5. Close & 4-part walkthrough"]
```

### Step 1 — Collect, Filter, Cluster & Order
1. **Signal-to-Noise Bar (what counts as a real problem):**
   - **Counts (must be tracked, fixed, verified, and included in the walkthrough):** every real verified finding or failure — review/inspection findings (**Blocker**, **Major**, or **Minor**), failing tests, evals, builds, lint, format, or type checks, security/integration/provider/runtime errors, regressions introduced after a fix, and `[H]` external/configuration blockers.
   - **Excluded (never logged as an issue or walkthrough entry):** trivial mid-draft typing typos caught and fixed immediately while editing before running any check, test, linter, or build.
2. **List & reuse IDs:** list every open real issue with an ID (reuse the caller's IDs, e.g. `F-07`), severity (**Blocker / Major / Minor**), stage/lens source, and the concrete evidence that proves it.
3. **Re-verify before fixing:** confirm every issue still reproduces on the current commit (re-run the failing command, re-read the cited `file:line`). Close already-fixed or non-reproducing findings immediately as `Invalid` with verification evidence — never re-fix an obsolete finding.
4. **Cross-lens root-cause clustering:** merge findings discovered across multiple lenses or areas that share one underlying root cause into a single root-cause cluster (for example, one token-accounting or sanitization defect flagged across Security, AI Quality, and Cost is tracked and fixed as one cluster). Never fragment one root cause across lenses.
5. **Triage & Wave Mode (`> 12` open issues) with Zero Technical Deferrals:**
   - When open real issues exceed **12**, organize them into dependency-ordered **homogeneous waves**, each capped at **`<= 10` issues OR one single layer-homogeneous cluster** so every wave diff stays reviewable and bisect-safe.
   - When open real issues are **`<= 12`**, a single wave suffices unless architectural layers or upstream dependencies cleanly separate them.
   - **Zero technical deferrals:** **100%** of technical, security, AI-quality, operational, performance, cost, test, doc, dependency CVE, and Minor findings enter active waves and are fixed in-stage. Never route technical items to a deferral bucket.
   - **Non-technical external track only:** route external non-technical **Legal Counsel review** and **Commercial Vendor/Affiliate Terms sign-off** to **`Legal/Commercial Track [H]`** (they do not consume code wave capacity). Route genuinely out-of-scope product enhancement ideas (not defects) to `sdd-research-backlog`.
6. **Order by dependency, then severity:** order both waves and clusters inside each wave by dependency first, then severity. Fix upstream foundations (secret/config redaction, provider connectivity/quotas, auth, timeouts, eval harness validity) before downstream symptoms (empty results, failed scenarios), because resolving the root often closes or reshapes downstream findings.

### Step 2 — Two-Tier Diagnosis & Execution Flow
**No fix without a proven root cause.** Every issue — Tier 1 or Tier 2 — must trace from visible symptom to a real, changeable cause backed by concrete evidence (failing test, log line, reproduced request, or cited `file:line`). Ask "why" until you reach what can actually be fixed. If the root cause cannot be proven offline, state what evidence is missing and how to obtain it.

Match diagnosis depth to risk and executor class (templates in [templates/issue-card.md](templates/issue-card.md)):
- **Tier 1 — Compact Row (standard, clear `[A]` issues):** record a concise one-line symptom, proven root cause with `file:line` or log evidence, chosen fix, `sdd-validation` tiers/N/A justifications, walkthrough ref, and executor `[A]` directly in the caller's unified Findings table (**Format A**). Do **not** create a standalone `evidence/issues/<ID>.md` file or a forced 3-option comparison for straightforward `[A]` fixes.
- **Tier 2 — Full Issue Card (`[A!]`, `[H]`, and 2nd-attempt escalations):** write a complete card (**Format B**, saved to `evidence/issues/<ID>.md` when the caller keeps an `evidence/` folder) explaining simply, as if to a smart non-specialist:
  - **What is the problem?** Visible symptom in one or two plain sentences.
  - **Why does it happen? (root cause)** Proven cause plus concrete evidence (and what was tried, why it failed, and what was learned on a 2nd-attempt escalation).
  - **Solutions:** 2–3 viable options with pros, cons, effort, and risk; mark the **recommended** option and why.
  - **Chosen option**, **executor & parts**, **automated verification command** (mandatory for `[H]` parts, optional for `[A!]`), **`sdd-validation` Mode B tiers & N/A justifications**, **three-level regression status**, **walkthrough ref**, and **status**.

**Streamlined Continuous `[A]` Execution Rule:** inside a stage or wave, all standard `[A]` fixes run **continuously** (diagnose → reproduce → fix → isolated commit → Level 1 `sdd-validation`) without unnecessary mid-stage approval stops. Mid-stage pauses happen **ONLY** for:
1. **`[A!]` High-impact decision bundles** — architectural/contract/invariant changes, PROFILE sensitive areas, or material product/cost trade-offs (Tier 2 card with 2–3 options).
2. **`[H]` External human-only blockers** — platform-grouped concise numbered checklist + independent automated verification command (auto-expanding into beginner micro-steps **ONLY** on user request or verification failure).
3. **Two-strike rule** — a fix fails twice → stop immediately and escalate with a Tier 2 issue card.

### Executor classification
| Class | When | Diagnosis tier & flow |
|:---|:---|:---|
| **[A] Agent fix** | Small/medium repo change with a clear fix (Blocker, Major, or Minor): no new feature, no change to a `tech.md` invariant, `architecture.md` boundary, public contract, or PROFILE sensitive area | **Tier 1** compact row → continuous agent execution without mid-stage pauses (§3a) |
| **[A!] High-impact decision** | Architectural, contract, or `tech.md` invariant change; any change in a PROFILE **sensitive area** (cloud IAM, deployment secrets, CI/CD, security boundaries, migrations); or a **material product, cost, or external-provider trade-off** | **Tier 2** full card (2–3 options) → homogeneous decision bundles, pause for approval (§3b), then execute per §3a |
| **[H] External human-only blocker** | Needs access the agent does not have: cloud consoles/accounts, LLM or search provider dashboards, keys, quotas/billing, local Docker, GitHub settings/Actions secrets, DNS, app stores, or external Legal Counsel / Commercial Vendor Terms sign-off | **Tier 2** full card → platform-grouped verification checklist (§3c) |

An issue can mix classes (e.g., the human updates a provider quota `[H]`, then the agent updates adapter config and validates it `[A]`). Split it into ordered parts inside its Tier 2 card.

### Step 3a — Continuous Agent Fix `[A]` (Isolated Commits + `sdd-validation` L1)
Run all standard `[A]` clusters in the current stage/wave continuously in dependency order, pausing only if an issue triggers `[A!]`, `[H]`, or the two-strike rule:
1. **Reproduce first:** write or identify a failing test (or scripted check) that proves the issue before modifying production code. Only when a test is genuinely impossible (docs, infra template, runbook), state the alternative verification evidence explicitly (lint, template validation, schema check, diff review).
2. **Smallest correct fix & No-Drift Sync:** remove the proven root cause cleanly while honoring `spec/tech.md` invariants and `spec/architecture.md` boundaries. **No-Drift Sync:** whenever a fix changes intended behavior, public contracts, or validation criteria, update the corresponding feature `validation.md`, `plan.md`, and/or `requirements.md` (and affected `spec/` files) in the **same commit**.
3. **Layer- and language-isolated local commits:** group **1–5 closely related issues** in the **same programming language and architectural layer** into one local Conventional Commit referencing all closed IDs, e.g. `fix(catalog): normalize market currency & review counts (F-30, F-48)`. **Never mix different languages or architectural layers** (e.g., backend + frontend + IaC/Docker/CI) in a single commit. Never push, merge, or tag here.
4. **Level 1 verification — Formal `sdd-validation` Mode B (Execute) immediately per commit:**
   Before moving to the next sub-cluster, execute every applicable tier from `.agents/skills/sdd-validation/SKILL.md` (**Mode B — Execute**) on the touched change:
   - **Tier 1 (Unit):** reproducing regression test (must now pass) + unit tests of all touched modules.
   - **Tier 2 (Integration):** mandatory whenever the fix crosses component boundaries (e.g., route → service → storage, UI → API, adapter → parser).
   - **Tier 3 (Error & Edge):** mandatory whenever the fix touches fallbacks, retries, timeouts, rate/spend limits, error handling, or input validation.
   - **Tier 6 (Manual / Visual):** for UI, UX, layout, copy/i18n, or RTL fixes, prepare exact numbered launch & visual-verification instructions for the human; **never** claim manual checks as passed without human confirmation.
   - **Tier 7 (API / CLI / App):** run non-interactive API/CLI checks with real output when the fix touches exposed endpoints or commands (ask first before anything contacting real external users or spending unapproved paid budget).
   - **`sdd-validation` Strict Rules (non-negotiable on every fix):**
     1. **Never fabricate or hollow out tests:** no over-mocked or contrived checks just to fill a tier.
     2. **Technical justification for every `Not Applicable` tier:** every skipped tier requires a concise one-line technical justification (e.g., `"isolated pure parser: no I/O, no inter-component calls, no UI"`). `"Not needed"` is forbidden.
     3. **Only real PROFILE commands:** use only commands discovered and verified against the repo; never invent scripts.
     4. **Evidence or it didn't happen:** record actual commands and passing outputs run in this session.
5. **Two-strike rule:** if the same fix fails twice, **stop**. Escalate the issue to a **Tier 2 Full Issue Card** showing what was tried, why it failed, and what was learned, and pause to ask the human how to proceed.

### Step 3b — High-Impact Decision Bundles `[A!]` (Mid-Stage Pause)
1. When multiple `[A!]` issues exist in a stage or wave, group them into **3–4 homogeneous decision bundles** by domain or layer (e.g., *Security & Privacy boundary*, *LLM & Provider Adapter contracts*, *Cloud / IaC / CI*, *Product, Cost & Disclosures*) — never one giant rubber-stamp list and never dozens of single-issue stops.
2. Each bundle presents, concisely per item (backed by its Tier 2 card with 2–3 options): proven root cause, recommended option, affected files/components, invariants or contracts touched, `sdd-validation` test plan, and rollback plan.
3. **Pause and wait for approval** (PROFILE approval word). After approval, execute strictly per §3a (layer- and language-isolated commits + formal `sdd-validation` Level 1 + No-Drift Sync).

### Step 3c — External Human-Only Blockers `[H]` (Platform-Grouped Checklists + Auto-Verify)
1. **Group by platform:** organize open `[H]` items for the stage or wave into **platform-grouped concise numbered checklists** — one compact list per external platform or environment (e.g., *Cloud Console*, *LLM Provider*, *Search Provider*, *GitHub / CI Secrets*, *Local Docker*). Order platforms and items by dependency.
2. **Required fields on every checklist item:**
   - **Exact action:** concise console navigation path, setting/button name, or exact shell command.
   - **Expected observable result:** what the human should see once the action succeeds.
   - **Independent automated verification command:** a concrete command (runnable by the agent or human, e.g., health probe, API/CLI check, CI status check) that objectively proves completion.
   - **Secret hygiene:** **never paste secrets, keys, tokens, or connection strings into chat**; specify where to store them instead (e.g., local `.env`, secret manager, CI secret).
3. **Verify independently:** after the human reports completion, run the automated verification command(s) and record real passing evidence before marking the item `Fixed` (and include every verified `[H]` item in the Stage Walkthrough in Step 5).
4. **Auto-expand into beginner micro-steps ONLY on demand or failure:** deliver the full **divide-and-conquer mini-lesson** (one part per message: *Goal & why · Concept explanation · Step-by-step walkthrough · Expected check · Minimal redacted confirmation · Likely errors & recovery*) **only** when the human explicitly asks for deeper guidance or when an automated verification command fails (diagnose the failure as a mini-issue under Step 2 before retrying).
5. **Irreversible or costly actions:** never suggest deleting resources, changing production, upgrading to paid tiers, or rotating live secrets without stating the consequence/cost and getting explicit approval first.

### Step 4 — Three-Level Regression & Architecture Cadence (mandatory after fixes)
Three levels layered cleanly over `sdd-validation`; never skip a level silently:
1. **Level 1 — Per layer-isolated commit (`1–5` issues):** formal `sdd-validation` Mode B (Execute) across every applicable tier (Tier 1 Unit repro + affected module tests, Tier 2 Integration, Tier 3 Error/Edge, Tier 6 Manual/Visual instructions, Tier 7 non-interactive API/CLI), with one-line technical justifications for any `Not Applicable` tier and No-Drift spec sync (executed immediately in §3a step 4).
2. **Level 2 — At the close of each wave (`<= 10` issues or 1 layer-homogeneous cluster):**
   - **Full offline PROFILE gates (`sdd-validation` Tier 4 Regression, Tier 5 Build/Lint/Type & Extra Gates):** dependency lock check, lint, format check, type check, full backend and frontend test suites, mandatory extra gates (e.g. offline golden evals), and frontend build. Run independent commands in one batch and save logs as evidence.
   - **Architecture & invariant diff check:** dispatch a fresh **read-only subagent** to review the wave diff (`git diff <wave-start>..HEAD`) against `spec/architecture.md` boundaries, `spec/tech.md` invariants, `spec/sdd-profile.md` sensitive areas, and public contracts (APIs, schemas). It returns `pass` or findings with `file:line`.
   - **Affected earlier checks:** re-run any earlier check in the caller's flow whose area the wave's fixes touched so a fix cannot silently break something already verified.
3. **Level 3 — Live / paid checks:** re-run live LLM/search calls, staging probes, or load checks **only** when fixes affect live runtime behavior, and **only** within the caller's pre-authorized **Live Test Wallet** (e.g. remaining balance under `LIVE_EVAL_MAX_COST_USD`) or after explicit human approval of the stated call count and estimated cost (always required for any expected wallet overage or paid load test).

Any new test failure, gate failure, or architecture finding counts as a real issue under Step 1's signal-to-noise bar and loops back to **Step 2**. A wave is green only when all applicable levels pass.

### Step 5 — Close & Step-by-Step Walkthrough
1. **Update every issue record** (Format A compact row and, where applicable, Format B full card) using **only** these allowed statuses:
   - **`Open (imported)`**: imported from an earlier report and awaiting re-verification in its target stage/lens.
   - **`Open`**: active unresolved issue (must be resolved before closing the stage/wave).
   - **`Fixed`**: local commit SHA(s) + passing `sdd-validation` & three-level regression evidence (and independent automated verification output for `[H]`) + walkthrough link.
   - **`Legal/Commercial Track [H]`**: strictly external non-technical **Legal Counsel review** or **Commercial Vendor/Affiliate Terms sign-off**, with owner and target date recorded. **Never** used for technical, security, CVE, AI-quality, operational, performance, cost, test, documentation, or Minor findings.
   - **`Invalid`**: re-verification proved the issue does not reproduce or was already fixed on the current commit, citing concrete verification evidence.
   *(Out-of-scope product enhancement ideas that are not defects go to `spec/backlog/` via `sdd-research-backlog`.)*

2. **Mandatory 4-Part Micro-Step Walkthrough (whenever `>= 1` real problem was solved):**
   Whenever **`>= 1` real problem** (any `[A]`, `[A!]`, or verified `[H]` issue, including regressions caught and fixed during the cycle) was solved in the stage, wave, or standalone session, produce a step-by-step walkthrough from [templates/stage-walkthrough-ar.md](templates/stage-walkthrough-ar.md) in the PROFILE conversation language (simplified Arabic RTL obeying strict RTL and anti-interleaving rules when Arabic is configured):
   - **Contents:** header summary & commits list, solved-problems index table, the repeating **4-part micro-step breakdown** per Root-Cause Cluster (1. What was the problem + clickable `file:///` link, 2. Root cause + concrete evidence, 3. Atomic micro-steps: repro → `before` snippet → sequential edits + `after` snippets → `sdd-validation` tiers/N/A justifications + Level 1/2/3 regression & architecture diff check + commit SHA, 4. Quick 1–2 line lesson learned), plus a dedicated 4-part section for every **verified `[H]` item** solved in the stage.
   - **Dual Delivery (Artifact + Permanent Repo File):**
     1. **Artifact:** always write the walkthrough as a user-facing Artifact (`UserFacing: true`, `RequestFeedback: false`).
     2. **Permanent repo file (by caller):**
        - **`launch-review`:** `spec/launch-reviews/<dir>/evidence/walkthrough-<stage-or-wave>-ar.md`, linked in `launch-review.md §8`.
        - **`sdd-phase`:** `spec/phases/phase-<N>-<slug>/walkthrough-build-ar.md` (at `STOP 2`) or `spec/phases/phase-<N>-<slug>/walkthrough-validation-ar.md` (at `STOP 3`), linked in `phase-overview.md`.
        - **Standalone:** Artifact + concise summary table and clickable link in chat (and optionally a repo copy if working inside an active feature or phase folder).
   - **Zero-Problem Rule:** if **0** real problems occurred in the stage, wave, or invocation, do **NOT** create an empty walkthrough file or artifact — state cleanly in the summary/reply that zero real problems occurred.

3. **Concise plain-language summary to the human:** what was found and clustered, what was fixed and how (with layer-isolated commit SHAs), any external `Legal/Commercial Track [H]` items, `sdd-validation` + three-level regression & architecture results, live wallet spend (if any), clickable link to the walkthrough (when `>= 1` real problem was solved), and what comes next.

---

## 2. Safety Rules
1. Never push, merge, tag, deploy, change cloud resources, or rotate secrets without explicit approval of that specific action.
2. Never print, log, commit, or ask for secrets. Redact keys, tokens, and connection strings in all evidence, walkthroughs, and chat output.
3. No fabricated evidence (`sdd-validation` Strict Rules): an issue is **Fixed** only with real passing tests, automated verification output, or measured metrics run in this session; never fabricate hollow tests, never omit technical justifications for `Not Applicable` tiers, and never claim manual Tier 6 checks as passed without human confirmation. Unverified = still open.
4. Zero technical deferrals: never defer technical, security, AI-quality, operational, performance, cost, test, doc, dependency CVE, or Minor findings. Only external non-technical Legal Counsel review and Commercial Vendor/Affiliate Terms sign-off belong in `Legal/Commercial Track [H]`.
5. No unapproved live spend: live calls must stay within a pre-authorized **Live Test Wallet** (enforced programmatically, e.g. `LIVE_EVAL_MAX_COST_USD`) or have explicit approval of the stated call count and estimated cost beforehand. Paid load tests always require explicit approval.
6. Never weaken a test, guardrail, eval discrimination check, or invariant to make a check pass. If a test is wrong, prove it and fix the test explicitly in its own commit with the reason.
7. Never stash, discard, or overwrite the human's uncommitted work.
