---
name: launch-review
description: Staged pre-launch readiness review for any project before going live for real users (closed beta, single-market public, or full public). Use when the user says "review before launch", "launch review", "are we ready to go live", "go/no-go", "pre-production review", "مراجعة قبل الإطلاق", or "هل المشروع جاهز للإطلاق". Runs in 6 stages (0–5) using a Proportionality Matrix (mandatory floor vs Deferred Pre-GA), a pre-authorized Live Test Wallet, a dual prelude gate (1A automated gates, 1B mini security & spend guard, 1C live semantic & burst pulse), parallel static review lenses remediated in homogeneous waves (<= 10 issues, triage mode > 12) via the problem-solving skill, live AI/bot rigor, security probes, compound failure drills, staged operational readiness with platform-grouped human verification checklists, and a Stage 5 release candidate, final whole-project regression, and Go / No-Go gate. Fixes are layer-isolated local commits on launch-fix/<version>. Never deploys, pushes, merges, tags, or exceeds authorized live spend without explicit human approval.
---

# launch-review: Staged Pre-Launch Review & Go/No-Go Gate

> **Place in the SDD lifecycle:** runs once, after **all** roadmap phases are merged (`sdd-phase` Step 6). Completing **`sdd-project-wrapup`** beforehand is **recommended**, and may be explicitly **deferred at Stage 0** with a documented decision (e.g., before GA or after closed beta). Launch review replaces per-phase deep reviews, so inspect PROFILE "Sensitive Areas" with extra care.

> **Core principle:** later stages depend on earlier ones (leaking keys, broken spend tracking, or dead live providers in Stage 1 poison Stages 2–4). **Never advance to the next stage or wave while the current one has an open in-scope Blocker or Major.** Inspect → cluster & fix in homogeneous waves → prove nothing else broke → summarize → only then continue.

**Inputs (read from disk, never from chat memory):** `spec/mission.md` (targets), `spec/tech.md` (invariants), `spec/sdd-profile.md` (PROFILE: commands, language, sensitive areas, approval words, and the **"Launch Review"** section with markets, languages, applicable laws, scenario examples, and failure-drill targets), `spec/system-design.md` (NFRs, gap list), `spec/architecture.md`, `spec/roadmap.md`, deployment runbook (e.g. `infra/**/RUNBOOK.md`), CI workflows, `CHANGELOG.md`, and the latest previous report under `spec/launch-reviews/` (if any). Skip any that are missing, but name them in the report. If PROFILE has no "Launch Review" section, derive the values from `mission.md`, propose the section at the Stage 0 stop, and save it after approval.

**Output:** `spec/launch-reviews/<YYYY-MM-DD>-<version>/launch-review.md` built from [templates/launch-review-report.md](templates/launch-review-report.md) (unified around **one** Findings table in `§3`), an `evidence/` folder (command logs, screenshots, metric exports, and full issue cards under `evidence/issues/` for `[A!]`, `[H]`, and 2nd-attempt escalations only), and layer-isolated local fix commits on `launch-fix/<version>`.

**Fixing method:** the [`problem-solving`](../problem-solving/SKILL.md) skill (cross-lens root-cause clustering, Triage & Wave Mode, two-tier diagnosis, layer-/language-isolated commits, homogeneous `[A!]` decision bundles, platform-grouped `[H]` verification checklists, and three-level regression cadence). Read it before the first fix.

**Language:** follow PROFILE. Write the report in the artifact language. Talk to the human in the conversation language. For Arabic, follow the RTL rules: wrap in `<div dir="rtl">`, start every line with an Arabic word, and isolate English terms in backticks.

**Detailed checklists:** [references/review-checklists.md](references/review-checklists.md), which holds the Proportionality Matrix & Stage 1B guard (`§0`), per-lens checks (`§1`–`§5`), scenario & live security probe rules (`§6`), failure & compound resilience drills (`§7`), observability drill questions (`§8`), and soft-launch template (`§9`).

---

## The Stage / Wave Cycle

