# Issue Records — Two-Tier Templates

## Format A — Compact Row (Standard `[A]` Issues)

> **When to use:** Record standard, clear `[A]` issues directly as one row in the caller's unified Findings table (no standalone `evidence/issues/<ID>.md` file needed). Still requires a proven root cause with `file:line` or log evidence before fixing.

| ID | Severity | Stage / Lens | Cluster / Wave | Area / file:line | Finding | Root cause | Executor | Fix commit(s) | Gap ID | Status |
|:---|:---|:---|:---|:---|:---|:---|:---|:---|:---|:---|
| F-30 | Major | 2.2 AI Quality | 1C-Catalog / Wave 1C | `app/catalog/parser.py:114` | Localized currency symbols dropped when parsing prices | Regex matched ASCII `$`/`USD` only (repro test + `parser.py:114`) | [A] | `a1b2c3d` | G-04 | Fixed |

Allowed **Status** values: `Open (imported)` · `Open` · `Fixed` · `Deferred (Pre-GA)` · `Deferred` · `Accepted risk` · `Invalid`.

---

## Format B — Full Issue Card (`[A!]`, `[H]`, and 2nd-Attempt Escalations)

> **When to use:** Required for every `[A!]` plan-approval fix, every `[H]` human-guided fix (or mixed-class issue), and any `[A]` issue escalated after two failed fix attempts (two-strike rule). Save under `evidence/issues/<ID>.md` when called by `launch-review`.

### <ID> — <short title>

- **Severity**: Blocker / Major / Minor
- **Source**: <stage / lens / failing command / user report> · **Evidence**: `<evidence file or file:line>`
- **Cluster / Wave**: <root-cause cluster> / <wave ID, e.g. Wave 2-A>
- **Re-verified on**: `<commit-sha>` — <still reproduces / already fixed / invalid>
- **Depends on / blocks**: <other issue IDs, or —>

**What is the problem?** <one or two plain sentences: the visible symptom>

**Why does it happen? (root cause)** <the proven cause + concrete evidence that proves it; for 2nd-attempt escalations, include what was tried, why it failed, and what was learned>

**Solutions**

| # | Option | Pros | Cons | Effort / risk |
|:---|:---|:---|:---|:---|
| 1 | <recommended> | | | |
| 2 | | | | |
| 3 | | | | |

**Chosen**: option <n> — <why>

**Executor**: [A!] Agent after plan approval (bundle: <homogeneous decision bundle>) / [H] Human-guided (platform: <platform>; checklist items: <1. … · 2. …>) / Mixed (<e.g. 1. [H] update quota · 2. [A] update adapter>)

**Automated verification command**: `<independent command proving completion — mandatory for [H] parts, optional for [A!]>` · **Expected result**: <observable pass criterion>

**Fix**: <what changed, in plain language> · **Commit(s)**: `<sha(s)>` · **Reproducing test / check**: `<test id or check>`

**Regression**: Level 1 (per commit: repro + touched-module unit tests) <✅/❌> · Level 2 (wave: full offline gates <✅/❌ + log> · architecture diff check <✅/findings> · affected earlier checks <✅/❌/N/A>) · Level 3 (live/wallet re-check) <✅/❌/not needed/⏭️ + cost vs wallet>

**Status**: Open / Fixed (<commit SHA + regression evidence>) / Deferred (Pre-GA: technical rationale, non-exploitability or compensating control, owner, deadline) / Deferred (<reason, owner, date, approved by>) / Accepted risk (<compensating control, approved by>) / Invalid (<verification evidence>)
