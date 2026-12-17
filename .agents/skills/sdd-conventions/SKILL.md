---
name: sdd-conventions
description: Shared reference for every sdd-* Spec-Driven Development skill. Covers the lifecycle, execution modes (6-step phase mode with 4 human stops, optional feature mode, project kickoff guides in sdd-constitution, recommended project wrap-up guides in sdd-project-wrapup, and 6-stage launch review), sources of truth, feature numbering, git branching, human-in-the-loop gates, the clean-slate checklist, the right level of spec detail, and the per-project profile (spec/sdd-profile.md). Read it whenever another sdd-* skill tells you to, or when the user asks how the SDD workflow works.
---

# SDD Conventions (generic, project-agnostic)

> Every `sdd-*` skill follows these rules. Anything **project-specific** (commands, sensitive areas, review lenses, numbering, language) lives in the project's **`spec/sdd-profile.md`**, never in the skills.
> Templates: `.agents/skills/sdd-conventions/templates/`.

---

## 0. Project Profile — read it first
Every `sdd-*` skill starts by reading `spec/sdd-profile.md` in the current project.
- **Missing?** Discover the values from the repo (manifests such as `pyproject.toml`, `package.json`, `go.mod`, `Cargo.toml`, `pom.xml`; lockfiles; CI workflows; `README`; test folders), draft the profile from [`templates/sdd-profile.md`](templates/sdd-profile.md), confirm the uncertain values with the human, and save it. `sdd-constitution` does this as part of its run.
- The profile is part of the constitution: change it through `sdd-replan` (mode C or E).
- If a skill below says "`<profile: X>`", use the value of section X of the profile.

---

## 1. Lifecycle & Execution Modes

| Mode | Default? | Skills | Gates |
|:---|:---|:---|:---|
| **Constitution & Kickoff** | Once, at project start | `sdd-constitution` → `explaining-phase-architecture` + `explaining-phase-concepts` | STOP 1 (constitution review) → STOP 2 (kickoff architecture & core concepts) |
| **Phase mode** | ✅ (unless the profile says otherwise) | `sdd-phase` (orchestrates `sdd-implement`, `sdd-validation`, `problem-solving`, `sdd-changelog`) | 4 stops: spec review → build summary (+ build walkthrough if problems) → phase validation (+ validation walkthrough if problems) → phase closed |
| **Feature mode** | Only when the human explicitly asks | `sdd-feature-spec` → `sdd-implement` ↔ `problem-solving` ↔ `sdd-validation` → `sdd-review` | Gates 1–3 |
| **Project wrap-up** | Recommended after all roadmap phases; may be explicitly postponed at `launch-review` Stage 0 with a documented decision | `sdd-project-wrapup` → `explaining-phase-architecture` + `explaining-phase-concepts` | STOP 1 (full architecture) → STOP 2 (full programming & AI concepts) |
| **Launch review** | Once, after all phases (and recommended wrap-up, or postponed at Stage 0) | `launch-review` (Stages 0–5) → `problem-solving` (streamlined continuous `[A]` remediation + `sdd-validation` Mode B) | Stage 0 Launch Type scope, `Legal/Commercial Track [H]` & Live Test Wallet → Stage 1 gates (`1A`) + dual prelude (`1B/1C`) → Stage 2 parallel static lenses & homogeneous waves (`<= 10` issues) → Stage 3 live AI/security/drills → Stage 4 staged ops → Stage 5 RC & Go / No-Go (100% in-stage technical fixes, zero technical deferrals, post-stage/wave walkthroughs) |

```mermaid
flowchart LR
    C["sdd-constitution<br/>mission / tech / architecture / roadmap / profile"] -->|"step 6 (project start)"| KA["explaining-phase-architecture<br/>+ explaining-phase-concepts"]
    KA --> P["sdd-phase<br/>(default, per phase)"]
    P -->|"step 3, per feature, fresh subagent"| I["sdd-implement"] --> V["sdd-validation"]
    V <-->|"failures ↔ Mode B + Strict Rules"| PS["problem-solving"]
    P -->|"step 6"| CL["sdd-changelog"]
    P --> RP["sdd-replan"] --> P
    P -->|"all phases done (recommended)"| W["sdd-project-wrapup<br/>(full architecture + all concepts)"]
    P -.->|"all phases done (wrap-up postponed at Stage 0)"| LR["launch-review<br/>(Stages 0–5)"]
    W -->|"step 1"| AR["explaining-phase-architecture"]
    W -->|"step 2"| CO["explaining-phase-concepts"]
    W -->|"before launch"| LR
    LR -->|"continuous [A] fixes + 3-level regression + walkthroughs"| PS --> LR
    C -.->|"on request"| F["sdd-feature-spec"] -.-> I
    I -.->|"feature mode only"| R["sdd-review"]
```

