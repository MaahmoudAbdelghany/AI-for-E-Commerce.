# Issue Records — Two-Tier Templates

## Format A — Compact Row (Standard `[A]` Issues)

> **When to use:** Record standard, clear `[A]` issues directly as one row in the caller's unified Findings table (no standalone `evidence/issues/<ID>.md` file needed). Still requires a proven root cause with `file:line` or log evidence before fixing, formal `sdd-validation` Mode B tiers & N/A technical justifications, and a link to the stage/wave walkthrough.

| ID | Severity | Stage / Lens | Cluster / Wave | Area / file:line | Finding | Root cause | Executor | Fix commit(s) | sdd-validation (tiers, N/A justifications & evidence) | Walkthrough ref | Gap ID | Status |
|:---|:---|:---|:---|:---|:---|:---|:---|:---|:---|:---|:---|:---|
| F-30 | Major | 2.2 AI Quality | 2-Catalog / 2-wave-1 | `src/catalog/parser.py:114` | Localized currency symbols dropped when parsing prices | Regex matched ASCII `$`/`USD` only (repro test + `parser.py:114`) | [A] | `a1b2c3d` | T1 Unit ✅ (`pytest tests/test_parser.py` 14/14); T3 Error/Edge ✅ (malformed/empty symbols); T2/T6/T7 N/A (pure stateless parser: no I/O, UI, or endpoint) | [walkthrough-2-wave-1-ar.md](evidence/walkthrough-2-wave-1-ar.md) | G-04 | Fixed |

Allowed **Status** values: `Open (imported)` · `Open` · `Fixed` · `Legal/Commercial Track [H]` · `Invalid`.

> **Zero Technical Deferrals:** **100%** of real technical, security, AI-quality, operational, performance, cost, test, doc, dependency CVE, and Minor findings must be fixed in-stage. `Legal/Commercial Track [H]` is strictly limited to external non-technical Legal Counsel review and Commercial Vendor/Affiliate Terms sign-off. Out-of-scope product enhancement ideas go to `sdd-research-backlog`.

---

## Format B — Full Issue Card (`[A!]`, `[H]`, and 2nd-Attempt Escalations)

> **When to use:** Required for every `[A!]` high-impact decision fix, every `[H]` external human-only blocker (or mixed-class issue), and any `[A]` issue escalated after two failed fix attempts (two-strike rule). Save under `evidence/issues/<ID>.md` when called by `launch-review`.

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

**Executor**: [A!] High-impact decision after plan approval (bundle: <homogeneous decision bundle>) / [H] External human-only blocker (platform: <platform>; checklist items: <1. … · 2. …>) / Mixed (<e.g. 1. [H] update quota · 2. [A] update adapter>)

**Automated verification command**: `<independent command proving completion — mandatory for [H] parts, optional for [A!]>` · **Expected result**: <observable pass criterion>

**Fix**: <what changed, in plain language> · **Commit(s)**: `<sha(s) or external [H] only>` · **Reproducing test / check**: `<test id or check>`

**Verification (`sdd-validation` Mode B & Strict Rules)**:
- **Tier 1 (Unit)**: `<✅/❌ + exact command & output, or ⏭️ N/A — technical justification>`
- **Tier 2 (Integration)**: `<✅/❌ + exact command & output, or ⏭️ N/A — technical justification>`
- **Tier 3 (Error & Edge)**: `<✅/❌ + exact command & output, or ⏭️ N/A — technical justification>`
- **Tier 6 (Manual / Visual)**: `<exact numbered steps + human confirmation, or ⏭️ N/A — technical justification>`
- **Tier 7 (API / CLI / App)**: `<✅/❌ + non-interactive command & output, or ⏭️ N/A — technical justification>`
- **No-Drift Spec Sync**: `<updated validation.md / plan.md / requirements.md paths, or N/A — intended behavior & contracts unchanged>`

**Regression (Three-Level Cadence)**:
- **Level 1 (per commit)**: `sdd-validation` Mode B tiers above `<✅/❌>`
- **Level 2 (wave)**: full offline PROFILE gates / Tiers 4–5 + extra gates `<✅/❌ + log>` · fresh read-only subagent architecture/invariant diff check against `spec/architecture.md`, `spec/tech.md`, `spec/sdd-profile.md` `<✅/findings>` · affected earlier checks `<✅/❌/N/A>`
- **Level 3 (live / wallet)**: `<✅/❌/not needed + cost vs wallet>`

**Walkthrough ref**: `[<walkthrough-stage-or-wave-ar.md>](<relative-or-file-link>)` *(mandatory whenever status is `Fixed`, including verified `[H]` items; `N/A` only for `Invalid` or `Legal/Commercial Track [H]`)*

**Status**: `Open (imported)` / `Open` / `Fixed (<commit SHA(s) + sdd-validation & regression evidence, or automated [H] verification output>)` / `Legal/Commercial Track [H] (<external Legal Counsel review or Commercial Vendor/Affiliate Terms sign-off, owner, target date>)` / `Invalid (<re-verification evidence>)`
