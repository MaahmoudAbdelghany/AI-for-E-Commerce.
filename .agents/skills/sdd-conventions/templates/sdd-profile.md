# SDD Project Profile — <Project Name>

> Project-specific settings read by every `sdd-*` skill (CONV §0). Change via `sdd-replan`. Mark inferred `(discovered)` vs `(confirmed)`.

## Risk Tier & Rigor Controls (CONV §0, §6)
- **Risk tier**: `<Lightweight | Standard | Critical>` *(active triggers: `<list>`)*
- **Deferral cap**: `<10 (Standard) | 5 (Critical) | 20 (Lightweight)>`
- **Phase canary wallet**: `<$0.50>` *(live smoke/eval cap per phase)*

## Commands
| Purpose | Command |
|:---|:---|
| Install / sync deps | `<uv sync --all-extras --dev / npm ci>` |
| Full test suite | `<uv run pytest -v / npm test>` |
| Targeted tests | `<uv run pytest <file> -v>` |
| Lint / Format | `<uv run ruff check . / format cmd>` |
| Type check / Build | `<uv run mypy . / npm run build / not configured>` |
| Run app (manual) | `<npm run dev -> http://localhost:3000>` |
| Extra gates (evals, e2e, CVE) | `<command + when it applies>` |

## Independent Verification (CONV §7)
- **CI workflow / arbiter**: `<workflow file or parity command>`
- **Invariant fitness tests (`INV-XX`)**: `<command mapping tech.md invariants to tests>`
- **Mutation test (Sensitive Areas)**: `<command — recommended Standard, mandatory Critical>`
- **Cross-family model reviewer**: `<model/provider for Security/Cost/Arch lenses, or "none">`

## Git, Mode & Sensitive Areas
- Main branch: `<main | master>` · Remote: `<origin URL | none>` · Merge: `<PR | merge --no-ff>`
- Default mode: `phase` | `feature` · Feature pattern: `spec/features/feature-<phase><nn>-<slug>/`
- **Sensitive areas** *(phase mode; STOP 2 human diff sample; Mutation Testing; hard launch-review checks)*: `<categories & paths, e.g. src/auth/**, spend_guard.py>`

## Review Lenses & Key Invariants
- Lenses: `1. Security & privacy` · `2. Architecture & INV-XX` · `3. Spec drift` · `4. Test quality` · `5. Cost & reliability`
- Key invariants (`spec/tech.md`): `<INV-01 ... · INV-02 ...>`

## Language & Changelog
- Artifact language: `English` · Conversation: `<e.g. Arabic (RTL)>` · Approval words: `approved, go ahead, proceed, <local>`
- Changelog: `CHANGELOG.md` · Audience: `<stakeholders>` · Product: `<name>`

## Launch Review & Post-Launch Ops (`launch-review`, `sdd-operate`)
- Target markets: `<EG, SA, AE>` · Dialects: `<Arabic, English>` · Laws: `<GDPR, PDPL>` *(not legal advice)*
- Failure-drill targets: `<primary LLM, fallback LLM, search provider, DB, cache>`
- Scenario examples: `<input in market language> -> <expected result>`
- **Post-launch ops (`sdd-operate`)**: Weekly schedule (`<day/cron>`), telemetry & feedback sources (`<logs, cost ledger, feedback>`).