**Units of work** are the **6 stages (`0`–`5`)** and their sub-stages (`1A`, `1B`, `1C`, `2` waves, `3.1`–`3.5`, `4.1`–`4.4`, `5.1`–`5.2`). When open in-scope issues in a stage exceed **12**, **Triage & Wave Mode** activates: issues are clustered across lenses by shared root cause into dependency-ordered **homogeneous waves**, each capped at **`<= 10` issues OR 1 single layer-homogeneous cluster**. Each stage or wave runs this cycle and closes green before the next starts.

```mermaid
flowchart LR
  A["A. Inspect & Cluster"] -->|"🛑 issues + [A!] bundles"| B["B. Agent fixes (layer-isolated commits)"]
  B -->|"🛑 fix summary + Level 1"| C["C. Human checklists ([H] by platform)"]
  C -->|"🛑 verified [H] items"| D["D. Regression & Close (Level 2)"]
  D -->|"🛑 summary + approval"| E["Next wave / stage"]
  D -->|"new breakage"| B
```

| Stop | What the agent does, then stops |
|:---|:---|
| **A. Inspect & Cluster** | Run the stage's checks (in Stage 2, run all 5 lenses in parallel on the same commit). Record results and evidence. Deduplicate and merge findings sharing one root cause **across all lenses**; re-verify imported open findings on the current commit. Apply the Stage 0 **Proportionality Matrix** (`Deferred (Pre-GA)` vs in-scope). Order remaining issues by dependency, then severity. Activate **Triage & Wave Mode** when open issues **> 12** (wave cap **`<= 10` issues** or 1 layer-homogeneous cluster). Use **two-tier diagnosis**: compact rows in `report §3` for standard `[A]` issues; full issue cards (`evidence/issues/<ID>.md`) only for `[A!]`, `[H]`, and 2nd-attempt escalations. Group `[A!]` plans into **3–4 homogeneous decision bundles** (by domain/layer) and present them here for approval. |
| **B. Agent fixes** | Execute `[A]` and approved `[A!]` issues via `problem-solving` (reproduce first → prove root cause → smallest compliant fix → **Level 1** reproducing + targeted module tests immediately after each commit). Isolate local Conventional Commits by **language and architectural layer (1–5 related issues per commit)**; never mix different languages or layers in one commit. Stop with a short plain-language summary of commits and Level 1 test results. |
| **C. Human checklists `[H]`** | Group `[H]` tasks by **external platform/console** (e.g. Cloud Console, LLM Provider, Search Provider, GitHub/CI, Local Docker) into concise numbered checklists where every item ends with an **independent automated verification command** (never paste secrets in chat). Run automated verification on each completed item. Expand into step-by-step teaching micro-steps **only** when the human asks or automated verification fails. |
| **D. Regression & Close** | Run **Level 2 regression** at the close of every wave/stage: full offline gates (PROFILE Commands) + fresh read-only subagent architecture & invariant review of the wave/stage diff (`git diff <wave-start>..HEAD`) + re-run of earlier checks touched by the fixes. Run **Level 3** live/paid re-checks only when affected and within the authorized **Live Test Wallet** (or after fresh spend approval). Any new breakage becomes a new finding and loops back to B. When green: update the report (`§1`–`§8`), commit report + evidence, and stop with the **Stage / Wave Summary** and a request to continue. |

**Collapsing stops:** if inspection finds no in-scope issues, A and D merge into one stop (summary + approval). If there are no `[H]` issues, skip C. If there are only `[H]` issues, skip B.

### Gate rule (to leave a stage or wave)
- **In-scope Blockers and Majors:** all **Fixed** with passing Level 1 + Level 2 regression evidence (and Level 3 when live behavior is affected).
- **Minors:** fixed now if small and safe; otherwise **Deferred** to the backlog (`sdd-research-backlog`) with a reason.
- **`Deferred (Pre-GA)` (Closed Beta only):** items explicitly allowed by the Stage 0 **Proportionality Matrix** (`references/review-checklists.md` §0) — recorded in `report §3` and `§5` with documented technical rationale (e.g. runtime non-exploitability proof for build-time CVEs), owner, and deadline. They do **NOT** trigger `⏭️ Not run` auto-NO-GO for Closed Beta, and they automatically become mandatory blockers before Public (one market) or Full Public launch.
- **Other deferrals (cannot be fixed now):** require explicit human approval, reason, owner, and deadline recorded in `report §5`. Never downgrade items on the **non-negotiable floor** (`references/review-checklists.md` §0). An unaccepted deferred **Blocker** forces **NO-GO** at Stage 5.1; a deferred **Major** blocks GO unless Closed Beta accepts it as a beta risk with a compensating control.
- **Dependency propagation:** if a deferred issue invalidates a later sub-stage, name it at that sub-stage and mark that dependent sub-stage `⏭️ Not run` with the reason instead of running on a broken base (and warn immediately if it triggers NO-GO at Stage 5.1).