| Skill | Use when |
|:---|:---|
| `sdd-constitution` | Creating/regenerating `spec/mission.md`, `spec/tech.md`, `spec/architecture.md`, `spec/roadmap.md`, `spec/sdd-profile.md` (greenfield or brownfield) + kickoff architecture & core concepts guides |
| `sdd-phase` | **Default**: a whole roadmap phase in 6 steps with 4 human stops (spec → build → validate → merge); resolves 100% of real build/validation failures via `problem-solving` + `sdd-validation` and generates micro-step walkthroughs at STOP 2 / STOP 3 when problems occurred |
| `sdd-project-wrapup` | **Recommended** after all roadmap phases are merged and before `launch-review` (may be explicitly postponed at `launch-review` Stage 0 with a documented decision): full-project architecture guide (Step 1) + full-project programming & AI concepts guide (Step 2) |
| `explaining-phase-architecture` | `sdd-constitution` Step 6 (project start), `sdd-project-wrapup` Step 1 (full project), or on-demand when the human asks to explain a specific phase's architecture, folders, and files |
| `explaining-phase-concepts` | `sdd-constitution` Step 6 (project start), `sdd-project-wrapup` Step 2 (full project), or on-demand when the human asks for a specific phase's programming / AI concepts |
| `sdd-feature-spec` | A single feature, only on explicit request |
| `sdd-implement` | Spec approved → write code (directly, or as a per-feature subagent of `sdd-phase`), resolving 100% of real failures (including Minors, zero technical deferrals) via `problem-solving` + `sdd-validation` and reporting structured `Problems Solved` evidence |
| `sdd-validation` | Write `validation.md` (spec mode) or run it (execute mode + Strict Rules); bidirectionally bound to `problem-solving` (failures invoke `problem-solving`, and every `problem-solving` codebase fix runs Mode B + Strict Rules at Level 1) |
| `sdd-review` | Optional: 5-question review / deep review, only on explicit request or in feature mode |
| `sdd-changelog` | Stakeholder-friendly `CHANGELOG.md` updates |
| `sdd-replan` | Between features/phases, change of direction, constitution/process updates |
| `sdd-research-backlog` | Park an idea/research without derailing the current scope |
| `launch-review` | After all phases (and recommended `sdd-project-wrapup`, or postponed at Stage 0): 6-stage (Stages 0–5) pre-launch readiness review with Launch Type scope matrix, zero technical deferrals (100% of verified technical/security/AI/ops/CVE/Minor findings fixed in-stage), `Legal/Commercial Track [H]` for external legal/vendor sign-off only, pre-authorized Live Test Wallet, dual prelude gate (`1B/1C`), parallel static lenses in homogeneous waves (`<= 10` issues), streamlined continuous `[A]` execution, post-stage/wave micro-step walkthroughs, live AI/bot & resilience rigor, staged ops, and Go / No-Go |
| `problem-solving` | Any real verified issue at any time (standalone, inside `sdd-implement`/`sdd-phase`, and inside `launch-review` stages/waves): strict signal-to-noise bar, zero technical deferrals (100% fixed including Minors; only external legal/commercial sign-off in `Legal/Commercial Track [H]`), cross-lens clustering, streamlined continuous `[A]` execution (pausing only for `[A!]` bundles, `[H]` checklists, or 2-strike), formal `sdd-validation` Mode B + Strict Rules binding at Level 1, layer-/language-isolated local commits (`1`–`5` issues), 3-level regression + read-only architecture diff review, and mandatory 4-part micro-step walkthroughs (Artifact + repo file) whenever `>= 1` real problem was solved |

---

## 2. Sources of Truth
- **`spec/` is the single source of truth** for intent: `mission.md`, `tech.md`, `architecture.md`, `roadmap.md`, `sdd-profile.md`, `adr/`, `security/`, plus `features/`, `phases/`, `guides/`, `backlog/`.
- `spec/archive/` is historical: never read it for decisions, never update it.
- Agents are stateless: re-read spec files from disk at the start of every skill. Never rely on memory of an earlier conversation.
- **No-drift rule**: every human-requested change goes into the **spec first**, then the code, in the same step. Never change code alone. Never rename or move files without updating every spec/README reference.

---

