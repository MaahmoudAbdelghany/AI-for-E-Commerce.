# Validation Criteria: Feature X.Y — <Feature Title>

## 1. Success Definition
One paragraph: what evidence proves this feature succeeds.

## 2. Requirement Traceability
| Requirement | Checks |
|:---|:---|
| R1 | T1.1, T2.1 |
| NFR1 | T3.2, T4.2 |

## 3. Verification Tiers
Each tier has real checks **or** `Status: Not Applicable` + technical justification.

### Tier 1: Unit Verification
- [ ] T1.1 — `<input>` -> `<expected>` (`<file>::<test>`)

### Tier 2: Integration Verification
- [ ] T2.1 — `<A -> B -> C flow and expected state>`

### Tier 3: Error & Edge-Case Verification
- [ ] T3.1 — Abnormal: `<invalid input>` -> `<graceful behaviour>`
- [ ] T3.2 — Boundary: `<limit / timeout>` -> `<expected>`

### Tier 4: Regression & Invariant Fitness Tests
- [ ] T4.1 — Full suite: `<profile: Full test suite>`
- [ ] T4.2 — **Executable Invariant Fitness Tests**: `<profile: Invariant fitness tests>` (`spec/tech.md` `INV-XX`)

### Tier 5: Build, Lint, Type & CI Arbiter
- [ ] T5.1 — `<profile: Lint>`, `<Type check>`, `<Build>` (or N/A + justification)
- [ ] T5.2 — **CI Arbiter Confirmation**: `<profile: CI workflow/arbiter>` passed on SHA `<sha>`

### Tier 6: Manual / Visual Verification
- [ ] T6.1 — `<profile: Run app>` -> `<steps>` -> `<observed output>`

### Tier 7: API / CLI Checks
- [ ] T7.1 — `<real command/request>` -> `<expected output>`

### Extra Gates (if applicable)
- [ ] TX.1 — `<profile: Extra gates / Mutation test>`

## 4. Commands & Results
```text
<targeted test cmd>
<full suite + invariant fitness cmd>
<lint / CI parity cmd>
```
| Check | Result (Pass/Fail/N/A) | Evidence (counts, summary, SHA) |
|:---|:---|:---|