### Stage / Wave summary (Stop D, in the conversation language, ~10 lines, also saved in `report §8`)
1. **What we checked** (stage/wave scope and inspected commit).
2. **What we found** (counts by severity and cross-lens clusters).
3. **What we fixed and how** (plain language, layer-isolated commit IDs).
4. **What was marked `Deferred (Pre-GA)` or deferred, and why.**
5. **Regression & architecture result** (Level 1 / Level 2 / Level 3).
6. **Live Test Wallet spend** (spent this stage, cumulative spent vs Stage 0 cap).
7. **Next stage or wave**, what it needs from the human (keys, staging URL, manual UI check), and for `[A+]` stages the **expected live call count, estimated cost, and remaining wallet balance**.

### Protocol rules
1. **One stage or wave at a time.** Never start the next stage/wave's inspection in the same turn as closing the current one. *(Inside Stage 2, all 5 read-only static lenses `2.1`–`2.5` run in parallel on the same inspected commit.)*
2. **Unified report updated after every stop.** Keep all findings in **one** Findings table (`report §3`), update the Scorecard (`§1` with inspected commit), Targets (`§2`), Fix Log (`§4`), Deferred & Pre-GA Track (`§5`), Pending `[H]` Items (`§6`), and Stage/Wave Summaries (`§8`), and commit report + evidence at Stop D (`docs(launch-review): <stage-or-wave> results`) so any fresh conversation can resume from disk.
3. **Two-tier issue documentation.** Standard clear `[A]` issues stay as compact rows in `report §3`. Create standalone full issue cards (`evidence/issues/<ID>.md`) **only** for `[A!]`, `[H]`, and 2nd-attempt escalations.
4. **Approval to move on** = an approval word (PROFILE). Questions or "looks good but…" are not approval: answer, adjust, and stop again.
5. **Live Test Wallet & spend rule:** At Stage 0, the human authorizes a **Live Test Wallet** (default `$2` Closed Beta / `$5` Public), enforced programmatically (e.g. `LIVE_EVAL_MAX_COST_USD` or equivalent cap). Routine `[A+]` stages (`1C`, `3.2`–`3.5`, `4.1` latency sample, `5.1` live smoke) run within that wallet without per-call spend stops, provided the prior Stop D stated the expected call count and estimated cost and the run fits inside the remaining balance. **Stop and ask for fresh explicit approval** before any run expected to exceed the remaining wallet OR before **any paid load test**.
6. **Skip vs `Deferred (Pre-GA)`:** If the human says "skip" (or equivalent) on an in-scope stage/sub-stage, mark it `⏭️ Not run` with the reason and warn immediately if it forces NO-GO under Stage 5.1 (any `⏭️` in mandatory stages: `1A`, `1B`, `1C` when live keys exist, `3.3`, `3.4`, `3.5`). Authorized `Deferred (Pre-GA)` items under the Proportionality Matrix are tracked in `report §5` and are **not** `⏭️ Not run`.
7. **Platform-grouped `[H]` verification:** Present `[H]` actions grouped by external platform as concise numbered checklists with an independent automated verification command per item; expand into detailed teaching micro-steps only on human request or verification failure.
8. **Resume:** In a new conversation, read the latest report under `spec/launch-reviews/`, check out its `launch-fix/<version>` branch, check cumulative Live Test Wallet spend, locate the first stage or wave whose cycle is not closed (and which stop it reached), summarize status, and stop for approval before continuing.

---

