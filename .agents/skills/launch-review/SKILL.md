---
name: launch-review
description: Pre-launch confirmation & readiness gate (closed beta, one-market public, or full public). Triggers: "review before launch", "launch review", "are we ready to go live", "go/no-go", "pre-production review", "مراجعة قبل الإطلاق", "هل المشروع جاهز للإطلاق". Stages 0-5 under CONV §6 Risk-Based Rigor on launch-fix/<version>.
---

# launch-review: Pre-Launch Confirmation & Readiness Gate

> **Role (CONV §1) & Rigor (CONV §6):** Confirmation gate after all phases (Mini-Launch-Gates + Early Internal Launch) & `sdd-project-wrapup` (or postponed at Stage 0); Stage 2 confirms `< 10` Majors. Zero-Deferral Floor = 100% in-stage (`§0`); non-floor Minors fix or enter `spec/deferrals.md` (`Deferred (human-approved)`) ONLY by human approval <= cap (`Standard=10`, `Critical=5`, `Lightweight=20`); `§5B` = `Legal/Commercial Track [H]`.

**Inputs:** `spec/mission.md`, `spec/tech.md`, `spec/architecture.md` (`system-design.md` opt.), `spec/roadmap.md`, `spec/sdd-profile.md`, `spec/deferrals.md`, runbook, CI, `CHANGELOG.md`, prior report.
**Outputs:** `spec/launch-reviews/<YYYY-MM-DD>-<version>/launch-review.md` ([report](templates/launch-review-report.md)), `evidence/` (cards `issues/<ID>.md` for `[A!]`, `[H]`, 2-strike), **one** `walkthrough-ar.md` (+ Artifact) if `>=1` problem & tier != `Lightweight` (CONV §3), commits on `launch-fix/<version>`. Refs: [review-checklists.md](references/review-checklists.md) (`§0`–`§9`), [`problem-solving`](../problem-solving/SKILL.md), CONV §8 (RTL).

## Cycle, Status & Safety
Stages `0`–`5` (`1A`–`1C`, `2-wave-<N>`, `3.1`–`3.5`, `4.1`–`4.4`, `5.1`–`5.2`) run via `problem-solving`: inspect -> re-verify `Open (imported)` (`Invalid` if non-repro) -> cluster (`>12` -> waves `<=10`) -> continuous `[A]` (repro, commits 1–5, `sdd-validation` L1, No-Drift) -> L2 gates + subagent arch diff + L3 in wallet -> commit report + `evidence/`, Stop D summary (+ next `[A+]` cost), **stop**. Pauses ONLY for `[A!]` (3–4 bundles), `[H]` (platform checklists + auto-verify), or two-strike.
**Status:** `Open (imported)` · `Open` · `Fixed` · `Deferred (human-approved)` · `Legal/Commercial Track [H]` · `Invalid`.
**Safety:** 1 stage/wave per turn. No unapproved deploy/push/merge/tag/secret rotation. Enforce **Live Test Wallet** (`LIVE_EVAL_MAX_COST_USD`, `$2` Beta / `$5` Public); stop before overage or **paid load tests** (staging only). No secret logs or fabricated evidence. Mandatory skip (`1A`/`1B`/`1C` w/ keys/`3.3`–`3.5`) = `⏭️ Not run` -> NO-GO. Out-of-tier Stage 4 = `N/A (Closed Beta scope)`.

## Stage 0: Scope, Matrix, Wallet & Preconditions — 🛑 stop
1. `ask_question` (rec. first): **Launch type** (`Closed beta`/`Public (one market)`/`Full public`), **Mode** (`Full` w/ imports/`Re-check`), **Wallet** (`$2`/`$5`) & keys ready?, `sdd-project-wrapup` (done/postponed).
2. Lock `§0` Matrix & `LIVE_EVAL_MAX_COST_USD`. Fix failing preconditions (`git status --short` clean, phases merged, starting RC tag, CI green) first.
3. Branch `launch-fix/<version>` from RC, init report/imports, show plan & `1C` est. cost, **stop**.

## Stage 1: Automated Gates & Dual Prelude (`1A` -> `1B` -> `1C`)
- **`1A` Offline Gates `[A]`:** Batch PROFILE gates (lock, lint, format, types, tests, offline evals, build) -> `evidence/`. Fail = **Blocker**.
- **`1B` Mini Guard `[A]` (before live calls):** Pass 4 `§0` checks: post-traceback redaction, session/user ID obfuscation, pricing (incl. thinking tokens & retries) + ledger fail-loud/alert, **negative-control eval discrimination** (fails on all-fail stub or `0` grounded). Fail = **Blocker**.
- **`1C` Live Pulse `[A+]`:** Mandatory if keys ready (else Stage 3 start w/ rework warning). Call **every** LLM/search route on primary + fallback for grounded output, then **15–20 burst calls** for `429`/RPM/TPM. Pull adapter/quota fixes here.

