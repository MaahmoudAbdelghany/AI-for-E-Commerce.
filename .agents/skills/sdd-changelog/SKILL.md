---
name: sdd-changelog
description: Updates CHANGELOG.md in plain stakeholder language after feature approval or phase completion (sdd-phase Step 6 / sdd-replan Mode D), reading specs, logs, and git diff.
---

# sdd-changelog — Talk to Stakeholders

Rules: `.agents/skills/sdd-conventions/SKILL.md` (`CONV`) + `spec/sdd-profile.md` (Language & Changelog).

## File & Format
PROFILE changelog (default `CHANGELOG.md`) in [Keep a Changelog](https://keepachangelog.com) format, artifact language. Create if missing:
```markdown
# Changelog
Notable changes to <product> (see spec/roadmap.md).

## [Unreleased]
### Phase N — <title>
#### Added
- **Feature N.M — <title>**: <user impact> ([spec](spec/features/<folder>/plan.md))
#### Changed / Fixed / Security
```

## Steps
1. Read `plan.md` Objective, `requirements.md`, `review.md` if any (`phase-overview.md` Log & §5 in phase mode), and `git diff --stat`.
2. Add 1-3 bullets under `[Unreleased]` -> Phase -> category (**user impact first**, short tech note; zero secrets/PII/internal URLs) + spec link.
3. Commit with feature (feature mode) or changelog commit (phase mode).
4. **Phase summary**: 2-4 sentences under phase heading (value + limits). On release, move `[Unreleased]` to `## [x.y.z] - YYYY-MM-DD`.

## Self-Check
Non-developer readable · matches verified build/diff · no duplicates.
