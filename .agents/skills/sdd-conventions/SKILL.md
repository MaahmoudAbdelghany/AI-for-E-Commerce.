---
name: sdd-conventions
description: Shared reference for every sdd-* Spec-Driven Development skill. Covers the lifecycle, execution modes (7-step phase mode with a stop after each step, optional feature mode, final launch review), sources of truth, feature numbering, git branching, human-in-the-loop gates, the clean-slate checklist, the right level of spec detail, and the per-project profile (spec/sdd-profile.md). Read it whenever another sdd-* skill tells you to, or when the user asks how the SDD workflow works.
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
| **Phase mode** | ✅ (unless the profile says otherwise) | `sdd-phase` (orchestrates the others) | 5 stops: architecture review → build summary → phase validation → concepts → phase closed |
| **Feature mode** | Only when the human explicitly asks | `sdd-feature-spec` → `sdd-implement` → `sdd-validation` → `sdd-review` | Gates 1–3 |
| **Launch review** | Once, after all roadmap phases are done | `launch-review` | Go / No-Go |

```mermaid
flowchart LR
    C["sdd-constitution<br/>mission / tech / roadmap / profile"] --> P["sdd-phase<br/>(default)"]
    P -->|"step 1"| AR["explaining-phase-architecture"]
    P -->|"step 3, per feature, fresh subagent"| I["sdd-implement"] --> V["sdd-validation"]
    P -->|"step 6"| CO["explaining-phase-concepts"]
    P -->|"step 7"| CL["sdd-changelog"]
    P --> RP["sdd-replan"] --> P
    P -->|"all phases done"| LR["launch-review"]
    C -.->|"on request"| F["sdd-feature-spec"] -.-> I
    I -.->|"feature mode only"| R["sdd-review"]
```

| Skill | Use when |
|:---|:---|
| `sdd-constitution` | Creating/regenerating `spec/mission.md`, `spec/tech.md`, `spec/roadmap.md`, `spec/sdd-profile.md` (greenfield or brownfield) |
| `sdd-phase` | **Default**: a whole roadmap phase in 7 steps with a human stop after each |
| `explaining-phase-architecture` | `sdd-phase` Step 1, or whenever the human asks to explain a phase's architecture, folders, and files |
| `explaining-phase-concepts` | `sdd-phase` Step 6, or whenever the human asks for a phase's programming / AI concepts |
| `sdd-feature-spec` | A single feature, only on explicit request |
| `sdd-implement` | Spec approved → write code (directly, or as a per-feature subagent of `sdd-phase`) |
| `sdd-validation` | Write `validation.md` (spec mode) or run it (execute mode) |
| `sdd-review` | Optional: 5-question review / deep review, only on explicit request or in feature mode |
| `sdd-changelog` | Stakeholder-friendly `CHANGELOG.md` updates |
| `sdd-replan` | Between features/phases, change of direction, constitution/process updates |
| `sdd-research-backlog` | Park an idea/research without derailing the current scope |
| `launch-review` | After all phases: pre-launch readiness review and Go / No-Go |

---

## 2. Sources of Truth
- **`spec/` is the single source of truth** for intent: `mission.md`, `tech.md`, `roadmap.md`, `sdd-profile.md`, optional `architecture.md`, `adr/`, `security/`, plus `features/`, `phases/`, `backlog/`.
- `spec/archive/` is historical: never read it for decisions, never update it.
- Agents are stateless: re-read spec files from disk at the start of every skill. Never rely on memory of an earlier conversation.
- **No-drift rule**: every human-requested change goes into the **spec first**, then the code, in the same step. Never change code alone. Never rename or move files without updating every spec/README reference.

---

## 3. Identity & Folders
- Roadmap ID: `Feature <phase>.<n>`.
- Feature folder: `<profile: Feature Folder Pattern>`, default `spec/features/feature-<phase><nn>-<kebab-slug>/` (two-digit `<nn>`). On a collision with an existing folder, take the next free number. `plan.md` must always state `Roadmap ID: Feature X.Y`.
- Feature folder files: `plan.md`, `requirements.md`, `validation.md`. Optional: `review.md`, and a summary in the human's language (`summary_<lang>.md`).
- Phase folder (phase mode): `spec/phases/phase-<N>-<kebab-slug>/` containing `phase-overview.md` (with validation results in §5 and the Execution Log). `phase-review.md` only if the human asked for a review.

---

## 4. Git Strategy (override only via the profile)
| Work type | Branch | From | Merged to the main branch |
|:---|:---|:---|:---|
| Roadmap phase | `phase/<N>-<kebab-slug>` | latest main branch | In `sdd-phase` Step 7, after the concepts stop (STOP 4) is approved |
| Constitution / roadmap / process change | `replan/<kebab-topic>` | latest main branch | After the replan is approved |

- One commit per feature (Conventional Commits: `feat(<scope>): implement Feature X.Y <title>`). Spec commits may be separate (`docs(spec): …`).
  - Feature mode: commit after Gate 2.
  - Phase mode: **local** commit once the feature is validated and the orchestrator has verified it. Changes requested at later stops, and fixes from phase validation, become additional `fix(...)` commits; no history rewriting.
- **Push only in feature-mode Gate 2 or phase-mode Step 7.** Never force-push. Never commit secrets or `.env` files.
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

**Phase mode** (`sdd-phase`; one step per turn, stop after each)

| Stop | Agent stops after… | Unlocks |
|:---|:---|:---|
| STOP 1 — Architecture review | interview + `phase-overview.md` + all feature specs + architecture explanation (`explaining-phase-architecture`) | build the whole phase |
| STOP 2 — Build summary | all features built and committed locally + short what/why summary in chat | phase validation |
| STOP 3 — Validation | phase integration validation run, fixed, recorded + short results | concepts explanation |
| STOP 4 — Concepts | programming + AI concepts explanation (`explaining-phase-concepts`) | changelog, push, merge |
| STOP 5 — Phase closed | changelog + push + merge + short retrospective | next phase (or `launch-review` after the last phase) |
| Unplanned stop | a feature stays red after 2 fix attempts, or a fix needs a change to intent, scope, or a `tech.md` invariant | human decision, then resume |

No deep review inside phase mode. The project runs `launch-review` once all phases are done.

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