## Stage 2: Parallel Static Lenses & Waves `[A]`
Run 5 read-only lenses in parallel on post-Stage-1 SHA (**Cross-Family Model Reviewer** CONV §7 on Security `2.1`, Cost `2.3`, Arch; `< 10` Majors expected): `2.1` Security (`§1`) · `2.2` AI Quality (`§2`) · `2.3` Reliability/Cost (`§3`) · `2.4` Ops (`§4`) · `2.5` Product/Legal (`§5A` floor vs `§5B` `Legal/Commercial Track [H]`). Cluster across lenses, map `architecture.md` gaps, run waves (`>12` -> `<=10`) + Stop D.

## Stage 3: Live AI, Security Probes & Drills (`3.1`–`3.5`)
*(Run `1C` first if deferred.)*
- **`3.1` Script `[A]`:** 10–20 rows (`§6`: langs, multi-turn switch/negation, traps, OOS, bloat). **Stop** for approval.
- **`3.2` Scenarios & UI `[A+]/[H]`:** Live across APIs; human runs `[H]` UI/RTL/mobile/links/disclosures.
- **`3.3` Live AI & Prod-Parity `[A+]`:** Primary + fallback + 20-sample; prod-parity (prod templates, fallback timeouts, live L2), bounded `thinkingBudget`, JSON check *before* breaker success, multi-turn state. Hallucination = **Blocker**.
- **`3.4` Security (`§6`) `[A+]`:** Direct/indirect injection, `Bidi/Cf`/oversized (input + provider output), URL/image allowlists, tenant isolation, PII non-logging across **every** entry point, `429`.
- **`3.5` Drills (`§7`) `[A+]`:** Break 1 dep each (primary LLM, all LLMs, search, cache, DB — 500/fabricated = **Blocker**, > budget = **Major**), **compound cache-outage (0% hit)**, **retry-storm amplification**. Restore all.

## Stage 4: Staged Operational Readiness (`4.1`–`4.4`)
Scoped by Launch Type (`§0`; out-of-tier = `N/A (Closed Beta scope)`): **`4.1` Perf/Load `[A+]/[H]`** (P50/P95; staging beta `10`–`20` RPS vs public/sale peak; approval for paid live load; fix broken harness) · **`4.2` Cost `[A]/[H]`** (unit cost, cache hit, monthly bill; app cap + ledger alert `[A]`, cloud/provider caps `[H]`; unbounded = **Blocker**) · **`4.3` Staging `[H]`** (runbook + auto-verify; improvisation = **Major**) · **`4.4` Observability (`§8`) `[H]/[A]`** (5 live 5-min questions + 1 live alert).

## Stage 5: New RC, Final Regression, GO/NO-GO & Handoff (`5.1`–`5.2`)
### `5.1` New RC, CI Arbiter, Deferral Gate & 🛑 GO/NO-GO
1. Confirm **4-pt `§5A` Legal Floor** & tag local RC on `launch-fix/<version>` HEAD (after approval) if fixes occurred.
2. **CI Arbiter (CONV §7) & Regression:** Green CI on RC SHA, offline gates, subagent diff arch/fitness check (`<start-RC>..HEAD`), live smoke in wallet.
3. **Deferral Gate (CONV §6):** `uv run --no-project python .agents/skills/sdd-conventions/scripts/check_skills_consistency.py --deferrals spec/deferrals.md --cap <N>` -> exit `0`.
4. **Walkthrough (CONV §3):** If `>= 1` problem & tier != `Lightweight`, write `evidence/walkthrough-ar.md` (+ Artifact) via `problem-solving` Step 5.
5. **Verdict:** **GO** (0 open floor/Blocker/Major, Minors `Deferred (human-approved)` unexpired <= cap, `§5B` signed Public, green CI/regr., `[H]` ok) · **GO (closed beta only)** (same + `§5A` ok + `§5` holds only `§5B`/rare `[A!]`) · **NO-GO** (Blocker, open floor, over-cap/expired/unapproved deferral, unsigned `§5B` Public, `⏭️` in `1A`/`1B`/`1C` w/ keys/`3.3`–`3.5`, failing CI/regr.). Update `launch-review.md` (`§1`–`§9`), present, **stop**.

### `5.2` After Decision — 🛑 stop
- **NO-GO:** fix via `problem-solving`, re-run *Re-check*.
- **GO / GO (closed beta only):** with approval per action, merge `launch-fix/<version>`, push, tag, `sdd-changelog`, deploy per runbook, **hand off to `sdd-operate`** (CONV §1).
