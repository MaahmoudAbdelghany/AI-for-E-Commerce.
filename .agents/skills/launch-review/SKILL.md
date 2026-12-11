---
name: launch-review
description: Pre-launch readiness review for any project before it goes live for real users (production, public beta, or closed beta). Use when the user says "review before launch", "launch review", "are we ready to go live", "go/no-go", "pre-production review", "مراجعة قبل الإطلاق", or "هل المشروع جاهز للإطلاق". Runs step by step with a human stop after every step and every sub-step (each lens, drill, probe): freezes a release candidate, runs automated gates, then reviews functionality, AI quality, security, failure handling, performance, cost, deployment, observability, and legal readiness. Collects evidence, classifies findings (Blocker / Major / Minor), updates the report after every stop, and ends at a Go / No-Go gate. Never deploys, tags, pushes, or spends live API money without explicit human approval.
---

# launch-review: Step-by-Step Pre-Launch Review & Go/No-Go Gate

> **Place in the SDD lifecycle:** runs once, after **all** roadmap phases are merged (`sdd-phase` Step 6) and **`sdd-project-wrapup`** (full project architecture & concepts guides) is complete. It replaces per-phase deep reviews, so check PROFILE "Sensitive Areas" with extra care.

**Inputs (read from disk, never from chat memory):** `spec/mission.md` (targets), `spec/tech.md` (invariants), `spec/sdd-profile.md` (PROFILE: commands, language, sensitive areas, and the **"Launch Review"** section with markets, languages, applicable laws, scenario examples, and failure-drill targets), `spec/system-design.md` (NFRs, gap list), `spec/architecture.md`, `spec/roadmap.md`, deployment runbook (e.g. `infra/**/RUNBOOK.md`), CI workflows, and `CHANGELOG.md`. Skip any that are missing, but name them in the report. If PROFILE has no "Launch Review" section, derive the values from `mission.md`, propose the section to the human at the Step 0 stop, and save it after approval.

**Output:** `spec/launch-reviews/<YYYY-MM-DD>-<rc-tag>/launch-review.md` built from [templates/launch-review-report.md](templates/launch-review-report.md), plus an `evidence/` folder (command logs, screenshots, metric exports).

**Language:** follow PROFILE. Write the report in the artifact language. Talk to the human in the conversation language. For Arabic, follow the RTL rules: wrap in `<div dir="rtl">`, start every line with an Arabic word, and isolate English terms in backticks.

**Detailed checklists:** [references/review-checklists.md](references/review-checklists.md), which holds the per-step checks, scenario-script rules, failure drills, and the legal list.

---

## Step-by-Step Protocol (applies to every step and sub-step)

The human walks through the review with the agent **one small step at a time**. One unit of work per turn, then stop.

1. **Units of work** are the numbered steps 0–12, and inside the big steps each sub-step listed below (e.g. `2.1`, `6.3`). Never run two units in one turn.
2. **At every stop, reply briefly** in the conversation language with:
   - **Done:** what was checked in this unit.
   - **Result:** ✅ / ⚠️ / ❌ / ⏭️, with the key numbers.
   - **New findings:** each with its severity (Blocker / Major / Minor) and a link to the evidence file.
   - **Next:** two lines on what the next unit will do and why, what it needs from the human (a key, a staging URL, a manual check), and, for [A+] units, the **expected number of live calls and estimated cost**.
3. **Update the report file after every unit** (scorecard row, findings table, evidence links), so the review can resume from disk in a fresh conversation.
4. **Approval to move on** = an approval word (PROFILE). Questions or "looks good but…" are not approval: answer, adjust, stop again.
5. **Spend approval:** approving the move to an [A+] unit also approves its live calls/spend, **only if** the previous stop stated the call count and estimated cost. If the real run would exceed that estimate, stop and ask again.
6. **Skip:** if the human says "skip" (or the equivalent in their language), mark the unit ⏭️ Not run with the human's reason, and warn immediately if that skip will force a NO-GO under the Step 11 rules (any ⏭️ in Steps 1, 4, 5, or 6).
7. **Resume:** at the start of a new conversation, read the latest report under `spec/launch-reviews/`, find the first unit without a result, summarize where the review stands, and stop for approval before continuing.

---

## Safety Rules (non-negotiable)
1. **No production actions.** Never deploy, tag, push, merge, rotate secrets, or change cloud resources without explicit human approval of that specific action.
2. **No live spend without approval.** Live LLM/search calls, live evals, and load tests cost money and quota. Follow protocol item 5. Load tests target **staging only, never production**.
3. **Never print, log, or copy secrets** into the report or evidence. Redact keys, tokens, and connection strings.
4. **No fabricated evidence.** Every ✅ needs a real artifact (command output, screenshot, metric). If a check wasn't run, mark it ⏭️ Not run with the reason. Never mark it as passed.
5. **Review only.** Don't fix code inside this skill. Findings go to the report. Fixes go through the normal workflow (`sdd-phase`, `sdd-replan`, or `sdd-research-backlog`).