## Safety Rules (non-negotiable)
1. **No production actions.** Never deploy, tag, push, merge, rotate secrets, or change cloud resources without explicit human approval of that specific action. Fixes are **local commits on `launch-fix/<version>` only**.
2. **No unapproved live spend.** Follow Protocol Rule 5 and enforce the Stage 0 Live Test Wallet programmatically (`LIVE_EVAL_MAX_COST_USD` or equivalent). Never exceed the wallet balance or run paid load tests without fresh approval. Load tests target **staging only, never production**.
3. **Never print, log, commit, or ask for secrets.** Redact keys, tokens, and connection strings in all logs, reports, and evidence. Never run live calls before Stage `1B` passes.
4. **No fabricated evidence.** Every `✅` and every `Fixed` requires a real artifact (command output, test log, screenshot, metric, or automated `[H]` verification result). Unrun checks are marked `⏭️ Not run` with the reason; authorized Pre-GA deferrals are marked `Deferred (Pre-GA)` with rationale, owner, and deadline.
5. **Fix safely with isolation.** Fix through `problem-solving`: reproduce first, prove the root cause, isolate commits by language and layer (`1`–`5` related issues), keep spec and code in sync, and never weaken a test, guardrail, or invariant to pass a check. Big, architectural, sensitive-area, or product/cost/provider changes require `[A!]` bundle approval. Two failed attempts at the same fix → stop, write a full issue card, and ask the human.

## Executor Tags (for checks)
- **[A] Agent:** runs immediately (static reading, offline commands, local checks).
- **[A+] Agent with live resources / wallet:** runs against live keys or staging within the authorized Stage 0 Live Test Wallet (or with fresh explicit approval for wallet overage / paid load tests).
- **[H] Human:** requires external access the agent lacks (cloud console, provider billing/quotas, phone testing, legal sign-off). The agent prepares a platform-grouped checklist with automated verification commands where possible, verifies completion, and records the result.

---

## Stage 0: Scope, Proportionality Matrix, Live Test Wallet & Preconditions — 🛑 stop
1. Ask (one `ask_question` call, recommended answer first):
   - **Launch type:** `Closed beta`, `Public (one market)`, or `Full public`. This sets the Proportionality Matrix scope and Stage 5.1 Go thresholds.
   - **Review mode:** *Full* (all stages; if a previous report has open findings, import them into `report §3` as `Open (imported)` to be re-verified in their stage/lens rather than rediscovered), or *Re-check* (only stages/waves with open, deferred, failed, or not-run items from the previous report).
   - **Live Test Wallet & live keys:** authorize the **Live Test Wallet** upfront (default **`$2`** for Closed Beta / **`$5`** for Public; human may adjust), and confirm whether live provider keys are ready now (determines whether Stage `1C` runs in Stage 1 or defers to Stage 3 with a rework warning).
   - **`sdd-project-wrapup` status** (only if not yet complete): run it first or **explicitly defer** it (e.g., before GA or after closed beta) and record that decision in the report header.
2. **Apply the Proportionality Matrix (`references/review-checklists.md` §0) upfront:**
   - Separate the **mandatory non-negotiable floor** (applies to Closed Beta and Public alike — never downgraded) from allowed **`Deferred (Pre-GA)`** items (Closed Beta only; each recorded in `report §5` with technical rationale, owner, and deadline, and **not** counted as `⏭️ Not run`).
   - Open the **parallel slow track** (`report §5`) for non-blocking GA legal counsel and commercial vendor-terms review (tracked with owner and deadline; blocks Public launches while Closed Beta enforces the 4-point technical & beta-disclosure floor at Stage 5.1).
3. **Programmatic wallet cap:** verify or configure the programmatic spend cap (e.g. `LIVE_EVAL_MAX_COST_USD` or equivalent) to enforce the authorized Live Test Wallet.
4. **Precondition checks `[A]`:**
   - `git status --short` is clean, no unmerged phase branches remain for in-scope work, and `spec/roadmap.md` shows in-scope phases complete.
   - `sdd-project-wrapup` is completed or explicitly deferred with a documented decision.
   - A release-candidate tag exists on the starting commit (e.g. `v0.1.0-rc1`). If missing, **propose** one and create it locally only after approval.
   - The last CI run on that commit is green (if the remote is reachable).
   - Any failing precondition is the **first issue of the review**: resolve it via `problem-solving` before Stage 1.
