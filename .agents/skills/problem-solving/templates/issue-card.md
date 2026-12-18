# Issue Records — Two-Tier Templates

## Format A — Compact Row (`[A]` Issues)
Record `[A]` issues as one row in the caller's Findings table (no `evidence/issues/<ID>.md`). Requires proven root cause, `sdd-validation` tiers + N/A reasons, and walkthrough ref.

| ID | Sev | Lens | Wave | file:line | Finding | Root cause | Exec | SHA | sdd-validation (tiers, N/A reasons, evidence) | Walkthrough | Gap | Status |
|:---|:---|:---|:---|:---|:---|:---|:---|:---|:---|:---|:---|:---|
| F-30 | M | 2.2 | 2-w1 | `parser.py:114` | Currency dropped | ASCII `$` regex | [A] | `a1b2c3d` | T1 ✅ (`pytest` 14/14); T3 ✅; T2/T6/T7 N/A (pure parser: no I/O/UI/API) | [walkthrough-ar.md](<evidence/walkthrough-ar.md>) | G-04 | Fixed |

**Status:** `Open (imported)` · `Open` · `Fixed` · `Deferred (human-approved)` · `Legal/Commercial Track [H]` · `Invalid`.

> **CONV §6 Risk-Based Rigor:** Zero-Deferral Floor (Blockers, Security/Privacy/PII/Secrets, High/Critical/Exploitable CVEs, Unbounded Cost, AI Hallucination/Grounding, HTTP 500 on outage / Failing CI, `§5A` Legal Floor) = 100% `Fixed` in-stage. Non-floor Minors -> `Deferred (human-approved)` in `spec/deferrals.md` ONLY via human approval within cap. `Legal/Commercial Track [H]` = `§5B` only.

## Format B — Full Card (`[A!]`, `[H]`, 2-Strike Escalations)
Save at `evidence/issues/<ID>.md` for `[A!]`, `[H]` (or mixed), and 2-strike escalations.

### <ID> — <short title>
- **Sev**: Blocker/Major/Minor · **Source**: <stage/lens> · **Evidence**: `<file:line or log>`
- **Wave**: <cluster/wave> · **Re-verified**: `<sha>` · **Deps**: <IDs or —>
- **Problem**: <1–2 sentences> · **Root cause**: <cause + evidence; 2nd strike: tried/failed/learned>

| # | Option | Pros | Cons | Effort/Risk |
|:---|:---|:---|:---|:---|
| 1 | <recommended> | | | |
| 2 | | | | |

- **Chosen**: option <n> — <why> · **Executor**: `[A!]` / `[H]` / Mixed
- **Auto-verify**: `<mandatory for [H]>` · **Expected**: <pass criterion>
- **Fix**: <summary> · **Commit(s)**: `<sha(s) or [H]>` · **Repro**: `<test/check>`
- **`sdd-validation` Mode B**: T1 Unit `<✅/❌ cmd, or ⏭️ N/A — reason>` · T2 Integration `<...>` · T3 Error/Edge `<...>` · T6 Manual/Visual `<...>` · T7 API/CLI `<...>` · No-Drift `<spec paths or N/A — reason>`
- **Regression**: L1 `<✅/❌>` · L2 gates + arch diff (`architecture.md`, `tech.md`, `sdd-profile.md`) `<✅/findings>` · L3 `<✅/❌/N/A + cost>`
- **Walkthrough**: `[walkthrough-ar.md](<path>)` *(if `Fixed` & tier != `Lightweight`)*
- **Status**: `Open (imported)` / `Open` / `Fixed (<evidence>)` / `Deferred (human-approved) (<deferrals.md ID, approver, expiry>)` / `Legal/Commercial Track [H] (<owner, due>)` / `Invalid (<evidence>)`
