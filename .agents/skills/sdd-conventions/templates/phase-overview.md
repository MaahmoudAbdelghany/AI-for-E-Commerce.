# Phase Overview: Phase N — <Phase Title>

- **Branch**: `phase/<N>-<slug>` · **Roadmap**: `spec/roadmap.md` -> Phase N
- **Risk tier & Canary Wallet**: `<Standard/Critical/Lightweight>` · `<$0.50>`
- **Status**: Draft -> Approved (STOP 1: spec review) -> Implementing -> Built (STOP 2) -> Validated (STOP 3) -> Merged (STOP 4)
- **Sensitive areas**: `<PROFILE paths, or "none">`

## 1. Goal & Business Metric Target
Mission goal, user value, and measurable metric target for STOP 4.

## 2. Features & Shared Architecture
| Order | Roadmap ID | Folder | Size | Status | Depends on |
|:---|:---|:---|:---|:---|:---|
| 1 | Feature N.1 | `spec/features/feature-.../` | S/M | Done/Ready/New | - |

| # | Shared Decision | Source | Rationale |
|:---|:---|:---|:---|
| P1 | ... | ... | ... |

Cross-feature data flow (Mermaid welcome) and phase-wide `spec/tech.md` `INV-XX` invariants.

## 3. STOP 2: Live Demo & Sensitive-Area Diff Sample
- **Stakeholder Live Demo**: `<live scenario>` -> `<observed outcome>`
- **Sensitive-Area Human Diff Sample**: `<paths, or "none">` (`<status>`)

## 4. STOP 3: Validation & Phase Mini-Launch-Gate
- [ ] PI.1 — Cross-feature E2E + live canary (Canary Wallet) -> `<expected>`
- [ ] PI.2 — Full suite + Invariant Fitness (`INV-XX`) + Mutation Test (Critical/Sensitive)
- [ ] PI.3 — Lint/type/build + CI Arbiter pass on SHA `<sha>`
- [ ] **Phase Mini-Launch-Gate (5 lenses on phase diff)**: Security/Privacy · Arch/INV · Spec Drift · Cost/Spend · Reliability/Grounding -> `<Pass/Fixed>`

| Check | Command | SHA | Result | Date |
|:---|:---|:---|:---|:---|

## 5. STOP 4: Business Metric & Early Internal Launch
- **Business metric**: `<baseline vs result / Kill-Pivot check>`
- **Early Internal Launch**: `<Triggered (1st value phase) / Not yet / Live>`

## 6. Risks, Stop Conditions & Execution Log
Stop on two-strike failure or spec/invariant conflict.

| Feature | Subagent | Validation | Local commit | Notes |
|:---|:---|:---|:---|:---|
