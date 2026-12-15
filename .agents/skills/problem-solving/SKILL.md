---
name: problem-solving
description: Structured method to diagnose and resolve any project issue (bug, failing gate, broken integration, provider/LLM/cloud/CI problem, review finding) and prove the fix didn't break anything else. For every issue it explains simply what the problem is, its root cause, and the best 2–3 solutions; fixes it directly when the agent can, or walks the human through it with divide-and-conquer micro-steps (one small taught step per message) when it needs external access (cloud consoles, LLM provider dashboards, Docker, GitHub Actions, billing, DNS). Every fix ends with a regression and architecture check across the whole project. Used by launch-review at every step, and on its own when the user says "solve this problem", "fix this issue", "why is X failing", "حل المشكلة", or "اصلح الخطأ".
---

# problem-solving: Diagnose → Fix → Prove Nothing Else Broke

> Project-agnostic. Commands, sensitive areas, invariants, approval words, and language come from `spec/sdd-profile.md` (PROFILE) when it exists; otherwise discover them from the repo and confirm uncertain ones with the human.

**Inputs (from disk, not chat memory):** the issue source (review report finding, failing log, user description), PROFILE, `spec/tech.md` (invariants), `spec/architecture.md`, and the code/config involved.

**Output:** one **issue card** per issue (template: [templates/issue-card.md](templates/issue-card.md)), local fix commits, and regression evidence. When called by another skill (e.g. `launch-review`), the cards and evidence go where that skill says (its report and `evidence/` folder); otherwise in chat, plus `spec/backlog/` for anything deferred (via `sdd-research-backlog`).

**Language:** talk to the human in the conversation language (PROFILE). For Arabic: wrap in `<div dir="rtl">`, start every line with an Arabic word, isolate English terms in backticks. Code, commits, and spec files stay in the artifact language.

---

## 1. The Loop (per batch of issues)

```mermaid
flowchart LR
  A["1. Collect & order"] --> B["2. Diagnose each issue"]
  B --> C{"Who can fix it?"}
  C -->|"Agent"| D["3a. Agent fix"]
  C -->|"Agent, big or sensitive"| E["3b. Fix plan → approval → fix"]
  C -->|"Needs the human"| F["3c. Guided micro-steps"]
  D --> G["4. Regression & architecture check"]
  E --> G
  F --> G
  G -->|"new breakage"| B
  G -->|"green"| H["5. Close & summarize"]
```

