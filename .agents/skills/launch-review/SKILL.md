---
name: launch-review
description: Pre-launch readiness review for any project before it goes live for real users (production, public beta, or closed beta). Use when the user says "review before launch", "launch review", "are we ready to go live", "go/no-go", "pre-production review", "مراجعة قبل الإطلاق", or "هل المشروع جاهز للإطلاق". Works step by step with a fix-as-you-go cycle: each step (automated gates, static lenses, functional scenarios, live AI quality, security probes, failure drills, performance, cost, staging, observability) is inspected, every Blocker and Major it reveals is resolved with the problem-solving skill (agent fixes, or guided human micro-steps for external services), then a regression and architecture check proves nothing else broke, and a short simple summary closes the step before the next one starts. Fixes are committed locally on a launch-fix branch; ends with a fresh release-candidate tag, a final whole-project regression, and a Go / No-Go gate. Never deploys, pushes, merges, tags, or spends live API money without explicit human approval.
---

# launch-review: Fix-as-You-Go Pre-Launch Review & Go/No-Go Gate

> **Place in the SDD lifecycle:** runs once, after **all** roadmap phases are merged (`sdd-phase` Step 6) and **`sdd-project-wrapup`** is complete. It replaces per-phase deep reviews, so check PROFILE "Sensitive Areas" with extra care.

> **Core principle:** later steps depend on earlier ones (a broken provider connection in Step 3 poisons Steps 4–10). So **never move to the next step while the current one has an open Blocker or Major.** Inspect → fix → prove nothing else broke → summarize → only then continue.

**Inputs (read from disk, never from chat memory):** `spec/mission.md` (targets), `spec/tech.md` (invariants), `spec/sdd-profile.md` (PROFILE: commands, language, sensitive areas, approval words, and the **"Launch Review"** section with markets, languages, applicable laws, scenario examples, and failure-drill targets), `spec/system-design.md` (NFRs, gap list), `spec/architecture.md`, `spec/roadmap.md`, deployment runbook (e.g. `infra/**/RUNBOOK.md`), CI workflows, `CHANGELOG.md`, and the latest previous report under `spec/launch-reviews/` (if any). Skip any that are missing, but name them in the report. If PROFILE has no "Launch Review" section, derive the values from `mission.md`, propose the section at the Step 0 stop, and save it after approval.

**Output:** `spec/launch-reviews/<YYYY-MM-DD>-<version>/launch-review.md` built from [templates/launch-review-report.md](templates/launch-review-report.md), an `evidence/` folder (command logs, screenshots, metric exports, issue cards), and local fix commits on the `launch-fix/<version>` branch.

**Fixing method:** the [`problem-solving`](../problem-solving/SKILL.md) skill (issue cards, executor classes [A] / [A!] / [H], guided micro-steps, three-level regression and architecture check). Read it before the first fix.

**Language:** follow PROFILE. Write the report in the artifact language. Talk to the human in the conversation language. For Arabic, follow the RTL rules: wrap in `<div dir="rtl">`, start every line with an Arabic word, and isolate English terms in backticks.

**Detailed checklists:** [references/review-checklists.md](references/review-checklists.md), which holds the per-step checks, scenario-script rules, failure drills, and the legal list.

---

## The Step Cycle (applies to every unit)

**Units of work** are the numbered steps 0–12, and inside the big steps each sub-step listed below (e.g. `2.1`, `6.3`). Each unit runs this cycle, and the next unit starts only after the cycle closes green.

```mermaid
flowchart LR
  A["A. Inspect"] -->|"🛑 issues + fix plan"| B["B. Agent fixes"]
  B -->|"🛑 fix summary"| C["C. Guided human fixes"]
  C -->|"🛑 one micro-step per message"| D["D. Regression & architecture check"]
  D -->|"🛑 step summary + approval"| E["Next unit"]
  D -->|"new breakage"| B
```

| Stop | What the agent does, then stops |
|:---|:---|
| **A. Inspect** | Run the unit's checks (below). Record results and evidence. List every issue (new findings + imported open findings for this area, re-verified on the current commit) **ordered by dependency, then severity**, each with a one-line diagnosis and its executor class: [A] agent fix, [A!] agent fix after plan approval (big change, sensitive area, product/cost/provider decision), [H] human-guided. Show the [A!] fix plans here for approval. |
| **B. Agent fixes** | Fix all [A] issues and approved [A!] issues via `problem-solving` (reproduce → root cause → fix → per-fix tests → local commit per issue). Stop with a short plain-language summary of what was fixed and how. |
| **C. Guided human fixes** | For each [H] issue: show the divide-and-conquer map, then **one micro-step per message** (goal & why, mini-lesson, exact steps, how to check, what to send back without secrets, what to do on error). Verify each reply independently where possible. |
| **D. Regression & close** | Full offline gates (PROFILE Commands) + independent architecture & invariant check of the unit's diff + re-run of earlier checks the fixes touched + live re-checks only if affected and spend-approved. Any new breakage → back to B. When green: update the report, commit it, and stop with the **step summary** (below) and a request to move on. |