5. **Branch, report & imports:** create `launch-fix/<version>` (e.g. `launch-fix/v0.1.0`) from the RC commit. Create `spec/launch-reviews/<YYYY-MM-DD>-<version>/` and copy [templates/launch-review-report.md](templates/launch-review-report.md). Record starting RC tag, SHA, launch type, review mode, Live Test Wallet cap, and `sdd-project-wrapup` status. Put imported findings in `report §3` as `Open (imported)` (older reports stay read-only archives).
6. **Confirm plan & stop:** show the stages that will run, any pre-classified `Deferred (Pre-GA)` scope, and the expected Stage `1C` call count/cost (if live keys are ready). **Stop** for approval.

## Stage 1: Automated Gates & Dual Prelude Gate (`1A` → `1B` → `1C`)
Stage 1 proves offline health, protects secrets/spend/eval integrity before any live call, and proves live providers return grounded results under burst traffic **before** running static lenses.
- **`1A` Automated Quality Gates `[A]`:**
  Run every PROFILE offline command in batch: dependency lock check, lint, format check, type check, full backend and frontend test suites, mandatory extra gates (e.g. offline golden evals), and frontend build. Save logs to `evidence/`.
  - Any failure is a **Blocker** and must be fixed in this cycle before `1B`.
  - If a tool is missing locally (e.g. Docker), cite the green CI job as evidence and note it, or schedule `[H]` installation if a later stage needs it.
- **`1B` Mini Security & Spend Guard `[A]` (Mandatory 4-check gate BEFORE any live call):**
  Verify all four controls from `references/review-checklists.md` §0 before executing any live request:
  1. **Secret redaction** in config/startup validation errors and exception tracebacks/logs.
  2. **Session/user ID obfuscation** before external tracing or telemetry export.
  3. **Accurate model & search pricing** (including hidden thinking/reasoning tokens and retries) plus **fail-loud / alerting** on spend-ledger outage.
  4. **Negative-control eval discrimination test** proving the eval harness fails when LLMs fail or return `0` grounded results (catching tolerant modes that hide outages).
  Any failure is a **Blocker** and must close with Level 2 regression before `1C`.
- **`1C` Live Semantic & Burst Pulse `[A+]`:**
  - **Mandatory whenever live keys are ready at Stage 0.** If keys are absent at Stage 0, record that explicitly in the report and defer `1C` to the start of Stage 3 with a **rework warning** (later adapter/parsing fixes may invalidate Stage 2 static findings).
  - Run live calls across **EVERY entry point** reaching LLMs or search/catalog providers (e.g. chat endpoint AND direct search/API endpoints) for both **primary and fallback models**, requiring **non-empty semantic grounded results** (never merely `HTTP 200`).
  - Run a **15–20 consecutive request burst** immediately afterward to expose provider `HTTP 429` / RPM / TPM quota ceilings and failover errors early.
  - **Pull initial provider-output parsing and normalization fixes into this bundle** (and resolve provider key/quota upgrades `[H]`) so provider adapters are not edited twice across Stages 1 and 2. Close with Level 2 regression before Stage 2.