## Executor Tags
Each check is tagged:
- **[A] Agent:** the agent runs it now (static reading, offline commands).
- **[A+] Agent with approval:** the agent runs it only after the human approves (live keys, staging, spend).
- **[H] Human:** only the human can do it (cloud console, phone testing, legal sign-off). The agent prepares an exact checklist, then stops and records the human's result.

---

## Optional War-Room Units (devils-advocate)
Six optional [A] units use the `devils-advocate` skill to think adversarially: **0.W** launch type · **3.W** scenarios (before 3.1) · **5.W** attacks (before 5.1) · **8.W** cost (before Step 8) · **11.W** verdict, accepted risks, and soft-launch plan (before presenting the verdict) · **12.W** fix plan (NO-GO only). Each is its own unit with its own stop; offer it with a recommendation before that point. Skipping never affects the verdict. Output is recorded as **hypotheses** (`H-xx`), never as findings, until confirmed by real evidence; the dialogue goes to `evidence/war-room-<unit>.md`. Details: [references/war-room.md](references/war-room.md).

## Step 0: Scope & Preconditions — 🛑 stop
1. Ask (one `ask_question` call, recommended answer first):
   - **Launch type:** closed beta, public in one market, or full public. This decides the Go thresholds in Step 11.
   - **Review mode:** *Full* (all steps) or *Re-check* (only items that failed/were not run in the previous report under `spec/launch-reviews/`).
2. Precondition checks **[A]**:
   - `git status --short` is clean, there are no unmerged phase branches for in-scope work, and the roadmap shows the in-scope phases complete.
   - A release-candidate tag exists on HEAD (e.g. `v0.1.0-rc1`). If not, **propose** one and create it only after approval.
   - The last CI run on that commit is green (if the remote is reachable).
3. Any precondition fails → **HALT**. Report what's open and stop. A release candidate can't be reviewed on a moving tree.
4. Create the report folder and copy the template. Record the RC tag and commit SHA. **Every later check refers to this exact commit.**
5. Show the list of units that will run (Re-check mode: only the open ones). Stop.

## Step 1: Automated Quality Gates **[A]** — 🛑 stop
Run every PROFILE command: dependency lock check, lint, format check, type check, full backend and frontend test suites, mandatory extra gates (e.g. golden evals), frontend build. Run independent commands in one batch. Save the logs to `evidence/`.
- Any failure → record a **Blocker**. Static steps (2) may continue; [A+] steps may not run.
- If a tool is missing locally (e.g. Docker), use the CI job result as evidence and say so.

## Step 2: Static Review Lenses **[A]** — 🛑 stop after each lens
One read-only subagent per lens, **one lens per unit**. Give it: the RC commit, `mission.md` targets, `tech.md` invariants, `system-design.md` gap list, and its lens checklist from the references. It returns `severity · area/file:line · finding · evidence · suggested fix`. Deduplicate against earlier findings and map to a `system-design.md` gap ID where one applies.
- **2.1 Security & Privacy:** secrets in repo/history, identity and session handling, injection and guardrails, PII/payment handling, dependency audit, CORS/headers, IAM and network exposure in infra templates.
- **2.2 AI Quality & Safety:** grounding/hallucination controls, scope guardrails, "never say" list, eval coverage (languages, dialects, traps), prompt/model versioning, fallback model eval coverage.
- **2.3 Reliability, Performance & Cost:** timeouts vs latency budget, retries, circuit breakers, graceful degradation, caching, rate limits, quotas and spend caps, autoscaling config, estimated vs targeted unit cost.
- **2.4 Operations & Release:** CI/CD, image immutability, health/readiness probes, runbook completeness (deploy, rollback, secret rotation, incident), observability (traces, dashboards, alerts), backups.
- **2.5 Product, Legal & Docs:** privacy policy, terms, disclaimers, data-source/brand terms, cookie notice, user feedback channel, README/onboarding, changelog. Laws come from PROFILE "Launch Review".

## Step 3: Functional Review (Real-User Scenarios) — 🛑 stop after each sub-step
- **3.1 [A]** Build the scenario script (10–20 rows) from `mission.md` scope, the golden eval set, and PROFILE scenario examples, following the rules in the references. Show it to the human for edits.
- **3.2 [A+]** Run the script against the app with live providers via the API; record request/response JSON and pass/fail per row.
- **3.3 [H]** The human runs the UI-only checks (mobile, RTL/LTR, link clicks) from a checklist the agent prepares; record the results.

