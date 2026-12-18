# War Room for the Constitution (Step 3.5)

Uses `devils-advocate` (`.agents/skills/devils-advocate/SKILL.md`) to stress-test the drafted constitution before Step 4 and STOP 1.

## Mandatory vs Optional Policy
- **`Standard` / `Critical` tiers**: **Session 1 is MANDATORY** to challenge the Business Viability Gate (third-party/marketplace ToS, monetization/unit economics, market data-protection feasibility, Kill/Pivot Criteria). Ask once (`ask_question`) whether to also run Sessions 2 & 3 (recommended).
- **`Lightweight` tier**: ask once whether to run or skip (recommended skip for throwaway prototypes/tiny internal scripts).

## Sessions (one per turn, stop after each)
| # | Session | Files | Must Challenge |
|:---|:---|:---|:---|
| 1 | Mission, Scope & Existential Risk *(mandatory Standard/Critical)* | `spec/mission.md` | Real pain, measurable hypothesis, ToS traps, unit economics, data-protection feasibility (`Go / Pivot / Stop`), Kill/Pivot Criteria, MVP scope. |
| 2 | Tech, Architecture & Invariants | `spec/tech.md`, `spec/architecture.md`, `spec/sdd-profile.md` | Budget/scale fit, cost/request, fallback modes, security/privacy, testable `INV-XX` fitness mappings, Sensitive Areas. |
| 3 | Roadmap & Walking Skeleton | `spec/roadmap.md` | Phase 0 Live Walking Skeleton scope/Canary Wallet, phase order, risky work front-loaded, earliest value. |

## Execution & Outputs
1. Read drafted files from disk + interview answers; pass drafted decisions and constraints as `devils-advocate` Goal/Problem.
2. Run full deliberation (Expert -> Architect -> Devil's Advocate & Clueless User fatal flaws -> Evolution -> Maestro).
3. Maestro outputs decision, rejected alternatives, fatal flaws resolved, accepted risks, and **concrete proposed edits** per file.
4. Save `spec/decisions/NNNN-constitution-<slug>.md` (**Context · Decision · Rejected alternatives · Fatal flaws resolved · Accepted risks · Proposed edits · Status**) + `...-transcript.md`.

## Applying Results
- **Never auto-edit constitution files.** Present file-by-file edits and stop; apply only on human approval, then mark record `Accepted` (or `Rejected`).
- Verify any version, pricing, or quota mentioned before writing it into `spec/tech.md`.