## Stage 2: Parallel Static Review Lenses & Homogeneous Wave Remediation `[A]`
Run **all 5 read-only subagent lenses (`2.1`–`2.5`) in parallel** on the same inspected post-Stage-1 commit. Give each subagent: the inspected commit, `mission.md` targets, `tech.md` invariants, `system-design.md` gap list, its lens checklist from `references/review-checklists.md` (`§1`–`§5`), the Stage 0 Proportionality Matrix (`§0`), and imported findings for its area (to re-verify, not rediscover). Each returns `severity · area/file:line · finding · evidence · suggested fix`.
- **`2.1` Security & Privacy (`references/review-checklists.md` §1):** secrets in repo/history, config/exception redaction, **every** entry point enumerated (no guardrail/PII/budget bypass), server-side identity & session/IP obfuscation, user-input AND external-provider output sanitization (`Bidi/Cf`, indirect prompt injection, outbound URL/image **domain allowlists**), PII/payment handling, dependency CVE triage (runtime-exploitable in-scope vs proven non-exploitable `Deferred (Pre-GA)`), CORS/headers, least-privilege IAM & network exposure.
- **`2.2` AI Quality & Safety (`references/review-checklists.md` §2):** grounding/hallucination controls, scope guardrails & "never say" list, negative-control eval discrimination, production-parity eval config, hidden thinking/reasoning token disablement/bounds (`thinkingBudget` or equivalent) & adapter JSON schema validation *before* circuit-breaker success, multi-turn conversation state integrity (market/currency switches, negation, session expiry, context bloat), prompt/model versioning, primary & fallback eval coverage, rule/template fallback quality.
- **`2.3` Reliability, Performance & Cost (`references/review-checklists.md` §3):** timeouts vs latency budget, circuit breakers, bounded retries & **end-to-end call-amplification ceiling** (client × provider × workflow retries with accurate non-duplicated metering), async non-blocking telemetry export, graceful degradation, caching & stampede protection, rate limits, quotas & spend caps, autoscaling config, estimated vs targeted unit cost.
- **`2.4` Operations & Release (`references/review-checklists.md` §4):** CI/CD gates, immutable image tags, strict liveness vs readiness separation (`/livez` vs `/readyz`, no secret leakage), runbook completeness (deploy, rollback, secret rotation, incident), observability (traces, dashboards, alerts), backups, staging/production separation.
- **`2.5` Product, Legal & Docs (`references/review-checklists.md` §5):** split strictly into **(A) Technical & Beta-Disclosure Legal Floor** (in-scope before any beta invitee: Privacy Policy, Terms, non-affiliation/price/AI disclaimers, `localStorage`/cookie notice in UI in all project languages, real data-rights/support & feedback channels, accurate README/changelog) vs **(B) Full GA Legal & Commercial Sign-Off** (local legal counsel review against PROFILE laws + commercial third-party/API/affiliate terms — tracked on the parallel `Deferred (Pre-GA)` slow track for Closed Beta, blocking Public launch). *(Not legal advice; legal sign-off is `[H]`.)*

**Cross-Lens Clustering & Homogeneous Wave Execution:**
1. **Deduplicate & cluster across all 5 lenses** by shared root cause (never fragment one root cause across lenses), map applicable `system-design.md` gap IDs, and classify allowed `Deferred (Pre-GA)` items per Stage 0.
2. **Triage & Wave Mode (`> 12` open issues):** partition in-scope issues into dependency-ordered **homogeneous waves** capped at **`<= 10` issues OR 1 single layer-homogeneous cluster** per wave.
3. **Decision bundles & isolated commits:** group `[A!]` plans into **3–4 homogeneous decision bundles** (by domain/layer). Commit fixes in **language- and layer-isolated local commits (1–5 related issues each)** with **Level 1** targeted tests per commit, and close every wave with **Level 2** full offline gates + independent read-only subagent architecture diff review (`git diff <wave-start>..HEAD`).

## Stage 3: Live AI/Bot Rigor, Security Probes & Failure Drills (`3.1`–`3.5`)
*(If Stage `1C` was deferred at Stage 0 due to missing keys, run `1C` first here once keys are ready, before `3.1`.)*
- **`3.1` Functional Scenario Script `[A]`:** Build 10–20 scenario rows from `mission.md` scope, the golden eval set, and PROFILE scenario examples following `references/review-checklists.md` §6 (including multi-turn market/currency switches, negation, domain traps, ambiguity, out-of-scope, and session-bloat cases). Show it to the human for edits and approval.
- **`3.2` Live Functional Scenarios & Human UI Checklist `[A+]/[H]`:** Run the approved scenario script against the app with live providers across APIs, recording request/response JSON and pass/fail per row. The human runs the concise `[H]` UI checklist prepared by the agent (mobile layout, RTL/LTR rendering, live outbound link verification, and visible beta UI disclosures/notices in all project languages); record results.
- **`3.3` Live AI Quality & Production-Parity Evals `[A+]`:**
  - Run the eval suite against the **real primary model**, the **real fallback model**, and inspect a **20-output real sample** for language naturalness and unauthorized promises. Compare against `mission.md` thresholds.
  - Verify **production-parity config** (production explain/template mode, real fallback timeouts, live cache L2 — never relaxed eval-only flags).
  - Verify **hidden thinking-token isolation/disablement** (`thinkingBudget` or equivalent) and **adapter JSON validation *before* circuit-breaker success**.
  - Verify **multi-turn conversation state integrity** (market/currency switches, negation, session expiry, and context-window bloat).
  - **Any hallucinated price, link, or fact = Blocker.**
