# Step 0 — Preconditions Evidence (2026-12-11)

## Working tree
- `git status --short` → empty (clean working tree on `main`, synced with `origin/main`). ✅

## Branches & Roadmap
- `git branch --no-merged main` → empty (all phase and replan branches merged into `main`). ✅
- `spec/roadmap.md`: Phases 1–6 (Features 1.1–6.3) all checked `[x]`. ✅
- Note: `sdd-project-wrapup` guides (`spec/guides/`) were explicitly deferred by the project owner to start `launch-review` now.

## Release candidate
- No tag existed on HEAD `3d8b002edc2d4cdb6999e9e3c71dedf4f3eeca51` initially (previous tag `v0.1.0-rc1` pointed to `009f74b` before Phases 5–6).
- With explicit human approval: `git tag -a v0.1.0-rc2 -m "Release candidate 2 for launch review (post Phases 5-6)"` (local only, not pushed).
- `git show --no-patch v0.1.0-rc2` confirms annotated tag `v0.1.0-rc2` at `3d8b002edc2d4cdb6999e9e3c71dedf4f3eeca51` (`Merge replan/sdd-process-project-explanations: move architecture and concepts guides to project start and wrap-up`). ✅

## CI
- `.github/workflows/ci.yml` and `.github/workflows/live-evals.yml` present.
- `gh` CLI is not installed locally; agent could not query remote GitHub Actions directly.
- Human confirmation (`[H]`, 2026-12-11): project owner confirmed the latest GitHub Actions CI run on `main` @ `3d8b002` is **green** ✅.