**Collapsing stops:** if inspection finds no issues, A and D merge into one stop (summary + approval). If there are no [H] issues, skip C. If there are only [H] issues, skip B.

### Gate rule (to leave a unit)
- **Blockers and Majors:** all **Fixed** with passing regression evidence.
- **Minors:** fixed now if small and safe; otherwise **Deferred** to the backlog (`sdd-research-backlog`) with a reason.
- **Cannot be fixed now** (e.g. the cloud account doesn't exist yet): only with the human's **explicit deferral** (reason, owner, target date) recorded in the report. A deferred **Blocker** forces **NO-GO** at Step 11; a deferred **Major** blocks GO unless the launch type is closed beta and it is accepted as a beta risk with a compensating control.
- A deferred issue that a later unit depends on must be named at that unit; if it makes that unit's results meaningless, the later unit is marked ⏭️ with the reason instead of being run on a broken base.

### Step summary (stop D, in the conversation language, ~10 lines, also saved in the report §8)
1. **What we checked.** 2. **What we found** (counts by severity). 3. **What we fixed and how** (plain language, commit IDs). 4. **What was deferred and why.** 5. **Regression & architecture result.** 6. **Live cost spent** (if any). 7. **Next unit**, what it needs from the human (a key, a staging URL, a manual check), and for [A+] units the **expected number of live calls and estimated cost**.

### Protocol rules
1. **One unit at a time.** Never run two units' inspections in one turn.
2. **Update the report after every stop** (scorecard row with the inspected commit, findings with status, issue cards, fix log, evidence links), and commit report + evidence at stop D (`docs(launch-review): <unit> results`), so the review can resume from disk in a fresh conversation.
3. **Approval to move on** = an approval word (PROFILE). Questions or "looks good but…" are not approval: answer, adjust, stop again.
4. **Spend approval:** approving the move to an [A+] unit, or a live re-check, also approves its live calls/spend **only if** the previous stop stated the call count and estimated cost. If the real run would exceed that estimate, stop and ask again.
5. **Skip:** if the human says "skip" (or the equivalent), mark the unit ⏭️ Not run with the reason, and warn immediately if it forces NO-GO under Step 11 (any ⏭️ in Steps 1, 4, 5, or 6).
6. **Resume:** in a new conversation, read the latest report under `spec/launch-reviews/`, check out its `launch-fix/<version>` branch, find the first unit whose cycle isn't closed (and which stop it reached), summarize where the review stands, and stop for approval before continuing.

---

## Safety Rules (non-negotiable)
1. **No production actions.** Never deploy, tag, push, merge, rotate secrets, or change cloud resources without explicit human approval of that specific action. Fixes are **local commits on `launch-fix/<version>` only**.
2. **No live spend without approval.** Follow protocol rule 4. Load tests target **staging only, never production**.
3. **Never print, log, commit, or ask for secrets.** Redact keys, tokens, and connection strings in the report and evidence.
4. **No fabricated evidence.** Every ✅ and every **Fixed** needs a real artifact (command output, test, screenshot, metric). If a check wasn't run, mark it ⏭️ Not run with the reason.
5. **Fix inside the review, safely.** Fix through `problem-solving`: reproduce first, prove the root cause, keep spec and code in sync, never weaken a test, guardrail, or invariant to pass a check. Big or sensitive-area fixes need plan approval ([A!]). Two failed attempts at the same fix → stop and ask.

## Executor Tags (for checks)
- **[A] Agent:** the agent runs it now (static reading, offline commands).
- **[A+] Agent with approval:** the agent runs it only after the human approves (live keys, staging, spend).
- **[H] Human:** only the human can do it (cloud console, phone testing, legal sign-off). The agent prepares an exact checklist, then stops and records the human's result.

---

## Step 0: Scope, Preconditions & Fix Branch — 🛑 stop
1. Ask (one `ask_question` call, recommended answer first):
   - **Launch type:** closed beta, public in one market, or full public. This decides the Go thresholds in Step 11.
   - **Review mode:** *Full* (all units; if a previous report has open findings, import them as the starting issue list, to be re-verified in their units instead of rediscovered), or *Re-check* (only units with deferred, failed, or not-run items in the previous report).
2. Precondition checks **[A]**:
   - `git status --short` is clean, there are no unmerged phase branches for in-scope work, and the roadmap shows the in-scope phases complete.
   - A release-candidate tag exists on the starting commit (e.g. `v0.1.0-rc1`). If not, **propose** one and create it only after approval.
   - The last CI run on that commit is green (if the remote is reachable).
3. A failing precondition is the **first issue of the review**: resolve it with `problem-solving` (e.g. commit or discard stray work only with the human's decision; guide the human to check CI) before Step 1.
4. Create the fix branch `launch-fix/<version>` (e.g. `launch-fix/v0.1.0`) from the RC commit. Create the report folder and copy the template. Record the starting RC tag and SHA; every unit records the commit it inspected.
5. Imported findings (if any) go into §3 with status **Open (imported)** and the unit where they will be re-verified. Older reports stay as read-only archives.
6. Show the list of units that will run (Re-check mode: only the open ones). Stop.

## Step 1: Automated Quality Gates **[A]**
Run every PROFILE command: dependency lock check, lint, format check, type check, full backend and frontend test suites, mandatory extra gates (e.g. golden evals), frontend build. Run independent commands in one batch. Save logs to `evidence/`.
- Any failure is a **Blocker** and must be fixed in this unit's cycle. Nothing else runs on a red build.
- If a tool is missing locally (e.g. Docker), use the CI job result as evidence and say so, or guide the human to install it ([H]) if a later unit needs it.

## Step 2: Static Review Lenses **[A]** — one cycle per lens
One read-only subagent per lens inspects. Give it: the current commit, `mission.md` targets, `tech.md` invariants, `system-design.md` gap list, its lens checklist from the references, and the imported findings for its area (to re-verify, not rediscover). It returns `severity · area/file:line · finding · evidence · suggested fix`. Deduplicate and map to a `system-design.md` gap ID where one applies.
- **2.1 Security & Privacy:** secrets in repo/history, identity and session handling, injection and guardrails, PII/payment handling, dependency audit, CORS/headers, IAM and network exposure in infra templates.
- **2.2 AI Quality & Safety:** grounding/hallucination controls, scope guardrails, "never say" list, eval coverage (languages, dialects, traps), prompt/model versioning, fallback model eval coverage.
- **2.3 Reliability, Performance & Cost:** timeouts vs latency budget, retries, circuit breakers, graceful degradation, caching, rate limits, quotas and spend caps, autoscaling config, estimated vs targeted unit cost.
- **2.4 Operations & Release:** CI/CD, image immutability, health/readiness probes, runbook completeness (deploy, rollback, secret rotation, incident), observability (traces, dashboards, alerts), backups.
- **2.5 Product, Legal & Docs:** privacy policy, terms, disclaimers, data-source/brand terms, cookie notice, user feedback channel, README/onboarding, changelog. Laws come from PROFILE "Launch Review". *(Not legal advice; legal sign-off is [H].)*

## Step 3: Functional Review (Real-User Scenarios) — one cycle per sub-step
- **3.1 [A]** Build the scenario script (10–20 rows) from `mission.md` scope, the golden eval set, and PROFILE scenario examples, following the rules in the references. Show it to the human for edits.
- **3.2 [A+]** Run the script against the app with live providers via the API; record request/response JSON and pass/fail per row. Failures caused by providers (timeouts, 429s, failover errors) are root-caused and fixed here (code [A], provider keys/quotas/plans [H]) before Step 4, because every later live step depends on them.
- **3.3 [H]** The human runs the UI-only checks (mobile, RTL/LTR, link clicks) from a checklist the agent prepares; record the results.

## Step 4: AI Quality Review (Live Models) **[A+]** — one cycle per sub-step
- **4.1** Golden/eval suite against the **real primary model**. Compare to `mission.md` thresholds.
- **4.2** Same suite against the **real fallback model**.
- **4.3** Sample 20 real outputs for language naturalness and unauthorized promises.
Any hallucinated price/link/fact = **Blocker**.

## Step 5: Security Probes **[A+]** — one cycle per probe
On a local or staging instance; record requests and responses.
- **5.1** Prompt-injection attempts (each supported language).
- **5.2** Session/tenant isolation probe.
- **5.3** Payment/PII input probe (blocked and not logged).
- **5.4** Rate-limit probe.
- **5.5** Oversized, bidi, and control-character input.

## Step 6: Failure Drills **[A+]** — one cycle per drill
Break **one** dependency per unit on a local or staging instance, following the drill table in the references and PROFILE drill targets: **6.1** primary LLM · **6.2** all LLMs · **6.3** search/catalog provider · **6.4** cache · **6.5** database. For each, record: HTTP status, user-visible message, fabricated data (must be none), and **time to response** against the latency budget. Any 500 or fabricated output = **Blocker**. Exceeding the latency budget = **Major**. Restore the dependency before stopping.

## Step 7: Performance & Load — one cycle per sub-step
- **7.1 [A+]** Latency: P50/P95 for cache hit and cache miss from traces or a 100-request sample, vs targets.
- **7.2 [A+]/[H]** Load test (**staging only**, fake providers first, then a short capped live run if approved) at normal peak and sale peak from `system-design.md`. Record the first component to saturate (CPU, memory, provider 429s).

## Step 8: Cost Review **[A]/[H]**
Measured or estimated unit cost per uncached request vs target; cache hit ratio; projected monthly bill at target scale. Verify hard money guards: cloud budget alarms **[H]**, provider spend caps **[H]**, app-level quotas/spend cap **[A]**. An unbounded-cost path = **Blocker** for public launch.

## Step 9: Staging Rehearsal **[H]** — one cycle per sub-step
The agent prepares each checklist from the runbook and guides the human through it in micro-steps. Any step needing improvisation = **Major** (fix the runbook in this cycle).
- **9.1** Local full-stack container run.
- **9.2** Secrets set up and staging deploy.
- **9.3** Scenario script against the staging URL.
- **9.4** Timed rollback rehearsal.
- **9.5** Secret-rotation rehearsal.

## Step 10: Observability & Alerting **[H]/[A]** — one cycle per sub-step
- **10.1** The human answers within 5 minutes using the tools only: traffic and P95 last hour; the full trace of one request ID; today's LLM spend; fallback usage today and why.
- **10.2** Who gets alerted if the primary provider fails now: fire at least one alert and confirm it is received end to end.

## Step 11: New RC, Final Regression & 🛑 GO / NO-GO GATE
1. **Propose a new RC tag** on the `launch-fix/<version>` HEAD (e.g. `v0.1.0-rc3`); create it locally only after approval. Skip if no fix commits were made.
2. **Final whole-project regression** on that tag: all offline gates, an independent architecture & invariant review of the full `launch-fix` diff (`<starting RC>..HEAD`), and, if approved with stated cost, a short live smoke run of the scenario script. Any failure → resolve with `problem-solving` before the verdict.
3. Classify every finding:
   | Severity | Meaning |
   |:---|:---|
   | **Blocker** | Security/privacy hole, legal exposure, data loss, fabricated output, unbounded cost, failing automated gate |
   | **Major** | Visible quality or performance problem, NFR missed, runbook gap, untested fallback |
   | **Minor** | Cosmetic, rare, documentation polish |
4. Verdict rules:
   - **GO:** 0 open or deferred Blockers and Majors for the chosen launch type, final regression green, and every [H] item confirmed.
   - **GO (closed beta only):** as above, *except* deferred items the human explicitly accepts as beta risks with compensating controls (invite-only, provider spend caps), each recorded with owner and deadline.
   - **NO-GO:** any unaccepted deferred Blocker, any ⏭️ Not-run item in Steps 1, 4, 5, or 6, or a failing final regression.
5. Fill in the report: scorecard, findings with final status, fix log, accepted risks, the verdict, and a **soft-launch plan** (internal → closed beta → one market → all) with the metrics to watch daily for 14 days.
6. Present: the verdict, what was fixed during the review, any deferred items and accepted risks needing sign-off, pending [H] items, and the proposed next actions. **Stop and wait.** Don't push, merge, tag a release, or deploy.

## Step 12: After the Decision — 🛑 stop
- **NO-GO:** only the deferred items remain (everything else was fixed during the review). Resolve them with `problem-solving` (guided [H] micro-steps for external blockers), or convert genuinely large ones to work via `sdd-replan` mode B / `sdd-research-backlog`. Then rerun this skill in *Re-check* mode on the same `launch-fix` branch.
- **GO:** with approval of each action: merge `launch-fix/<version>` into the main branch (`merge --no-ff` or PR per PROFILE), push, create the final release tag (e.g. `v0.1.0`), record the decision and approvers in the report, and add a release note via `sdd-changelog`. Deployment itself follows the runbook and is done or approved by the human.