- **`3.4` Live Security Probes `[A+]`** (local or staging instance; record requests, responses, and logs):
  - **Direct prompt injection** (all supported languages/dialects).
  - **Indirect prompt injection** planted inside an external provider/catalog payload during secondary LLM calls (e.g. summarization, ranking, explanation).
  - **`Bidi/Cf`, control-character, and oversized-payload sanitization** on **both** user inputs AND external provider outputs.
  - **Outbound URL and image domain allowlist** verification (blocking untrusted hosts / open redirects).
  - **Session/tenant isolation** probe.
  - **PII/payment input blocking & non-logging** across **EVERY entry point** (chat, direct search/API endpoints, traces/logs).
  - **Rate-limit** probe.
- **`3.5` Failure Drills & Compound Resilience `[A+]`** (`references/review-checklists.md` §7, local or staging only; restore every dependency before stopping):
  - Break **one dependency at a time**: primary LLM · all LLMs · search/catalog provider · cache · database. Record HTTP status, user-visible message, fabricated data (must be none), and time to response vs latency budget. Any HTTP 500 or fabricated output = **Blocker**; exceeding the latency budget = **Major**.
  - **Compound cache-outage drill:** stop cache under a multi-request flow (`0%` cache hit ratio) and measure both **latency budget** and **cost explosion** to confirm bounded resilience without cascade failure.
  - **End-to-end call-amplification ceiling check:** inject transient `5xx`/`429` responses and verify total end-to-end call multiplication (client × provider × workflow retries) and spend metering stay within the documented ceiling with no double-counting.

## Stage 4: Staged Operational Readiness (`4.1`–`4.4`)
Scoped by the Stage 0 **Proportionality Matrix** (`references/review-checklists.md` §0).
- **`4.1` Staged Performance & Load `[A+]/[H]`:**
  - Latency: measure P50/P95 for cache hit and cache miss from traces or a 100-request sample vs `mission.md` targets.
  - Load test (**staging only, never production**; fake providers first, then a short capped live run only with fresh explicit approval): run **realistic beta load** (e.g. `10`–`20` RPS) for Closed Beta, or normal peak and sale peak from `system-design.md` for Public launches. Record the first component to saturate (CPU, memory, DB, provider `429`s).
  - Any broken load-test tool required for the target launch tier is fixed **in-scope** here, never deferred.
- **`4.2` Cost Review & Money Guards `[A]/[H]`:**
  - Verify measured or estimated unit cost per uncached request vs `mission.md` target, cache hit ratio, and projected monthly bill at target scale.
  - Verify hard money guards: app-level quotas/spend cap + ledger-outage alerting `[A]`, cloud budget alarms `[H]`, and provider spend caps `[H]`.
  - Any unbounded-cost path = **Blocker**.
- **`4.3` Staging Rehearsal `[H]`:**
  - Deliver **platform-grouped concise checklists** from the runbook scoped by the Proportionality Matrix (local full-stack container run, secrets setup & staging deploy, scenario script against staging URL, timed rollback rehearsal, plus secret-rotation and backup-restore rehearsals when in scope).
  - Every item ends with an **independent automated verification command**; expand into teaching micro-steps only on request or verification failure. Any step requiring improvisation = **Major** (fix the runbook in this cycle).
