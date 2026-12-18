---
name: sdd-research-backlog
description: Captures out-of-scope ideas, research, or enhancements into spec/backlog/ for sdd-replan Mode B without altering current scope. Distinct from spec/deferrals.md (Minor defects).
---

# sdd-research-backlog — Keep Ideas, Don't Derail Work

Rules: `.agents/skills/sdd-conventions/SKILL.md` (`CONV §2, §6`).

## Backlog vs Deferrals (`CONV §6`)
- **`spec/backlog/`**: out-of-scope ideas, research, enhancements, non-defect tech debt (uncommitted).
- **`spec/deferrals.md`**: strictly human-approved non-floor `Minor` defects with `Owner` & `Expiry` (never logged here; never bypasses Zero-Deferral Floor).

## Steps
1. **Stay in scope**: never edit app code, `spec/roadmap.md`, or active feature specs.
2. **Explore**: check code/docs/web; ask 1-4 questions (recommended first) and record decisions.
3. **Write**: create/update `spec/backlog/<YYYY-MM-DD>-<slug>.md` via `sdd-conventions/templates/backlog-item.md`.
4. **Index**: update `spec/backlog/README.md` (`| Date | Item | Type | Status | Raised during |`).
5. **Commit**: `docs(backlog): <summary>`; report path. Schedule via `sdd-replan` Mode B (`Status: Scheduled`).
