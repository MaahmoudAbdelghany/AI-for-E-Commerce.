---
name: sdd-operate
description: Post-launch operational loop for SDD projects. Runs Weekly Ops Reviews (unit cost/spend drift, live eval & schema parse drift, model/API deprecation watch, 7-day feedback-to-eval SLA, deferral register audit -> spec/ops/YYYY-WW-ops-report.md) and Incident Mode (blameless postmortem, problem-solving fix + mandatory prevention test/eval, optional sdd-replan Mode C), with canary rollouts and prod safety controls.
---

# sdd-operate — Post-Launch Operations & Incident Loop

Rules: read `.agents/skills/sdd-conventions/SKILL.md` (CONV §0, §1, §2, §6) and `spec/sdd-profile.md` (Risk Tier: `Lightweight` / `Standard` / `Critical`) first.

> **Lifecycle (CONV §1):** runs continuously after `launch-review` GO (and Early Internal Launch), feeding telemetry, user feedback, and provider changes into `problem-solving`, `sdd-validation`, `sdd-research-backlog`, and `sdd-replan`.

---

## Trigger 1 — Weekly Ops Review

Run weekly (or on demand) and write a concise **`spec/ops/YYYY-WW-ops-report.md`**.

Execute these **Five Weekly Checks**:

1. **Unit Cost & Spend Drift:** Compare per-request/per-user token, API, and infra cost plus daily/monthly spend against `spec/mission.md`, `spec/architecture.md` NFRs, and caps. Flag `> 15%` drift or cap breaches.
2. **Live Eval & Provider/Data Parse Drift:** Run live eval probes and check structured-output / schema-parse error rates to catch silent upstream model shifts, prompt regressions, or provider/API schema breaks.
3. **Model & External API Deprecation Watch:** Check active models, SDKs, and external APIs for sunset notices. Any deprecation **`< 60 days`** away **must** schedule a migration via `sdd-replan` Mode B.
4. **Feedback-to-Eval Loop (7-Day SLA):** Triage every `👎`, support escalation, and failure sample within **7 days**, converting each confirmed failure into a deterministic regression test or live eval case before closing.
5. **Deferral Register Audit:** If `spec/deferrals.md` exists, run:
   ```bash
   uv run --no-project python .agents/skills/sdd-conventions/scripts/check_skills_consistency.py --deferrals spec/deferrals.md
   ```
   Any expired item, over-cap count, non-`Minor` severity, or Zero-Deferral-Floor violation is blocking and requires immediate `problem-solving` remediation or human decision.

**Report (`spec/ops/YYYY-WW-ops-report.md`) contents:**
- Period (`YYYY-WW`), Risk Tier, status (`Healthy` / `Degraded` / `Action Required`).
- Table of the 5 checks (metric, target in `spec/mission.md` & `spec/architecture.md`, status, action).
- Feedback-to-Eval SLA queue (`< 7 days`), `< 60 days` deprecations, and linked `problem-solving` / `sdd-research-backlog` / `sdd-replan` items.

---

## Trigger 2 — Incident Mode

Run on any prod alert, SLA/NFR breach, silent parse break, or live failure:

1. **Contain (Human-Approved):** Propose immediate containment (flag disable, canary rollback, rate-limit tightening). Never mutate prod without explicit human approval.
2. **Blameless Postmortem:** Record timeline, impact, detection gap, and proven root cause in `spec/ops/YYYY-WW-ops-report.md`.
3. **Fix via `problem-solving`:** Patch root cause with `problem-solving` + `sdd-validation` Mode B.
4. **Mandatory Prevention Test / Eval:** Never close an incident until a deterministic test or live eval case reproducing the failure passes.
5. **Spec Sync (`sdd-replan` Mode C, optional):** Update `spec/architecture.md`, `spec/tech.md`, or `spec/sdd-profile.md` (and `spec/system-design.md` if present, optional) if NFRs or contracts changed.

---

## Progressive Rollout & Feature Flags Standard

Required for **`Standard`** and **`Critical`** tiers (recommended for `Lightweight`):
- **Feature Flags:** Gate new AI models, prompts, ranking logic, or external integrations behind a runtime flag with an instant kill-switch.
- **Canary Rollout:** Promote **`5% -> 25% -> 100%`** with a soak window per stage.
- **Explicit Rollback Trigger:** Define numeric abort thresholds pre-rollout (error rate, parse failure spike, p95 latency, `👎` spike, or cost breach) that halt promotion and revert immediately.

---

## Operational Safety Rules

- **Human Approval Required:** Never mutate production data/infra, rotate keys/secrets, scale paid quotas, or flip prod flags without explicit human approval.
- **No Silent Deferral Extensions:** Never extend `Expiry` or alter `Approved By` in `spec/deferrals.md` without explicit human approval.
- **No-Drift:** Sync `spec/mission.md`, `spec/architecture.md`, and `spec/tech.md` whenever ops thresholds or runtime dependencies change.
