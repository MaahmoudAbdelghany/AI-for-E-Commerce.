# War Room for the Constitution (optional Step 3.5)

Uses the `devils-advocate` skill (`.agents/skills/devils-advocate/SKILL.md`, or the global copy) to stress-test the **drafted** constitution before the self-check and human review.

## When to offer it
Always ask at the end of Step 3 (one `ask_question` call, recommended answer first). Base the recommendation on size and risk:
- **Recommend running** when any of these hold: money, payments, PII, or health data; LLM/agent features with real cost per call; multi-service or cloud deployment; external client or paid project; more than ~3 roadmap phases.
- **Recommend skipping** for small internal tools, throwaway prototypes, or pure refresh with minimal drift.
- The human may also choose only some of the sessions.

## The three sessions (one per turn, 🛑 stop after each)
Run them in this order, because later sessions depend on earlier decisions:

| # | Session | Files under debate | Must challenge |
|:---|:---|:---|:---|
| 1 | Mission & Scope | `spec/mission.md` | Is the problem real and worth solving? Target users, scope in/out, MVP size, success metrics that are measurable, tone. |
| 2 | Tech, Architecture & Invariants | `spec/tech.md`, `spec/architecture.md` (if any), invariants and sensitive areas in `spec/sdd-profile.md` | Stack choice vs constraints (budget, hosting, team skill, market), cost per request, failure modes, security/privacy, whether every invariant is concrete and testable, missing sensitive areas. |
| 3 | Roadmap | `spec/roadmap.md` | Phase order and dependencies, feature size, risky work placed too late, the first feature being small enough, MVP reached as early as possible. |

## How to run a session
1. Read the drafted files from disk (never from chat memory) plus the human's interview answers.
2. Fill the skill's **Goal/Problem** with: the session topic, the drafted decisions, the constraints, and the non-negotiables.
3. Run the full deliberation as `devils-advocate` defines it (Expert summoned first, Architect pitches the draft, at least one fatal flaw from the Devil's Advocate and the Clueless User, mandatory evolution, then the Maestro).
4. The Maestro's final answer must contain: final decision, rejected alternatives and why, fatal flaws found and how they were resolved, risks accepted, and **concrete proposed edits** per file.

## Outputs (saved to disk)
Use the next free 4-digit number in `spec/decisions/` (create the folder if missing):
- `spec/decisions/NNNN-constitution-<session-slug>.md` — decision record:
  - **Context** · **Decision** · **Rejected alternatives (and why)** · **Fatal flaws resolved** · **Accepted trade-offs / risks** · **Proposed edits** (file → change) · **Status**: Proposed / Accepted / Rejected
- `spec/decisions/NNNN-constitution-<session-slug>-transcript.md` — the full war-room dialogue.

## Applying the result
- **Never edit the constitution files automatically.** Present the proposed edits (file by file) and stop.
- Apply only after the human's approval word; then set the decision record status to **Accepted** (or **Rejected** / partially accepted with a note).
- Keep all constitution files consistent after applying edits.
- The war room is advice, not truth: verify any version, library, price, or limit it mentions before writing it into `tech.md`.
