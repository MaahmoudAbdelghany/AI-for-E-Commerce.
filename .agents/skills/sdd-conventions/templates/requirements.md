# Requirements: Feature X.Y — <Feature Title>

> Behaviours and constraints, not micro-details. Every requirement must be testable and mapped in `validation.md`.

## 1. Functional Requirements
| ID | Requirement | Validated by (`validation.md`) |
|:---|:---|:---|
| R1 | The system must … | T1.1 |

## 2. Non-Functional Requirements
| ID | Requirement (performance, security, privacy, spend cap, grounding, i18n…) | Validated by |
|:---|:---|:---|
| NFR1 | … | T3.2, T4.2 |

## 3. Constraints (`spec/tech.md` Invariants & Boundaries)
- **C1**: Must satisfy `spec/tech.md` `<INV-XX>` (and `spec/architecture.md` NFRs).
- **C2**: Must not modify `<module/behaviour>` outside scope.

## 4. Dependencies & Assumptions
- Depends on: Feature X.Y, external services, env var names only (never values).
- Assumptions (confirmed or accepted at Gate 1 / STOP 1).
