---
name: sdd-constitution
description: Creates or regenerates the SDD constitution (spec/mission.md, spec/tech.md, spec/architecture.md, spec/roadmap.md, spec/sdd-profile.md) with a mandatory Business Viability Gate, Phase 0 Live Walking Skeleton for Standard/Critical tiers, and kickoff guides before Phase 1.
---

# sdd-constitution — Constitution, Business Viability & Kickoff

Rules: `.agents/skills/sdd-conventions/SKILL.md` (`CONV §0-§9`). Branch: `replan/constitution` (if git exists). **Never refactor app code here.**

## Modes
- **Greenfield**: interview-driven. **Brownfield**: discover facts first, interview gaps. **Refresh**: drift report -> `sdd-replan` Mode C.

## Step 1 — Discover & Classify Risk Tier
Separate **verified facts** (file refs) from **assumptions**: manifests, lockfiles, `.env.example` (names only), CI, Dockerfiles, layout, entry points, tests, lint/type/build configs, `git log --oneline -50`, TODOs, old plans (archive under `spec/archive/` if human agrees).
Assign objective **Risk Tier** (`CONV §0`: `Lightweight | Standard | Critical`).

## Step 2 — Interview (3-8 questions, recommended answer first)
1. **Business Viability Gate**: target pain, measurable value/business hypothesis, monetization & unit-economics assumptions, third-party/marketplace ToS & market data-protection feasibility, and explicit **Kill / Pivot Criteria**.
2. Stack/hosting/budget/compliance constraints and non-negotiable `INV-XX` invariants.
3. Sensitive areas (`CONV §0, §7`), roadmap granularity, default mode (`phase` recommended), conversation language, approval words.

## Step 3 — Write Canonical Files
| File | Required Content |
|:---|:---|
| `spec/mission.md` | `Status: Draft` (flips to `Approved (<YYYY-MM-DD>)` at STOP 1); Product, Problem, Users; **Measurable Value / Business Hypothesis**; **Upfront Existential Risk Check** (third-party/marketplace ToS, unit economics, data-protection feasibility + explicit **`Go / Pivot / Stop`** status); **Kill / Pivot Criteria**; Scope in/out, metrics, tone |
| `spec/tech.md` | Stack table (`layer · tech · version · role`), numbered **testable invariants (`INV-01`..)** mapped to automated fitness tests, folder conventions, testing stack, deployment |
| `spec/architecture.md` | **Mandatory** (`spec/system-design.md` strictly optional): overview, Mermaid diagram, end-to-end flows, folder/module structure, boundaries & failure/fallback paths, **single home for NFRs & gap list**, ADR links |
| `spec/roadmap.md` | Living header; for **`Standard`/`Critical`**: schedule mandatory **`Phase 0 — Live Walking Skeleton`** first (thin slice hitting real primary LLM + real data/search provider under Phase 0 Canary Wallet, e.g. `$0.50`, proving plumbing & unit cost); small `- [ ] **Feature X.Y**: title (paths)` steps (`- [x]` if verified built) |
| `spec/sdd-profile.md` | From `.agents/skills/sdd-conventions/templates/sdd-profile.md`: Risk Tier, Deferral Cap (`10/5/20`), Canary Wallet, real commands, Independent Verification commands, Sensitive Areas, Language, Ops schedule |

Also create `spec/backlog/README.md` (empty index). Do not add unrequested docs.

## Step 3.5 — Business Viability Gate & War Room (`references/war-room.md`)
- **`Standard` / `Critical`**: War Room **Session 1** (Mission, Scope & Existential Risk Check via `devils-advocate`) is **MANDATORY** to challenge ToS, legal/data-protection, unit economics, and Kill/Pivot criteria. Ask whether to also run Sessions 2 & 3 (recommended).
- **`Lightweight`**: ask once whether to run War Room sessions.
- Save Maestro output to `spec/decisions/NNNN-constitution-<slug>.md` + `...-transcript.md`. Propose edits; apply only after human approval.

## Step 4 — Self-Check
- [ ] **Business Viability Gate**: `spec/mission.md` has measurable hypothesis, Existential Risk Check with explicit `Go / Pivot / Stop`, and Kill/Pivot criteria.
- [ ] **Phase 0**: `Standard`/`Critical` roadmap starts with `Phase 0 — Live Walking Skeleton` under a Canary Wallet.
- [ ] `spec/architecture.md` owns NFRs & gap list and aligns with `tech.md` and `roadmap.md`.
- [ ] Every `tech.md` `INV-XX` maps to an executable fitness test; profile commands verified (or marked unverified).
- [ ] Facts vs assumptions clear; War Room edits synced across all files.

## Step 5 — STOP 1: Constitution Review
Present summary, Business Viability verdict (`Go / Pivot / Stop`), assumptions, and open questions in conversation language. Apply human edits across all 5 files. On approval:
1. Flip `spec/mission.md` status from `Draft` to `Approved (<YYYY-MM-DD>)`.
2. Commit `docs(spec): establish project constitution`, then proceed to Step 6 (fresh conversation recommended if context is heavy).

## Step 6 — Project Kickoff Guides, Then STOP 2
1. `explaining-phase-architecture` (**Project-Start Mode**) -> Artifact + `spec/guides/project-kickoff-architecture.md`.
2. `explaining-phase-concepts` (**Project-Start Mode**, 4-step method) -> Artifact + `spec/guides/project-kickoff-concepts.md`.
3. Present links and STOP 2. After approval: commit `docs(guides): add project kickoff architecture and concepts guides`; ask before merging `replan/constitution` into main. Next: `sdd-phase` (Phase 0 for `Standard`/`Critical`).
