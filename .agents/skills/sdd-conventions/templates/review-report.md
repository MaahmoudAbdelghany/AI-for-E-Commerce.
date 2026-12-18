# Post-Validation Review: Feature X.Y — <Feature Title>

## 1. Validation & CI Summary
- Automated tests + Invariant Fitness Tests: `<N passed, 0 failed>` (`<command>`)
- Regression (full suite): `<N passed, 0 failed>` · Lint/Type/Build: `<clean / issues>`
- CI Arbiter SHA `<sha>`: `<Pass / Fail>` · Manual/Visual: `<verified / pending>`
- Tiers marked N/A: `<list + justification present? yes/no>`

## 2. The 5 Core Questions
| # | Question | Verdict | Evidence |
|:---|:---|:---|:---|
| 1 | Does it work? | ✅ / ❌ | … |
| 2 | Matches spec (`R`/`NFR`/`C`, no scope creep)? | ✅ / ❌ | … |
| 3 | Respects `tech.md` `INV-XX` & `architecture.md`? | ✅ / ❌ | … |
| 4 | Diff free of unrelated changes? | ✅ / ❌ | … |
| 5 | Existing behaviour unbroken? | ✅ / ❌ | … |

## 3. Deep Review (if run)
Status enum (CONV §6): `Open (imported) · Open · Fixed · Deferred (human-approved) · Legal/Commercial Track [H] · Invalid`.

| Lens | Finding | Severity | Status | Ref (commit / `spec/deferrals.md` / `spec/backlog/`) |
|:---|:---|:---|:---|:---|

## 4. Spec Sync & Verdict
- Spec files synced / drift fixed: `<list or "none">`
- **Status**: `APPROVED-PENDING-HUMAN` | `REVISION NEEDED`
- **Proposed commit**: `feat(<scope>): implement Feature X.Y <title>` (Gate 2)