## 3. Identity & Folders
- Roadmap ID: `Feature <phase>.<n>`.
- Feature folder: `<profile: Feature Folder Pattern>`, default `spec/features/feature-<phase><nn>-<kebab-slug>/` (two-digit `<nn>`). On a collision with an existing folder, take the next free number. `plan.md` must always state `Roadmap ID: Feature X.Y`.
- Feature folder files: `plan.md`, `requirements.md`, `validation.md`. Optional: `review.md`, and a summary in the human's language (`summary_<lang>.md`).
- Phase folder (phase mode): `spec/phases/phase-<N>-<kebab-slug>/` containing `phase-overview.md` (with validation results in §5 and the Execution Log), plus `walkthrough-build-ar.md` (STOP 2) and `walkthrough-validation-ar.md` (STOP 3) when `>= 1` real problem was solved (omitted when zero problems occurred). `phase-review.md` only if the human asked for a review.
- Project learning guides: `spec/guides/` (`project-kickoff-architecture.md`, `project-kickoff-concepts.md` from `sdd-constitution` Step 6; `project-final-architecture.md`, `project-final-concepts.md` from `sdd-project-wrapup`). Every guide is delivered both as an Artifact and saved permanently here.

---

## 4. Git Strategy (override only via the profile)
| Work type | Branch | From | Merged to the main branch |
|:---|:---|:---|:---|
| Roadmap phase | `phase/<N>-<kebab-slug>` | latest main branch | In `sdd-phase` Step 6, after validation (STOP 3) is approved |
| Constitution / roadmap / process change | `replan/<kebab-topic>` | latest main branch | After the replan is approved |
| Launch-review fixes | `launch-fix/<version>` | the starting release-candidate commit | In `launch-review` Stage 5.2, after a GO is approved |

- One commit per feature (Conventional Commits: `feat(<scope>): implement Feature X.Y <title>`). Spec commits may be separate (`docs(spec): …`).
  - Feature mode: commit after Gate 2.
  - Phase mode: **local** commit once the feature is validated and the orchestrator has verified it. Changes requested at later stops, and fixes from phase validation, become additional `fix(...)` commits; no history rewriting.
- **Push only in feature-mode Gate 2, phase-mode Step 6, or `launch-review` Stage 5.2 (GO, with approval).** Never force-push. Never commit secrets or `.env` files.
- Launch-review fixes: one local `fix(<scope>): … (<finding-IDs>)` commit per layer- and language-homogeneous sub-cluster (1–5 closely related issues) on `launch-fix/<version>` — never mix different languages or architectural layers (e.g. backend, frontend, IaC) in one commit.
- A roadmap checkbox tick may ride on the feature commit. Anything bigger goes to a `replan/` branch.
- Before creating or switching branches: the working tree must be clean, or the human decides what happens to uncommitted work. Never stash or discard human work silently.
- No git repo or no remote? Report it and skip the git steps that need them; don't initialise anything without asking.

---

## 5. Human-in-the-Loop Gates
**Feature mode**

| Gate | Agent stops after… | Unlocks |
|:---|:---|:---|
| Gate 1 | `plan.md`, `requirements.md`, `validation.md` written | implement |
| Gate 2 | implementation + validation run + review report | commit & push |
| Gate 3 | commit + push + changelog, with a quick roadmap check | next feature |

**Phase mode** (`sdd-phase`; 6 steps, 4 human stops, one step per turn)

| Stop | Agent stops after… | Unlocks |
|:---|:---|:---|
| STOP 1 — Spec review | interview + `phase-overview.md` + all feature specs (+ sensitive-area warning if any) | build the whole phase |
| STOP 2 — Build summary | all features built and committed locally (100% of real failures resolved via `problem-solving` + `sdd-validation`) + short what/why summary in chat + `walkthrough-build-ar.md` (Artifact + repo file + chat index, only if `>= 1` real problem was solved; omitted cleanly if `0`) | phase validation |
| STOP 3 — Validation | phase integration validation run, 100% of failures resolved in-stage via `problem-solving` (`sdd-validation` Mode B + Level 2 regression & architecture diff check), recorded in `phase-overview.md §5` + short results + `walkthrough-validation-ar.md` (Artifact + repo file + chat index, only if `>= 1` real problem was solved; omitted cleanly if `0`) | changelog, push, merge |
| STOP 4 — Phase closed | changelog + push + merge + short retrospective | next phase (or `sdd-project-wrapup` after the last phase) |
| Unplanned stop | a feature stays red after 2 fix attempts (two-strike rule), or a fix needs a change to intent, scope, or a `tech.md` invariant | human decision, then resume |

