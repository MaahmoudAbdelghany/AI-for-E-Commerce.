# Stage 0 — Scope, Matrix, Wallet & Preconditions Evidence (2026-12-20)

## 1. Locked Stage 0 Decisions (Confirmed via `/grill-me`)
- **Launch type**: `Closed beta` — invite-only, Egypt (`EG`), Saudi Arabia (`SA`), UAE (`AE`), `<= 200` testers.
- **Risk tier & deferral cap (`CONV §0`, `§6`)**: `Standard` · Deferral cap `<= 10` non-floor Minors (`spec/deferrals.md` not created yet; created only upon first explicit human-approved non-floor Minor deferral).
- **Review mode**: `Full` with import of all `96` prior open findings (`F-01`–`F-96`) from `spec/launch-reviews/2026-12-11-v0.1.0-rc2/launch-review.md` (`Status: Open (imported)` — to be re-verified on `v0.1.0-rc3`). Zero code files changed between `v0.1.0-rc2` (`3d8b002`) and `v0.1.0-rc3` (`80a738e`); only SDD skills, `spec/sdd-profile.md`, prior evidence, and `README.md` changed.
- **`sdd-project-wrapup` (`spec/guides/`)**: `Postponed (Stage 0)` by owner — will run after `launch-review` fixes stabilize.
- **Live Test Wallet (`LIVE_EVAL_MAX_COST_USD`)**: `$2.00` (Closed Beta standard) · Spent so far: `$0.00`.
- **Provider keys (`backend/.env`)**: `GEMINI_API_KEY`, `GROQ_API_KEY`, and `SERPER_API_KEY` are present (`SET`; never printed). Existing key tiers kept for Stage 1–3 code fixes; upgrading `Gemini`/`Groq` API tiers remains a tracked `[H]` gate (`F-94`, `F-96`) before external beta invites.
- **AWS Staging status**: Not provisioned yet. Code and IaC blockers/majors (`F-02`, `F-65`, etc.) will be resolved and verified locally with `Docker` / `Docker Compose` first; AWS staging rehearsal runs in Stage 4.
- **Swarm execution & Cross-Family Model Reviewer (`CONV §7`)**: `/swarm` enabled for parallel Stage 1–5 execution; execution/testing/verification workers run on coordinator model (`Gemini Neon (XHigh)`), with **`Claude Opus 5.5 (High)`** assigned as **Cross-Family Model Reviewer** on Security (`2.1`), Cost (`2.3`), and Architecture diffs.

## 2. Locked `§0` Risk-Based Rigor Matrix (Closed Beta / Standard Tier)
- **Zero-Deferral Floor (100% Mandatory In-Stage — NEVER deferrable):**
  1. Any `Blocker` (`F-02`, `F-03`, `F-65`, `F-85`, and any newly discovered Blocker).
  2. Security / Privacy / PII / Secret leakage findings of **any** severity.
  3. 100% of Exploitable / High / Critical CVEs (`pip-audit`, `npm audit --omit=dev`).
  4. Unbounded Cost / Spend-Control defects (pricing accuracy incl. thinking tokens & retries, spend caps, spend-ledger outage fail-loud/alerting).
  5. AI Hallucination / Grounding violations (`INV-05`) and negative-control eval discrimination.
  6. HTTP 500 on dependency outage (`INV-08`) or failing CI / Quality Gate.
  7. All 4 points of `§5A` Technical & Beta-Disclosure Legal Floor (IP obfuscation & privacy across all routes; bilingual Privacy/Terms/non-affiliation/price/AI & cookie/storage notice; monitored support/data-rights/feedback contact; invite-only + beta acknowledgement + hard cap; accurate `README`/`CHANGELOG`).
- **Controlled Deferral Register (`spec/deferrals.md`):** Non-floor `Minor` items ONLY, human-approved only (`Deferred (human-approved)`), `<= 10` open, non-expired, audited by `check_skills_consistency.py --deferrals spec/deferrals.md --cap 10`.
- **Stage 4 Scope (`Closed Beta`):** Beta load (`10–20 RPS`) on staging, app/provider spend caps & alerts, staging deploy/rollback/rotation rehearsal, 5 observability questions + 1 live alert. Out-of-tier items (public/sale-peak `120 RPS` cloud load, multi-region HA/CDN, multi-node DB migration/failover) marked `N/A (Closed Beta scope)`.
- **`Legal/Commercial Track [H]` (`§5B`):** External local legal counsel (EG/SA/AE PDPL, GDPR) and commercial vendor/affiliate ToS sign-off tracked in report §5 (non-blocking for `GO (closed beta only)`, blocking for Public).

## 3. Verified Preconditions (`2026-12-20`)
- **Working tree (`git status --short`)**: Empty (clean tree on `main` prior to tagging). ✅
- **Phases & branches (`git branch --no-merged main`)**: Empty; `spec/roadmap.md` Phases 1–6 (Features 1.1–6.3) all `[x]` merged into `main`. ✅
- **Starting RC tag**: Annotated local tag `v0.1.0-rc3` created on `80a738e8262ecfa2f1c9d5c76054e790b46d510d` (`docs(readme): add comprehensive project README with setup and proxy caveats`) — local only, not pushed. ✅
- **Fix branch**: `launch-fix/v0.1.0-rc3` branched from `v0.1.0-rc3`. ✅
- **GitHub Actions CI (`gh run view 50432776263`)**: `CI Quality & Eval Gate` on exact SHA `80a738e8262ecfa2f1c9d5c76054e790b46d510d` = **`success`** across all 3 jobs (`Backend Quality & Offline Evals`, `Frontend Quality & Standalone Build`, `Offline Container & Compose Verification`) — https://github.com/MaahmoudAbdelghany/AI-for-E-Commerce./actions/runs/50432776263 ✅
- **Local tooling**:
  - `Docker Engine`: `29.10.2` (`OSType=linux`, `8 CPUs`, `~7.7 GB RAM`, healthy) ✅
  - `Docker Compose`: `v5.8.1` ✅
  - `GitHub CLI (gh)`: `2.108.0` (authenticated as `MaahmoudAbdelghany`) ✅
  - `SDD Skills Consistency`: `check_skills_consistency.py` → `Skills PASS` ✅

## 4. Stage 1C Estimated Live Cost (within `$2.00` Wallet)
- **Route smoke (primary Gemini + fallback Groq + Serper across `/api/v1/chat`, `/api/v1/chat/stream`, `/api/v1/search`)**: ~`6–8` calls (`~$0.006–$0.012`).
- **Burst quota pulse (`15–20` consecutive calls exposing `429`/RPM/TPM)**: ~`15–20` calls (`~$0.015–$0.035`).
- **Total Stage `1C` estimate**: **`~$0.02–$0.05`** (`<= 2.5%` of `$2.00` `LIVE_EVAL_MAX_COST_USD` wallet).
