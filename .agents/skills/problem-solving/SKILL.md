---
name: problem-solving
description: Structured method to diagnose and resolve any project issue (bug, failing gate, broken integration, provider/LLM/cloud/CI problem, review finding) and prove the fix didn't break anything else. Clusters findings by shared root cause across lenses and organizes >12 open issues into dependency-ordered homogeneous waves (<=10 issues). Uses two-tier diagnosis (compact table rows for clear [A] fixes; full issue cards with 2–3 options for [A!] plan-approval bundles, [H] human-guided fixes, and 2nd-attempt escalations), layer- and language-isolated local commits (1–5 related issues), platform-grouped [H] verification checklists (expanding to mini-lessons only on demand or failure), and a three-level regression and architecture cadence. Used by launch-review across its stages and waves, and on its own when the user says "solve this problem", "fix this issue", "why is X failing", "حل المشكلة", or "اصلح الخطأ".
---

# problem-solving: Diagnose → Fix → Prove Nothing Else Broke

> Project-agnostic. Commands, sensitive areas, invariants, approval words, and language come from `spec/sdd-profile.md` (PROFILE) when it exists; otherwise discover them from the repo and confirm uncertain ones with the human.

**Inputs (from disk, not chat memory):** the issue source (review report findings, failing log, user description), PROFILE, `spec/tech.md` (invariants), `spec/architecture.md`, and the code/config involved.

**Output:** two-tier issue records using [templates/issue-card.md](templates/issue-card.md) — **Format A** compact rows in the caller's unified Findings table for clear `[A]` issues, and **Format B** full issue cards for `[A!]`, `[H]`, and 2nd-attempt escalations — plus layer-isolated local fix commits and three-level regression evidence. When called by another skill (e.g. `launch-review`), compact rows go into its Findings table and full cards go into `evidence/issues/<ID>.md` (with logs in `evidence/`); otherwise in chat, plus `spec/backlog/` for deferred Minors via `sdd-research-backlog`.

**Language:** talk to the human in the conversation language (PROFILE). For Arabic: wrap in `<div dir="rtl">`, start every line with an Arabic word, isolate English terms in backticks. Code, commits, and spec files stay in the artifact language.

---

## 1. The Loop (per wave or batch of issues)

```mermaid
flowchart LR
  A["1. Collect, cluster & order"] --> B["2. Two-tier diagnosis"]
  B --> C{"Executor?"}
  C -->|"Agent [A]"| D["3a. Isolated commits + L1 tests"]
  C -->|"Plan approval [A!]"| E["3b. Decision bundles → approval → 3a"]
  C -->|"Human [H]"| F["3c. Platform checklists + auto-verify"]
  D --> G["4. Wave regression & arch check"]
  E --> G
  F --> G
  G -->|"new breakage"| B
  G -->|"green"| H["5. Close & summarize"]
```

