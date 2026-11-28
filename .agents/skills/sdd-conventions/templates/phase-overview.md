# Phase Overview: Phase N — <Phase Title>

- **Phase branch**: `phase/<N>-<slug>`
- **Roadmap section**: `spec/roadmap.md` → Phase N
- **Execution mode**: Phase mode (7 steps, stop after each)
- **Status**: Draft → Approved (STOP 1: architecture) → Implementing → Built (STOP 2) → Validated (STOP 3) → Merged (Step 7)
- **Architecture explanation**: <link to the artifact from Step 1>
- **Sensitive areas touched**: <PROFILE sensitive paths touched by this phase, or "none">

---

## 1. Phase Goal & Why
Which mission goal this phase serves and what it delivers for users once complete.

## 2. Features in This Phase
| Order | Roadmap ID | Folder | Size | Status | Depends on |
|:---|:---|:---|:---|:---|:---|
| 1 | Feature N.1 | `spec/features/feature-…/` | S/M | ✅ Done / ⏳ Spec ready / 🆕 New | — |

Merge/split decisions made during the interview: …

## 3. Shared Decisions (apply to all features)
| # | Decision | Source (human answer / tech.md / ADR / agent default) | Rationale |
|:---|:---|:---|:---|
| P1 | … | … | … |

## 4. Cross-Feature Architecture & Data Flow
How the features connect (Mermaid welcome), shared modules, interfaces between features, and the `tech.md` invariants that apply phase-wide.

## 5. Phase-Level Integration Validation (run in Step 5)
- [ ] PI.1 — <end-to-end scenario across features> → <expected>
- [ ] PI.2 — Full suite: `<profile: Full test suite>`
- [ ] PI.3 — Lint / type / build: `<profile commands>`
- [ ] PI.4 — Extra gates if applicable: `<profile: Extra gates>`

| Check | Command | Result | Date |
|:---|:---|:---|:---|

## 6. Risks & Stop Conditions
| Risk | Mitigation |
|:---|:---|

Stop and ask the human if: a feature stays red after 2 fix attempts, or a fix needs a change to intent, scope, or a `tech.md` invariant.

## 7. Execution Log (filled by the orchestrator)
| Feature | Subagent result | Validation | Local commit | Notes |
|:---|:---|:---|:---|:---|