**Project start & wrap-up learning gates**
- **`sdd-constitution`**: STOP 1 (constitution review, including mandatory `spec/architecture.md`) → STOP 2 (kickoff architecture & core project concepts guides saved as Artifacts + `spec/guides/`).
- **`sdd-project-wrapup`** (recommended after all roadmap phases, before `launch-review`; may be explicitly postponed at `launch-review` Stage 0 with a documented reason): STOP 1 (full project architecture across all phases via `explaining-phase-architecture`) → STOP 2 (full project programming & AI concepts across all phases via `explaining-phase-concepts`) → `launch-review`.

No deep review inside phase mode. Once all phases are done, the project runs the recommended `sdd-project-wrapup` (unless explicitly postponed at Stage 0) and then `launch-review`.

**Launch review** (`launch-review`; 6 stages, one stage or wave per turn):
- **Stage 0** (Launch Type scope for Stage 4 operational/scale/HA checks, zero technical deferrals — 100% of verified technical, security, AI-quality, operational, performance, cost, test, doc, dependency CVE, and Minor findings fixed in-stage, `Legal/Commercial Track [H]` strictly for external Legal Counsel and Commercial Vendor/Affiliate Terms sign-off, pre-authorized Live Test Wallet, preconditions & wrap-up check) → **Stage 1** (offline automated gates `1A` + dual prelude gate: `1B` mini security & spend guard and `1C` live semantic & burst pulse) → **Stage 2** (all 5 static lenses `2.1`–`2.5` in parallel + cross-lens root-cause clustering into homogeneous waves capped at `<= 10` issues, activating triage mode when `> 12` open issues) → **Stage 3** (live AI/bot rigor, production-parity evals, live security probes & failure/compound resilience drills `3.1`–`3.5`) → **Stage 4** (staged operational readiness `4.1`–`4.4` with platform-grouped `[H]` checklists and independent automated verification commands) → **Stage 5** (`5.1` new RC tag + final whole-project regression + Go / No-Go gate enforcing the 4-point technical & beta-disclosure floor and `Legal/Commercial Track [H]` rules; `5.2` merge/push/tag/changelog on GO, or remaining blockers on NO-GO).
- **Streamlined continuous `[A]` execution within each stage or wave:** Inspect → Cluster → Fix all standard `[A]` findings continuously via `problem-solving` (formally bound to `sdd-validation` Mode B + Strict Rules on every layer-isolated commit at Level 1) → Level 2 wave regression & fresh read-only subagent architecture diff review → **Stop D** (summary, post-stage/wave 4-part micro-step walkthrough delivered as Artifact + permanent repo file `spec/launch-reviews/<dir>/evidence/walkthrough-<stage-or-wave>-ar.md` + chat index whenever `>= 1` real problem was solved — skipped cleanly if `0` problems occurred — and approval to move on).
- **Mid-stage safety stops fire ONLY for:**
  1. **`[A!]` High-impact decision bundles** (architectural/contract/invariant changes, PROFILE sensitive areas, or material product/cost trade-offs — grouped into `3`–`4` homogeneous bundles with Tier 2 issue cards).
  2. **`[H]` External human-only actions** (platform-grouped concise numbered checklist + independent automated verification command; expands into step-by-step teaching micro-steps only on human request or verification failure).
  3. **Two-strike escalations** (same fix fails twice → stop with a Tier 2 issue card and ask the human).

- Approval words: `<profile: Approval Words>` (default: `approved`, `go ahead`, `proceed`, plus their equivalents in the human's language).
- Anything else (questions, "looks good but…", requested changes) is **not** approval: apply changes (spec first), re-present, wait.
- Never skip a gate.

---

## 6. Language
- Skills, spec files, code, and commits: `<profile: Artifact Language>` (default English).
- Messages to the human: `<profile: Conversation Language>` (default: the language the human writes in). Technical terms, paths, and code stay as-is.

---

## 7. Clean-Slate Checklist (start of every feature or phase)
1. The working tree is clean (or the human decided what to do).
2. The previous feature/phase is committed (and pushed if approved).
3. The right branch is checked out (current `phase/…`, or a new one from the main branch).
4. The next roadmap item still makes sense (quick replan check).
5. Recommend a **fresh conversation / cleared context**, so that the spec, not chat memory, carries intent.

---

## 8. Right Level of Detail
Treat the agent as a highly capable pair programmer.
- **Write**: goals, why, scope/exclusions, user flows, constraints, `tech.md` invariants, success criteria, decisions and trade-offs.
- **Don't write**: variable names, trivial internal structure, line-level instructions.
- Every requirement is testable and traced to a validation check.

---

## 9. Commands
Never hard-code or guess commands. Use `<profile: Commands>` and verify they still exist in the repo before relying on them. A missing capability (e.g. no type checker) means that tier is `Not Applicable` with a justification, until it is added via `sdd-replan`.