### Step 1 — Collect, Cluster & Order
1. **List & reuse IDs:** list every open issue with an ID (reuse the caller's IDs, e.g. `F-07`), severity (**Blocker / Major / Minor**), stage/lens source, and the evidence that shows it.
2. **Re-verify before fixing:** confirm every issue still reproduces on the current commit (re-run the failing command, re-read the cited `file:line`). Close already-fixed or invalid issues immediately with that evidence — never re-fix an obsolete finding.
3. **Cross-lens root-cause clustering:** merge findings discovered across multiple lenses or areas that share one underlying root cause into a single root-cause cluster (for example, one token-accounting or sanitization defect flagged across Security, AI Quality, and Cost is tracked and fixed as one cluster). Never fragment one root cause across lenses.
4. **Triage & Wave Mode (`> 12` open issues):**
   - When open issues exceed **12**, organize them into dependency-ordered **homogeneous waves**, each capped at **`<= 10` issues OR one single layer-homogeneous cluster** so every wave diff stays reviewable and bisect-safe.
   - When open issues are **`<= 12`**, a single wave suffices unless architectural layers or upstream dependencies cleanly separate them.
   - Respect any caller proportionality triage upfront (e.g. `Deferred (Pre-GA)` items classified by a caller's Proportionality Matrix do not consume active wave capacity).
5. **Order by dependency, then severity:** order both waves and clusters inside each wave by dependency first, then severity. Fix upstream foundations (secret/config redaction, provider connectivity/quotas, auth, timeouts, eval harness validity) before downstream symptoms (empty results, failed scenarios), because resolving the root often closes or reshapes downstream findings.

### Step 2 — Two-Tier Diagnosis
**No fix without a proven root cause.** Every issue — Tier 1 or Tier 2 — must trace from visible symptom to a real, changeable cause backed by concrete evidence (failing test, log line, reproduced request, or cited `file:line`). Ask "why" until you reach what can actually be fixed. If the root cause cannot be proven offline, state what evidence is missing and how to obtain it.

Match diagnosis depth to risk and executor class (templates in [templates/issue-card.md](templates/issue-card.md)):
- **Tier 1 — Compact Row (standard, clear `[A]` issues):** record a concise one-line symptom, proven root cause with `file:line` or log evidence, chosen fix, and executor `[A]` directly in the caller's unified Findings table (**Format A**). Do **not** create a standalone `evidence/issues/<ID>.md` file or a forced 3-option comparison for straightforward `[A]` fixes.
- **Tier 2 — Full Issue Card (`[A!]`, `[H]`, and 2nd-attempt escalations):** write a complete card (**Format B**, saved to `evidence/issues/<ID>.md` when the caller keeps an `evidence/` folder) explaining simply, as if to a smart non-specialist:
  - **What is the problem?** Visible symptom in one or two plain sentences.
  - **Why does it happen? (root cause)** Proven cause plus concrete evidence (and what was tried/learned on a 2nd-attempt escalation).
  - **Solutions:** 2–3 viable options with pros, cons, effort, and risk; mark the **recommended** option and why.
  - **Chosen option**, **executor & parts**, **automated verification command** (mandatory for `[H]` parts, optional for `[A!]`), **regression status**, and **status**.

### Executor classification
| Class | When | Diagnosis tier & flow |
|:---|:---|:---|
| **[A] Agent fix** | Small/medium repo change with a clear fix: a few files, no new feature, no change to a `tech.md` invariant, architecture boundary, or PROFILE sensitive area | **Tier 1** compact row → agent fixes directly (§3a) |
| **[A!] Agent fix, needs plan approval** | Big fix (new feature/module, architecture or invariant change), any change in a PROFILE **sensitive area** (cloud IAM, deployment secrets, CI/CD, security boundaries, migrations), or a **product, cost, or external-provider decision** | **Tier 2** full card → homogeneous decision bundles, stop for approval (§3b) |
| **[H] Human-guided** | Needs access the agent does not have: cloud consoles/accounts (e.g. AWS), LLM or search provider dashboards, keys, quotas/billing, local Docker, GitHub settings/Actions secrets, DNS, app stores, legal sign-off | **Tier 2** full card → platform-grouped verification checklist (§3c) |

An issue can mix classes (e.g. the human updates a provider quota `[H]`, then the agent updates adapter config and tests it `[A]`). Split it into ordered parts inside its Tier 2 card.

### Step 3a — Agent Fix `[A]` (Layer- & Language-Isolated Commits)
1. **Reproduce first:** write or identify a failing test (or scripted check) that proves the issue. Only when a test is genuinely impossible (docs, infra template, runbook), state the alternative verification evidence explicitly (lint, template validation, schema check, diff review).
2. **Smallest correct fix:** remove the proven root cause cleanly while honoring `spec/tech.md` invariants and `spec/architecture.md` boundaries. **No-drift rule:** if the fix changes intended behavior or contracts, update the spec in the same commit.
3. **Layer- and language-isolated local commits:** group **1–5 closely related issues** in the **same programming language and architectural layer** into one local Conventional Commit referencing all closed IDs, e.g. `fix(catalog): normalize market currency & review counts (F-30, F-48)`. **Never mix different languages or architectural layers** (e.g. backend Python + frontend TypeScript + IaC/CloudFormation/Docker/CI) in a single commit. Never push, merge, or tag here.
4. **Level 1 regression (immediately per commit):** run the reproducing test (must now pass) plus the unit tests of all touched modules right after each commit before moving to the next sub-cluster.
5. **Two-strike rule:** if the same fix fails twice, **stop**. Escalate the issue to a **Tier 2 Full Issue Card** showing what was tried, why it failed, and what was learned, and ask the human how to proceed.

### Step 3b — Plan-Approval Fix `[A!]` (Homogeneous Decision Bundles)
1. When multiple `[A!]` issues exist in a stage or wave, group them into **3–4 homogeneous decision bundles** by domain or layer (e.g., *Security & Privacy boundary*, *LLM & Provider Adapter contracts*, *Cloud / IaC / CI*, *Product, Cost & Disclosures*) — never one giant rubber-stamp list and never dozens of single-issue stops.
2. Each bundle presents, concisely per item (backed by its Tier 2 card): proven root cause, recommended option, affected files/components, invariants or contracts touched, test plan, and rollback plan.
3. **Stop and wait for approval** (PROFILE approval word). After approval, execute strictly per §3a (layer- and language-isolated commits + Level 1 targeted tests).

### Step 3c — Human-Guided Fix `[H]` (Platform-Grouped Checklists + Automated Verification)
1. **Group by platform:** organize open `[H]` items for the stage or wave into **platform-grouped concise numbered checklists** — one compact list per external platform or environment (e.g., *Cloud Console*, *LLM Provider*, *Search Provider*, *GitHub / CI Secrets*, *Local Docker*). Order platforms and items by dependency.
2. **Required fields on every checklist item:**
   - **Exact action:** concise console navigation path, setting/button name, or exact shell command.
   - **Expected observable result:** what the human should see once the action succeeds.
   - **Independent automated verification command:** a concrete command (runnable by the agent or human, e.g. health probe, API/CLI check, CI status check) that objectively proves completion.
   - **Secret hygiene:** **never paste secrets, keys, tokens, or connection strings into chat**; specify where to store them instead (e.g. local `.env`, secret manager, CI secret).
3. **Verify independently:** after the human reports completion, run the automated verification command(s) and record real passing evidence before marking the item done.
4. **Expand on demand or failure only:** deliver the full **divide-and-conquer mini-lesson** (one part per message: *Goal & why · Concept explanation · Step-by-step walkthrough · Expected check · Minimal redacted confirmation · Likely errors & recovery*) **only** when the human asks for deeper guidance or when an automated verification command fails (diagnose the failure as a mini-issue under Step 2 before retrying).
5. **Irreversible or costly actions:** never suggest deleting resources, changing production, upgrading to paid tiers, or rotating live secrets without stating the consequence/cost and getting explicit approval first.

### Step 4 — Three-Level Regression & Architecture Cadence (mandatory after fixes)
Three levels; never skip a level silently:
1. **Level 1 — Per layer-isolated commit (`1–5` issues):** reproducing test passes + unit tests of touched modules (executed immediately in §3a step 4).
2. **Level 2 — At the close of each wave (`<= 10` issues or 1 layer-homogeneous cluster):**
   - **Full offline PROFILE gates:** dependency lock check, lint, format check, type check, full backend and frontend test suites, mandatory extra gates (e.g. offline golden evals), and frontend build. Run independent commands in one batch and save logs as evidence.
   - **Architecture & invariant check:** dispatch a fresh **read-only subagent** to review the wave diff (`git diff <wave-start>..HEAD`) against `spec/tech.md` invariants, `spec/architecture.md` boundaries, public contracts (APIs, schemas), and PROFILE sensitive areas. It returns `pass` or findings with `file:line`.
   - **Affected earlier checks:** re-run any earlier check in the caller's flow whose area the wave's fixes touched so a fix cannot silently break something already verified.
3. **Level 3 — Live / paid checks:** re-run live LLM/search calls, staging probes, or load checks **only** when fixes affect live runtime behavior, and **only** within the caller's pre-authorized **Live Test Wallet** (e.g. remaining balance under `LIVE_EVAL_MAX_COST_USD`) or after explicit human approval of the stated call count and estimated cost (always required for any expected wallet overage or paid load test).

Any new test failure, gate failure, or architecture finding becomes a new issue and loops back to **Step 2**. A wave is green only when all applicable levels pass.

### Step 5 — Close & Summarize
- Update every issue record (Format A compact row and, where applicable, Format B full card) with its final status:
  - **`Fixed`**: local commit SHA(s) + passing regression evidence (and automated verification output for `[H]`).
  - **`Deferred (Pre-GA)`**: authorized by the caller's Proportionality Matrix (e.g. closed-beta triage), with documented technical rationale (including non-exploitability proof for dependency CVEs), owner, and deadline.
  - **`Deferred`**: explicit human approval with reason, owner, and target date — or, for **Minor** issues that are not small and safe to fix now, logged to the backlog via `sdd-research-backlog` with a reason.
  - **`Accepted risk`**: only where the caller's rules allow it, with compensating control and approver recorded.
  - **`Invalid`**: re-verification proved the issue does not reproduce or was already fixed on the current commit, citing verification evidence.
- Give the human a short, plain-language summary: what was found and clustered, what was fixed and how (with commit SHAs), what was deferred / `Deferred (Pre-GA)` and why, three-level regression & architecture results, live wallet spend (if any), and what comes next.

---

## 2. Safety Rules
1. Never push, merge, tag, deploy, change cloud resources, or rotate secrets without explicit approval of that specific action.
2. Never print, log, commit, or ask for secrets. Redact keys, tokens, and connection strings in all evidence and chat output.
3. No fabricated evidence: an issue is **Fixed** only with a real passing test, automated verification command, or measured metric. Unverified = still open.
4. No unapproved live spend: live calls must stay within a pre-authorized **Live Test Wallet** (enforced programmatically, e.g. `LIVE_EVAL_MAX_COST_USD`) or have explicit approval of the stated call count and estimated cost beforehand. Paid load tests always require explicit approval.
5. Never weaken a test, guardrail, eval discrimination check, or invariant to make a check pass. If a test is wrong, prove it and fix the test explicitly in its own commit with the reason.
6. Never stash, discard, or overwrite the human's uncommitted work.