- **`4.4` Observability & Alerting Drill `[H]/[A]` (`references/review-checklists.md` §8):**
  - **5-minute diagnostic questions:** the human answers using live observability tools only (traffic & P95 last hour, full trace of one request ID, today's LLM spend, fallback usage today and why).
  - **Live end-to-end alert test:** fire at least one real alert (e.g. primary provider failure or spend/error alarm) and confirm end-to-end receipt by the responder.

## Stage 5: New RC, Final Regression, GO/NO-GO Gate & Post-Decision (`5.1`–`5.2`)

### `5.1` New RC, Final Whole-Project Regression & 🛑 GO / NO-GO GATE
1. **Enforce the 4-Point Technical & Beta-Disclosure Legal Floor** (mandatory before inviting ANY external beta user — never waived):
   - **Privacy & IP obfuscation** enforced across every entry point and log/trace stream.
   - **UI legal & beta disclosures** published in **all** project languages: Privacy Policy, Terms of Use, non-affiliation / price-accuracy / AI disclaimers, and `localStorage`/cookie notice.
   - **Real data-rights & support contact channel** active and verified.
   - **Invite-only access control, explicit beta acknowledgement, and hard spend cap** active.
   *(Full local legal counsel review and commercial vendor-terms sign-off run on the parallel `Deferred (Pre-GA)` track with owner & deadline and block `Public (one market)` and `Full public` launches.)*
2. **Propose & tag new RC locally:** propose a fresh RC tag on `launch-fix/<version>` HEAD (e.g. `v0.1.0-rc3`); create it locally only after explicit approval (skip if no fix commits were made).
3. **Final whole-project regression** on that RC tag: all offline PROFILE quality gates, a fresh read-only subagent architecture & invariant review of the full `launch-fix` diff (`<starting RC>..HEAD`), and a short live smoke run of the scenario script (within the remaining Live Test Wallet or after explicit spend approval with stated call count and cost). Any failure → resolve via `problem-solving` before the verdict.
4. **Classify every finding:**
   | Severity | Meaning |
   |:---|:---|
   | **Blocker** | Security/privacy hole, breached 4-point legal floor (or GA legal exposure for public), data loss, hallucinated/fabricated output, unbounded cost, HTTP 500 on dependency outage, failing automated gate |
   | **Major** | Visible quality or performance problem, NFR missed, broken target-tier load/eval harness, runbook gap, untested fallback |
   | **Minor** | Cosmetic, rare edge case, documentation polish |
5. **Verdict rules:**
   - **GO:** `0` open or deferred Blockers and Majors for the chosen launch type (including full GA legal & commercial sign-off for Public launches), final regression green, and every `[H]` item confirmed.
   - **GO (closed beta only):** 4-point Technical & Beta-Disclosure Legal Floor confirmed, `0` open in-scope Blockers or Majors, final regression green, every in-scope `[H]` item confirmed, and every remaining item is either an authorized **`Deferred (Pre-GA)`** item under the Proportionality Matrix (which does **NOT** trigger `⏭️ Not run` auto-NO-GO for Closed Beta) or an explicitly accepted beta risk with compensating controls — each recorded in `report §5` with rationale, owner, and deadline.
   - **NO-GO:** any unaccepted deferred Blocker, any gap in the 4-point Technical & Beta-Disclosure Legal Floor, any `⏭️ Not run` in mandatory stages (**`1A`, `1B`, `1C` when live keys exist, `3.3`, `3.4`, `3.5`**), or a failing final regression.
6. **Complete the report (`§1`–`§9`):** Scorecard (`§1`), Targets vs Measured including Live Test Wallet spend (`§2`), unified Findings table (`§3`), wave Fix Log (`§4`), Deferred Items & Pre-GA Track (`§5`), Pending Human Items (`§6`), **soft-launch plan** from `references/review-checklists.md` §9 (`§7`), Stage & Wave Summaries (`§8`), and Decision Record (`§9`).
7. **Present & stop:** present the verdict, summary of fixed waves/commits, Live Test Wallet total spend, 4-point legal floor confirmation, `Deferred (Pre-GA)` items and accepted risks needing sign-off, pending `[H]` items, and proposed next actions. **Stop and wait.** Never push, merge, tag a release, or deploy without explicit approval.

### `5.2` After the Decision — 🛑 stop
- **NO-GO:** only the blocking/deferred items remain. Resolve them with `problem-solving` (using platform-grouped `[H]` checklists with automated verification for external blockers), or convert genuinely large scope changes via `sdd-replan` mode B / `sdd-research-backlog`. Then re-run this skill in *Re-check* mode on the same `launch-fix/<version>` branch.
- **GO / GO (closed beta only):** with explicit approval for **each** action: merge `launch-fix/<version>` into the main branch (`merge --no-ff` or PR per PROFILE), push, create the release tag (e.g. `v0.1.0` or `v0.1.0-beta.1`), record the decision and approvers in `report §9`, and add release notes via `sdd-changelog`. Deployment follows the runbook and is done or explicitly approved by the human.