## Step 4: AI Quality Review (Live Models) **[A+]** — 🛑 stop after each sub-step
- **4.1** Golden/eval suite against the **real primary model**. Compare to `mission.md` thresholds.
- **4.2** Same suite against the **real fallback model**.
- **4.3** Sample 20 real outputs for language naturalness and unauthorized promises.
Any hallucinated price/link/fact = **Blocker**.

## Step 5: Security Probes **[A+]** — 🛑 stop after each probe
On a local or staging instance; record requests and responses.
- **5.1** Prompt-injection attempts (each supported language).
- **5.2** Session/tenant isolation probe.
- **5.3** Payment/PII input probe (blocked and not logged).
- **5.4** Rate-limit probe.
- **5.5** Oversized, bidi, and control-character input.

## Step 6: Failure Drills **[A+]** — 🛑 stop after each drill
Break **one** dependency per unit on a local or staging instance, following the drill table in the references and PROFILE drill targets: **6.1** primary LLM · **6.2** all LLMs · **6.3** search/catalog provider · **6.4** cache · **6.5** database. For each, record: HTTP status, user-visible message, fabricated data (must be none), and **time to response** against the latency budget. Any 500 or fabricated output = **Blocker**. Exceeding the latency budget = **Major**. Restore the dependency before stopping.

## Step 7: Performance & Load — 🛑 stop after each sub-step
- **7.1 [A+]** Latency: P50/P95 for cache hit and cache miss from traces or a 100-request sample, vs targets.
- **7.2 [A+]/[H]** Load test (**staging only**, fake providers first, then a short capped live run if approved) at normal peak and sale peak from `system-design.md`. Record the first component to saturate (CPU, memory, provider 429s).

## Step 8: Cost Review **[A]/[H]** — 🛑 stop
Measured or estimated unit cost per uncached request vs target; cache hit ratio; projected monthly bill at target scale. Verify hard money guards: cloud budget alarms **[H]**, provider spend caps **[H]**, app-level quotas/spend cap **[A]**. An unbounded-cost path = **Blocker** for public launch.

## Step 9: Staging Rehearsal **[H]** — 🛑 stop after each sub-step
The agent prepares each checklist from the runbook; the human runs it and reports back. Any step needing improvisation = **Major** (fix the runbook).
- **9.1** Local full-stack container run.
- **9.2** Secrets set up and staging deploy.
- **9.3** Scenario script against the staging URL.
- **9.4** Timed rollback rehearsal.
- **9.5** Secret-rotation rehearsal.

## Step 10: Observability & Alerting **[H]/[A]** — 🛑 stop after each sub-step
- **10.1** The human answers within 5 minutes using the tools only: traffic and P95 last hour; the full trace of one request ID; today's LLM spend; fallback usage today and why.
- **10.2** Who gets alerted if the primary provider fails now: fire at least one alert and confirm it is received end to end.

## Step 11: Verdict & 🛑 GO / NO-GO GATE
1. Classify every finding:
   | Severity | Meaning |
   |:---|:---|
   | **Blocker** | Security/privacy hole, legal exposure, data loss, fabricated output, unbounded cost, failing automated gate |
   | **Major** | Visible quality or performance problem, NFR missed, runbook gap, untested fallback |
   | **Minor** | Cosmetic, rare, documentation polish |
2. Verdict rules:
   - **GO:** 0 Blockers, 0 Majors open for the chosen launch type, and every [H] item confirmed.
   - **GO (closed beta only):** 0 Blockers *except* those the human explicitly accepts as beta risks with compensating controls (invite-only, provider spend caps), each recorded with owner and deadline.
   - **NO-GO:** any unaccepted Blocker, any ⏭️ Not-run item in Steps 1, 4, 5, or 6, or a failing automated gate.
3. Fill in the report: scorecard per step, findings table, accepted risks, the verdict, and a **soft-launch plan** (internal → closed beta → one market → all) with the metrics to watch daily for 14 days.
4. Present: the verdict, the Blockers/Majors list, accepted risks needing sign-off, [H] items still pending, and the proposed next actions. **Stop and wait.** Don't tag, deploy, or merge.

## Step 12: After the Decision — 🛑 stop
- **NO-GO:** convert each Blocker/Major into work: a phase or feature via `sdd-replan` mode B (then `sdd-phase`), or a backlog item via `sdd-research-backlog`. When fixed, rerun this skill in *Re-check* mode.
- **GO:** with approval only, create the final release tag (e.g. `v0.1.0`), record the decision and approvers in the report, and add a release note via `sdd-changelog`. Deployment itself follows the runbook and is done or approved by the human.
