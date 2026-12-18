---
name: sdd-conventions
description: Shared SDD conventions (CONV §0-§9): profile & risk tiers, lifecycle, sources of truth, folders, git, gates, Risk-Based Rigor & deferrals, verification, Arabic RTL, and clean-slate rules.
---

# SDD Conventions

> Single source of truth for `sdd-*` skills. Project settings: `spec/sdd-profile.md` (PROFILE). Templates: `.agents/skills/sdd-conventions/templates/`.

## 0. Profile & Objective Risk Tiers (`CONV §0`)
Read `spec/sdd-profile.md` first. If missing, discover from repo configs/CI/tests, draft from [`templates/sdd-profile.md`](templates/sdd-profile.md), confirm uncertain values, save (`sdd-constitution` creates it). Edit via `sdd-replan` (Mode C/E).
- **Risk Tiers** (auto-triggered; never downgraded subjectively):
  - **Critical**: payments/money movement, healthcare/regulated data, multi-tenant high-security, or public high-scale SLA.
  - **Standard** *(floor)*: ANY of per-call LLM/API cost, external users/clients, PII, cloud deployment, or `> 2` phases.
  - **Lightweight**: ONLY internal tools/prototypes/offline scripts with none of those triggers.

## 1. Lifecycle & Execution Modes (`CONV §1`)
| Mode | Skills & Gates |
|:---|:---|
| **Constitution & Viability** | `sdd-constitution` (+ `devils-advocate`, kickoff guides): Business Viability Gate + STOP 1 -> STOP 2 |
| **Phase 0: Walking Skeleton** | `sdd-phase` *(mandatory `Standard`/`Critical`)*: thin live slice (primary LLM + data/search, Canary Wallet) |
| **Phase Mode** *(default)* | `sdd-phase` (`sdd-implement`, `sdd-validation`, `problem-solving`, `sdd-changelog`): STOP 1-4 |
| **Feature Mode** *(on request)* | `sdd-feature-spec` -> `sdd-implement` <-> `problem-solving`/`sdd-validation` -> `sdd-review` (Gates 1-3; non-Sensitive) |
| **Wrap-up & Launch** | `sdd-project-wrapup` (STOP 1-2, or postponed Stage 0) -> `launch-review` (Confirmation Gate 0-5) <-> `problem-solving` |
| **Post-Launch Ops** | `sdd-operate` (weekly report + drift/cost check) -> `sdd-replan` (Mode B/C) |

```mermaid
flowchart LR
    C["Constitution + Viability"] -->|Std/Crit| P0["Phase 0 Skeleton"] --> P["sdd-phase + Mini-Gate"]
    C -->|Light| P
    P -->|1st value| EIL["Early Internal Launch"]
    P <-->|replan/kill| RP["sdd-replan"]
    P --> W["sdd-project-wrapup"] --> LR["launch-review Confirmation Gate"]
    P -.->|postponed S0| LR
    LR -->|GO| OP["sdd-operate"] -->|drift/metric| RP
```

## 2. Sources of Truth & No-Drift Rule (`CONV §2`)
- **Canonical `spec/`**: `mission.md`, `tech.md`, `architecture.md` (mandatory; owns NFRs & gap list), `roadmap.md`, `sdd-profile.md`, `deferrals.md` (created on 1st human-approved deferral), `backlog/README.md`, `ops/YYYY-WW-ops-report.md`. `spec/system-design.md` is strictly optional if present, never required.
- Other dirs: `adr/`, `decisions/`, `features/`, `phases/`, `guides/`, `launch-reviews/`. `spec/archive/` is historical (never read/update).
- **Stateless & No-Drift**: re-read specs from disk every run. Spec edits precede code in the same step; update refs on moves/renames.

## 3. Identity, Folders & Walkthrough Cadence (`CONV §3`)
- **Folders**: `Feature <phase>.<n>` in `<profile: Feature Folder Pattern>` (default `spec/features/feature-<phase><nn>-<slug>/`: `plan.md`, `requirements.md`, `validation.md`, optional `review.md`). Phase: `spec/phases/phase-<N>-<slug>/phase-overview.md`. Guides: `spec/guides/project-{kickoff,final}-{architecture,concepts}.md`.
- **Walkthrough Cadence**: at most **ONE** optional Arabic RTL walkthrough per phase (`spec/phases/phase-<N>-<slug>/walkthrough-ar.md` at STOP 3) and **ONE** per `launch-review` (`spec/launch-reviews/<dir>/evidence/walkthrough-ar.md`), Artifact + repo file + chat link, **only when `>= 1` real problem solved AND tier != `Lightweight`**; skip on `0` problems.