### Step 1 — Collect & order
1. List every open issue with an ID (reuse the caller's IDs, e.g. `F-07`), severity (**Blocker / Major / Minor**), and the evidence that shows it.
2. **Re-verify before fixing:** confirm each issue still reproduces on the current commit (rerun the failing command, re-read the cited `file:line`). Already-fixed or invalid issues are closed with that evidence, not fixed again.
3. **Order by dependency, then severity.** Fix root/upstream issues first (connectivity to a provider, config loading, auth, timeouts) before downstream symptoms (empty results, failed scenarios), because fixing the root often closes several issues. Group issues that share one root cause into one card.

### Step 2 — Diagnose (one card per issue)
Explain simply, as if to a smart non-specialist:
- **What is the problem?** The visible symptom, in one or two plain sentences.
- **Why does it happen? (root cause)** The real cause, backed by evidence: a failing test, a log line, a reproduced request, or a cited `file:line`. Ask "why" until you reach something you can change. **No fix without a proven root cause.** If the cause can't be proven offline, say what evidence is missing and how to get it.
- **Solutions:** 2–3 options, each with pros, cons, effort, and risk. Mark the **recommended** one and why.
- **Executor:** classify as below.

### Executor classification
| Class | When | What happens |
|:---|:---|:---|
| **[A] Agent fix** | Small/medium change inside the repo: a few files, no new feature, no change to a `tech.md` invariant, architecture boundary, or PROFILE sensitive area | Agent picks the recommended solution and fixes it now (§3a) |
| **[A!] Agent fix, needs plan approval** | Big fix (new feature/module, architecture or invariant change), any change in a PROFILE **sensitive area** (cloud IAM, deployment secrets, CI/CD, security boundaries, migrations), or a choice that is a **product, cost, or external-provider decision** | Agent shows a short fix plan and waits for approval (§3b) |
| **[H] Human-guided** | Needs access the agent doesn't have: cloud consoles/accounts (e.g. AWS), LLM or search provider dashboards, keys, quotas and billing, Docker on the human's machine, GitHub settings/Actions secrets, DNS, app stores, legal sign-off | Divide-and-conquer guidance, one micro-step per message (§3c) |

An issue can mix classes (e.g. the human creates a key [H], then the agent wires and tests it [A]). Split it into parts in the card.

### Step 3a — Agent fix [A]
1. **Reproduce first:** write or identify a test (or a scripted check) that fails because of the issue. If a test is truly impossible (docs, infra template), state the alternative evidence (lint, template validation, diff review).
2. Apply the smallest correct change that removes the root cause, following `tech.md` invariants and `architecture.md` boundaries. Keep spec and code in sync: if the fix changes intended behaviour, update the spec in the same commit (no-drift rule).
3. Run the reproducing test (must now pass) plus the tests of the touched modules.
4. **Local commit per issue (or per shared-root-cause group):** Conventional Commits, referencing the issue ID, e.g. `fix(catalog): validate per-market currency (F-30)`. Never push, merge, or tag here.
5. **Two-strike rule:** if the same fix fails twice, stop, show what was tried and what was learned, and ask the human how to proceed.

### Step 3b — Plan-approval fix [A!]
Show a short plan: problem · root cause · options with the recommended one · files/components affected · invariants or contracts touched · test plan · rollback. **Stop and wait for approval.** After approval, execute exactly as §3a.

### Step 3c — Human-guided fix [H] (divide and conquer)
1. **Map first:** break the problem into small, independently checkable parts and show the map (e.g. *Part 1 of 5: create the API key · Part 2: set the spend cap · …*), with why the parts are in that order.
2. **One part per message.** Each message contains:
   - **Goal & why:** what this part achieves and why it is needed.
   - **Mini-lesson:** a short, simple explanation of the concept involved (what a quota, IAM role, secret, or workflow secret is), so the human learns, not just clicks.
   - **Exact steps:** where to go (console page, menu path, button names) or the exact command to run, numbered.
   - **How to check it worked:** what the human should see.
   - **What to send back:** the minimal confirmation (status text, a redacted screenshot, a command output). **Never paste secrets, keys, tokens, or connection strings into the chat**; if a secret is involved, say where to store it (e.g. local `.env`, secret manager, CI secret) instead.
   - **If something goes wrong:** the two or three most likely errors and what to do.
3. **Verify after each reply:** wherever possible, the agent independently confirms the part worked (e.g. runs the health check, calls the API with the key from env, reads the CI result). Then move to the next part. If a part fails, diagnose it as a new mini-issue (Step 2) before continuing.
4. Nothing irreversible or costly (deleting resources, production changes, paid tiers, rotating live secrets) is suggested without stating the consequence and getting explicit approval first.

### Step 4 — Regression & architecture check (mandatory after fixes)
Three levels; never skip one silently:
1. **Per fix:** the reproducing test passes, plus the tests of the touched modules (done in §3a step 3).
2. **Per batch (before closing the batch / the caller's step):**
   - **Full offline gates** from PROFILE Commands: dependency lock check, lint, format check, type check, full backend and frontend test suites, mandatory extra gates (e.g. evals), frontend build. Run independent commands in one batch; save logs as evidence.
   - **Architecture & invariant check:** a fresh read-only subagent reviews the batch diff (`git diff <batch-start>..HEAD`) against `tech.md` invariants, `architecture.md` boundaries, public contracts (APIs, schemas), and PROFILE sensitive areas. It returns `pass` or findings with `file:line`.
   - **Affected earlier checks:** re-run any earlier check (in the caller's flow) whose area the fixes touched, so a fix can't silently break something already verified.
3. **Live/paid checks** (live LLM/search calls, staging, load) are re-run only when the fixes affect them, and only after the human approves the stated call count and estimated cost.

Any new failure or architecture finding becomes a new issue card and goes back to Step 2. The batch is green only when all three levels pass.

### Step 5 — Close & summarize
- Update each card: status **Fixed** (with commit SHA and regression evidence), **Deferred** (reason, owner, target date; requires the human's explicit approval), or **Accepted risk** (only where the caller's rules allow it).
- Minor issues that are not small and safe to fix now are **Deferred** to the backlog via `sdd-research-backlog`, with a reason.
- Give the human a short, simple summary: what was found, what was fixed and how (plain language), what was deferred and why, regression/architecture result, cost spent (if any), and what comes next.

---

## 2. Safety Rules
1. Never push, merge, tag, deploy, change cloud resources, or rotate secrets without explicit approval of that specific action.
2. Never print, log, commit, or ask for secrets. Redact keys, tokens, and connection strings in all evidence.
3. No fabricated evidence: a fix is **Fixed** only with a real passing test/command/metric. Unverified = still open.
4. No live spend without approval of the stated call count and estimated cost.
5. Never weaken a test, guardrail, or invariant to make a check pass. If a test is wrong, prove it and fix the test explicitly in its own commit with the reason.
6. Never stash, discard, or overwrite the human's uncommitted work.