## 4. Git Strategy (`CONV §4`)
- Branches from main (or RC for `launch-fix/`): `phase/<N>-<slug>`, `replan/<topic>`, `launch-fix/<version>`.
- Commits: `feat(<scope>): implement Feature X.Y <title>`; `docs(spec): ...`; launch-review `fix(<scope>): ... (<IDs>)` (1-5 layer/language-homogeneous issues).
- **Never push, merge, or tag without explicit approval.** Never force-push, commit secrets/PII, or stash/discard human work. Clean tree first.

## 5. Human-in-the-Loop Gates (`CONV §5`)
- **Phase mode (`sdd-phase`)**:
  - **STOP 1 — Spec Review**: interview + `phase-overview.md` + feature specs (+ sensitive-area warning).
  - **STOP 2 — Build Summary**: local commits + what/why + **Live Demo** + **Human Diff Sample on Sensitive Areas**.
  - **STOP 3 — Phase Validation**: integration validation + **Phase Mini-Launch-Gate** (5 lenses on phase diff + live canary) + `walkthrough-ar.md` (if `>= 1` problem & non-Lightweight).
  - **STOP 4 — Phase Closed**: changelog + push + merge + **Business Metric Check** + **Early Internal Launch** (after 1st value phase) + retrospective.
  - *Unplanned*: two-strike rule or spec/invariant conflict.
- **Other**: Feature (Gates 1-3); Constitution (STOP 1 -> STOP 2); Wrap-up (STOP 1 -> STOP 2); `launch-review` (Stages 0-5 Confirmation Gate). Approval words: `<profile: Approval Words>` (default `approved, go ahead, proceed` + local equivalents). Never skip a gate.

## 6. Risk-Based Rigor & Automated Deferral Register (`CONV §6`)
- **Unified Finding Status Enum**: `Open (imported) · Open · Fixed · Deferred (human-approved) · Legal/Commercial Track [H] · Invalid`.
- **Zero-Deferral Floor (100% Mandatory In-Stage — NEVER deferrable)**:
  1. Any `Blocker`; 2. Security/Privacy/PII/Secret leakage (any severity); 3. Exploitable/High/Critical CVE; 4. Unbounded Cost/Spend-Control defect; 5. AI Hallucination/Grounding violation; 6. HTTP 500 on dependency outage or Failing CI/Quality Gate; 7. All 4 points of Technical & Beta-Disclosure Legal Floor (`§5A`).
- **Controlled Deferral Register (`spec/deferrals.md`)**: non-floor `Minor` items ONLY (human-approved only; agents never self-defer) with status `Deferred (human-approved)`. Columns: `ID | Severity | Category | Reason | Owner | Expiry (YYYY-MM-DD) | Approved By`. Enforced via:
  `uv run --no-project python .agents/skills/sdd-conventions/scripts/check_skills_consistency.py --deferrals spec/deferrals.md --cap <N>` (defaults: `Standard=10, Critical=5, Lightweight=20`; fails if open `> cap`, `Expiry < today`, or non-Minor/floor category).
- **`Legal/Commercial Track [H]` (`§5B`)**: external Local Legal Counsel & Commercial Vendor/Affiliate Terms sign-off (existential check upfront in Constitution/Phase 0; report §5; non-blocking Closed Beta, blocker Public).

## 7. Independent Verification Signals (`CONV §7`)
- **CI as Arbiter** on exact same SHA before STOP 3 / Stage 5 GO.
- **Executable Architecture Fitness Tests**: map every `tech.md` `INV-XX` to an automated test.
- **Mutation Testing** on Sensitive Areas (recommended `Standard`, mandatory `Critical`).
- **Cross-Family Model Reviewer** for Security/Cost/Arch lenses when configured.
- **Human Diff Sample** on Sensitive Areas + **Stakeholder Live Demo** at STOP 2.

## 8. Language, Arabic RTL & Detail (`CONV §8`)
- Artifacts: `<profile: Artifact Language>` (English); chat: `<profile: Conversation Language>`.
- **Arabic RTL**: wrap Arabic prose in `<div dir="rtl">...</div>`; fences outside; every heading/paragraph/list item starts with Arabic word; English terms in backticks + Arabic descriptor.
- **Detail**: goals, flows, invariants, trade-offs — never variable names/line instructions; testable requirements.

## 9. Clean-Slate & Real Commands (`CONV §9`)
- **Clean slate**: clean tree, prior work committed, right branch, quick replan check, fresh chat recommended.
- **Real commands**: never guess; verify `<profile: Commands>` exist; missing -> `Not Applicable` + justification.
